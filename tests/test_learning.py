"""Learning from your choices: saved jobs guide the scoring prompt, the
calibration card in Settings, and the offer to rescore after a profile change."""

import os
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import db
import scoring
from conftest import model_answer, posting

APP = str(Path(__file__).parent.parent / "app.py")
REAL_SYSTEM_PROMPT = scoring.system_prompt  # the fixture swaps it for a fake one
SETTINGS = ":material/settings: Settings"


def write_brief(text: str) -> None:
    scoring.PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    (scoring.PROFILE_DIR / "brief.md").write_text(text)


def key_of(title) -> str:
    with db.connect() as conn:
        return conn.execute("SELECT key FROM jobs WHERE title = ?", (title,)).fetchone()[0]


def open_settings() -> AppTest:
    st.cache_data.clear()
    app = AppTest.from_file(APP, default_timeout=30)
    app.run()
    app.session_state["main_tab"] = SETTINGS
    app.run()
    assert not app.exception, app.exception
    return app


def text_of(app) -> str:
    return "\n".join(m.value for m in app.markdown)


def rescore_buttons(app) -> list:
    return [b for b in app.button if b.key == "rescore_profile"]


@pytest.fixture
def launches(monkeypatch):
    """Fake the background process: record each start instead of running scoring.py."""
    started = []

    def fake_launch(args):
        started.append(args)
        return os.getpid()  # a process that is alive, like a running rescore

    monkeypatch.setattr(scoring, "_launch", fake_launch)
    return started


# ----------------------------------------------------------- scoring prompt

def test_saved_jobs_appear_in_the_prompt_as_examples(daily_run):
    write_brief("I want AI deployment roles.")
    titles = ["Kept Role", "Applied Role", "Dismissed Role", "Untouched Role"]
    daily_run([posting(t) for t in titles],
              {"Kept Role": model_answer(matches=["AI deployment", "Client-facing"])})
    db.set_status(key_of("Kept Role"), "saved")
    db.set_status(key_of("Applied Role"), "applied")
    db.set_status(key_of("Dismissed Role"), "dismissed", "Too technical")

    prompt = REAL_SYSTEM_PROMPT()
    saves = prompt.split("## Recently saved by the candidate")[1].split("##")[0]
    assert "- Kept Role at Acme AI: AI deployment, Client-facing" in saves
    assert "- Applied Role at Acme AI" in saves
    assert "Dismissed Role" not in saves and "Untouched Role" not in saves
    assert "- Dismissed Role at Acme AI: Too technical" in prompt
    assert REAL_SYSTEM_PROMPT() == prompt  # same order every time


def test_the_prompt_keeps_at_most_five_saves(daily_run):
    write_brief("I want AI deployment roles.")
    titles = [f"Role {i}" for i in range(7)]
    daily_run([posting(t) for t in titles])
    for title in titles:
        db.set_status(key_of(title), "saved")
    saves = REAL_SYSTEM_PROMPT().split("## Recently saved by the candidate")[1].split("##")[0]
    assert saves.count("\n- ") == 5


# --------------------------------------------------------- calibration card

def test_calibration_card_compares_kept_and_dismissed_scores(daily_run):
    answers = {"Great": model_answer(role_match=10, level_match=10, profile_match=10),   # 100
               "Good": model_answer(role_match=8, level_match=8, profile_match=8),       # 80
               "Fine": model_answer(role_match=6, level_match=6, profile_match=6),       # 60
               "Poor": model_answer(role_match=3, level_match=3, profile_match=3),       # 30
               "Bad": model_answer(role_match=2, level_match=2, profile_match=2),        # 20
               "Worse": model_answer(role_match=1, level_match=1, profile_match=1)}      # 10
    daily_run([posting(t) for t in answers], answers)
    db.set_status(key_of("Great"), "saved")
    db.set_status(key_of("Good"), "applied")
    db.set_status(key_of("Fine"), "dismissed", "Too sales-heavy")
    db.set_status(key_of("Poor"), "dismissed", "Too technical")
    db.set_status(key_of("Bad"), "dismissed", "Too technical")
    db.set_status(key_of("Worse"), "dismissed", "Wrong sector")

    app = open_settings()
    metrics = {m.label: m.value for m in app.metric}
    assert metrics["Median score, jobs you kept"] == "90"
    assert metrics["Median score, jobs you dismissed"] == "25"
    assert "The scores agree with your choices: jobs you keep score 65 points higher." in text_of(app)
    reasons = next(c.value for c in app.caption if c.value.startswith("Top dismiss reasons"))
    assert reasons == "Top dismiss reasons: Too technical (2) · Too sales-heavy (1) · Wrong sector (1)"


def test_calibration_card_waits_for_a_few_decisions(daily_run):
    daily_run([posting("Kept Role"), posting("Other Role")])
    db.set_status(key_of("Kept Role"), "saved")
    app = open_settings()
    assert "Not enough decisions yet." in text_of(app)
    assert not any(m.label.startswith("Median score") for m in app.metric)


# ------------------------------------------------ rescore after a profile change

JOBS = [posting("Role A"), posting("Role B"), posting("Role C")]


def test_changing_the_brief_offers_a_rescore(daily_run, launches):
    write_brief("I want AI deployment roles.")
    daily_run(JOBS)
    write_brief("I want strategy & ops roles.")

    app = open_settings()
    assert "Your profile changed.** Rescore 3 jobs" in text_of(app)
    assert rescore_buttons(app)[0].label == "Rescore 3 jobs"


def test_no_rescore_offer_when_the_profile_is_unchanged(daily_run, launches):
    write_brief("I want AI deployment roles.")
    daily_run(JOBS)
    assert rescore_buttons(open_settings()) == []


def test_no_rescore_offer_for_jobs_scored_before_profiles_were_tracked(daily_run, launches):
    write_brief("I want AI deployment roles.")
    daily_run(JOBS)
    with db.connect() as conn:
        conn.execute("UPDATE jobs SET profile_hash = NULL")  # scored by an older version
    write_brief("I want strategy & ops roles.")
    assert rescore_buttons(open_settings()) == []


def test_rescore_button_starts_one_background_rescore_only(daily_run, launches):
    write_brief("I want AI deployment roles.")
    daily_run(JOBS)
    write_brief("I want strategy & ops roles.")

    app = open_settings()
    rescore_buttons(app)[0].click().run()
    assert not app.exception, app.exception
    assert len(launches) == 1 and "--rescore" in launches[0]

    # While it runs: progress instead of the button, and no second start.
    assert rescore_buttons(app) == []
    assert any("Rescoring in the background:" in p.proto.text and "of 3 jobs done" in p.proto.text
               for p in app.get("progress"))
    assert scoring.start_background_rescore() is False
    assert len(launches) == 1

    # Once it has finished, the offer can come back.
    db.finish_task(scoring.RESCORE_TASK)
    assert scoring.rescore_status() is None


def test_too_late_to_apply_is_a_dismiss_reason_the_ai_does_not_learn_from(daily_run):
    """Missing a deadline says nothing about what you like: keep it out of the prompt."""
    import ui_common
    assert "Too late to apply" in ui_common.DISMISS_REASONS
    daily_run([posting("Late Role"), posting("Sales Role")])
    with db.connect() as conn:
        keys = dict(conn.execute("SELECT title, key FROM jobs").fetchall())
    db.set_status(keys["Late Role"], "dismissed", "Too late to apply")
    db.set_status(keys["Sales Role"], "dismissed", "Too sales-heavy")
    assert [r["title"] for r in db.recent_dismissals()] == ["Sales Role"]
