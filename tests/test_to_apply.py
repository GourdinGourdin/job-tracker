"""The "To apply" list at the top of the Pipeline tab, and the application kit
drafted in the background when you save a job.

Seams: the real dashboard on a temporary database (as in test_pipeline.py), and
application_kit's background queue. Tests never start a process or Ollama: the
`tracker` fixture replaces the worker launcher, and a test that wants the queued
kits drafted calls application_kit.work() itself, with a fake model."""

import re
from datetime import date, timedelta

import pytest
import streamlit as st

import application_kit
import db
from conftest import model_answer, posting
from test_dashboard import CITIES, CITY_ANSWERS, dashboard, key_of, open_tab  # noqa: F401  (dashboard: fixture)
import scoring
from test_pipeline import FAKE_KIT, job, pipeline  # noqa: F401  (pipeline: fixture)


EXPLORE = ":material/search: Explore"


def to_apply_rows(app) -> list[str]:
    return [m.value for m in app.markdown if 'class="ta-row' in m.value]


def row_title(row: str) -> str:
    return re.search(r'class="rtitle"[^>]*>([^<]+)<', row).group(1)


def in_days(n: int) -> str:
    return (date.today() + timedelta(days=n)).isoformat()


# ------------------------------------------------------------- the list

def test_to_apply_lists_saved_jobs_nearest_deadline_first(pipeline):
    answers = {
        "Later Deadline": model_answer(apply_by=in_days(20)),
        "Soon Deadline": model_answer(apply_by=in_days(2)),
        "No Deadline Strong": model_answer(role_match=10, level_match=10, profile_match=9),
        "No Deadline Weaker": model_answer(role_match=6, level_match=7, profile_match=5),
        "Passed Deadline": model_answer(apply_by="2020-01-15"),
        "Already Applied": model_answer(apply_by=in_days(1)),
    }
    stages = {title: "saved" for title in answers} | {"Already Applied": "applied"}
    rows = to_apply_rows(pipeline(stages, answers))

    assert [row_title(r) for r in rows] == ["Soon Deadline", "Later Deadline", "No Deadline Strong",
                                            "No Deadline Weaker", "Passed Deadline"]
    assert '<span class="ta-due soon">2 days left</span>' in rows[0]
    assert '<span class="ta-due">20 days left</span>' in rows[1]
    assert "ta-due" not in rows[2]
    assert '<span class="ta-due passed">Deadline passed</span>' in rows[4]


def test_a_closed_posting_goes_last_and_says_so(pipeline):
    app = pipeline({"Closed Role": "saved", "Open Role": "saved"},
                   {"Closed Role": model_answer(apply_by=in_days(5)), "Open Role": model_answer(apply_by=in_days(9))})
    with db.connect() as conn:
        conn.execute("UPDATE jobs SET closed = 1 WHERE title = 'Closed Role'")
    st.cache_data.clear()
    app.run()

    rows = to_apply_rows(app)
    assert [row_title(r) for r in rows] == ["Open Role", "Closed Role"]
    assert '<span class="ta-due passed">Posting closed</span>' in rows[1]


def test_applied_takes_a_job_off_the_list(pipeline):
    app = pipeline({"Strong Fit Role": "saved", "Decent Fit Role": "saved"})
    app.button(key=f"ta_applied_{key_of('Strong Fit Role')}").click().run()
    assert not app.exception, app.exception

    assert job("Strong Fit Role")["status"] == "applied"
    assert [row_title(r) for r in to_apply_rows(app)] == ["Decent Fit Role"]


def test_clicking_a_row_opens_the_job_below_the_board(pipeline):
    app = pipeline({"Strong Fit Role": "saved"})
    app.button(key=f"rowbtn_ta_{key_of('Strong Fit Role')}").click().run()
    assert not app.exception, app.exception

    assert app.text_area(key=f"pipe_pl_{key_of('Strong Fit Role')}_notes")  # the detail pane is open
    assert 'class="ta-row jrow sel"' in to_apply_rows(app)[0]


# ------------------------------------------------- kit drafted on Save

@pytest.fixture
def kit_model(monkeypatch):
    """A fake local model. Lists the job titles it drafted a kit for, in order.
    A test can set `kit_model.during` to run something while the model "thinks"."""

    class Calls(list):
        during = None

    calls = Calls()

    def fake(system, user):
        calls.append(next(line[len("Title: "):] for line in user.splitlines() if line.startswith("Title: ")))
        if calls.during:
            calls.during()
        return FAKE_KIT

    monkeypatch.setattr(scoring, "load_profile", lambda: "A test profile.")
    monkeypatch.setattr(application_kit, "call_model", fake)
    return calls


@pytest.fixture
def workers(monkeypatch):
    """Every background worker the dashboard starts (none really runs: call work())."""
    started = []

    monkeypatch.setattr(application_kit, "_launch_worker", lambda: started.append(True))
    return started


def test_saving_a_job_drafts_its_kit_in_the_background(dashboard, kit_model, workers):
    app = dashboard([posting("Strong Fit Role")])
    key = key_of("Strong Fit Role")
    db.update_application(key, {"notes": "Call Paul first."})
    app.button(key=f"save_tr_{key}").click().run()
    assert not app.exception, app.exception

    assert workers == [True]  # started at once, without waiting for the model
    assert job("Strong Fit Role")["notes"] == "Call Paul first."
    assert kit_model == []

    application_kit.work()  # what the background worker does
    notes = job("Strong Fit Role")["notes"]
    assert notes.startswith("Call Paul first.\n\n## Application kit · ")
    assert "- Led a pilot" in notes


def texts(app) -> str:
    return "\n".join(m.value for m in app.markdown)


def to_apply_kit(app) -> str:
    return "\n".join(m.value for m in app.markdown if 'class="ta-kit' in m.value)


def test_the_kit_shows_drafting_then_ready(pipeline, kit_model, workers):
    app = pipeline({"Strong Fit Role": "saved"})
    key = key_of("Strong Fit Role")
    application_kit.draft_in_background(key)  # what Save does
    app.button(key=f"rowbtn_ta_{key}").click().run()
    assert not app.exception, app.exception

    assert "Drafting kit…" in to_apply_kit(app)
    assert "Drafting your application kit…" in texts(app)
    assert not [b for b in app.button if b.key == f"kit_pl_{key}"]  # no second kit meanwhile

    application_kit.work()
    app.run()
    assert "Kit ready" in to_apply_kit(app)
    assert "Kit ready" in texts(app) and "Drafting" not in texts(app)
    assert [b for b in app.button if b.key == f"kit_pl_{key}"]  # you can still ask for another


def test_a_job_never_gets_a_second_automatic_kit(dashboard, kit_model, workers):
    app = dashboard([posting("Strong Fit Role")])
    key = key_of("Strong Fit Role")
    app.button(key=f"save_tr_{key}").click().run()
    application_kit.work()
    db.set_status(key, "new")  # e.g. Saved → New in the Pipeline form, then saved again
    st.cache_data.clear()
    app.run()
    app.button(key=f"save_tr_{key}").click().run()
    assert not app.exception, app.exception
    application_kit.work()

    assert len(kit_model) == 1
    assert job("Strong Fit Role")["notes"].count("## Application kit") == 1


def test_kits_are_drafted_one_at_a_time_oldest_first(pipeline, kit_model, workers):
    pipeline({"Role A": "saved", "Role B": "saved", "Role C": "saved"})
    for title in ("Role B", "Role C", "Role A"):
        application_kit.draft_in_background(key_of(title))
    assert workers == [True]  # the later ones wait for the worker already started

    application_kit.work()
    assert kit_model == ["Role B", "Role C", "Role A"]


def test_notes_written_while_the_kit_is_drafted_are_kept(pipeline, kit_model, workers):
    pipeline({"Strong Fit Role": "saved"}, extra={"Strong Fit Role": {"notes": "First note."}})
    key = key_of("Strong Fit Role")
    application_kit.draft_in_background(key)
    kit_model.during = lambda: db.update_application(key, {"notes": "First note.\nCall Paul on Monday."})
    application_kit.work()

    assert job("Strong Fit Role")["notes"].startswith(
        "First note.\nCall Paul on Monday.\n\n## Application kit · ")


def test_saving_the_form_after_the_kit_landed_keeps_both(pipeline, kit_model, workers):
    app = pipeline({"Strong Fit Role": "saved"})
    key = key_of("Strong Fit Role")
    application_kit.draft_in_background(key)
    app.button(key=f"rowbtn_ta_{key}").click().run()  # the job is open, its notes box empty
    application_kit.work()  # the kit lands in the notes meanwhile

    notes_box = f"pipe_pl_{key}_notes"
    app.text_area(key=notes_box).input("My own note")
    app.button(key=f"FormSubmitter:pipe_pl_{key}-Save application").click().run()
    assert not app.exception, app.exception
    assert job("Strong Fit Role")["notes"].startswith("My own note\n\n## Application kit · ")
    assert "Led a pilot" in app.text_area(key=notes_box).value  # the box shows the kit now

    app.text_area(key=notes_box).input("Only this")  # deleting the kit on purpose works
    app.button(key=f"FormSubmitter:pipe_pl_{key}-Save application").click().run()
    assert job("Strong Fit Role")["notes"] == "Only this"


def test_when_the_local_ai_does_not_answer_the_kit_says_so(pipeline, kit_model, workers, monkeypatch):
    app = pipeline({"Strong Fit Role": "saved"})
    asked = []
    monkeypatch.setattr(scoring, "ensure_ollama_running", lambda: asked.append(True) or False)
    key = key_of("Strong Fit Role")
    application_kit.draft_in_background(key)
    application_kit.work()

    assert asked == [True]  # the worker tried to start Ollama
    assert kit_model == [] and job("Strong Fit Role")["notes"] is None
    app.button(key=f"rowbtn_ta_{key}").click().run()
    assert "Kit not drafted" in to_apply_kit(app)
    assert "didn't answer" in texts(app)
    assert [b for b in app.button if b.key == f"kit_pl_{key}"]  # try again by hand


def test_a_kit_that_fails_does_not_stop_the_next_one(pipeline, kit_model, workers, monkeypatch):
    pipeline({"Role A": "saved", "Role B": "saved"})
    fake = application_kit.call_model

    def flaky(system, user):
        if "Title: Role A" in user:
            raise ValueError("the model wrote nonsense")
        return fake(system, user)

    monkeypatch.setattr(application_kit, "call_model", flaky)
    application_kit.draft_in_background(key_of("Role A"))
    application_kit.draft_in_background(key_of("Role B"))
    application_kit.work()

    assert application_kit.kit_state((key_of("Role A"),))[0] == "failed"
    assert application_kit.kit_state((key_of("Role B"),)) == ("ready", None)
    assert "## Application kit" in job("Role B")["notes"]


def test_a_kit_left_half_done_by_a_stopped_worker_is_drafted_by_the_next(pipeline, kit_model, workers):
    pipeline({"Strong Fit Role": "saved"})
    key = key_of("Strong Fit Role")
    application_kit.draft_in_background(key)
    db.claim_next_kit(999_999_999)  # a worker took it, then the Mac restarted
    assert application_kit.kit_state((key,)) == ("drafting", None)

    application_kit.work()
    assert kit_model == ["Strong Fit Role"]
    assert application_kit.kit_state((key,)) == ("ready", None)


def test_a_job_unsaved_before_its_turn_is_skipped(pipeline, kit_model, workers):
    pipeline({"Strong Fit Role": "saved"})
    key = key_of("Strong Fit Role")
    application_kit.draft_in_background(key)
    db.set_status(key, "dismissed")
    application_kit.work()

    assert kit_model == [] and job("Strong Fit Role")["notes"] is None
    db.set_status(key, "saved")  # saved again later: it gets its kit then
    assert application_kit.draft_in_background(key)


def test_saving_in_explore_shows_the_kit_being_drafted(dashboard, kit_model, workers):
    app = open_tab(dashboard([posting("Strong Fit Role")]), EXPLORE)
    key = key_of("Strong Fit Role")
    app.button(key=f"save_ex_{key}").click().run()
    assert not app.exception, app.exception

    assert workers == [True]
    assert "Drafting your application kit…" in texts(app)  # Explore stays on the job


def test_a_job_in_several_cities_gets_one_kit_in_every_city(dashboard, kit_model, workers):
    app = dashboard(CITIES, CITY_ANSWERS)
    app.button(key=f"save_tr_{key_of('Solutions Consultant - Paris')}").click().run()
    application_kit.work()

    assert kit_model == ["Solutions Consultant - Paris"]
    for title in ("Solutions Consultant - Paris", "Solutions Consultant - London",
                  "Solutions Consultant (Boulogne-Billancourt)"):
        assert "## Application kit" in job(title)["notes"]


def test_moving_a_job_back_to_saved_in_the_pipeline_drafts_its_kit(pipeline, kit_model, workers):
    app = pipeline({"Strong Fit Role": "applied"})
    key = key_of("Strong Fit Role")
    app.button(key=f"pl_open_{key}").click().run()
    app.selectbox(key=f"pipe_pl_{key}_status").set_value("saved")
    app.button(key=f"FormSubmitter:pipe_pl_{key}-Save application").click().run()
    assert not app.exception, app.exception

    assert workers == [True]
    application_kit.work()
    assert kit_model == ["Strong Fit Role"]


def test_a_kit_that_lands_while_the_job_is_open_shows_under_the_form(pipeline, kit_model, workers):
    app = pipeline({"Strong Fit Role": "saved", "Decent Fit Role": "saved"})
    key = key_of("Strong Fit Role")
    application_kit.draft_in_background(key)
    app.button(key=f"rowbtn_ta_{key}").click().run()  # the notes box is drawn empty
    application_kit.work()
    st.cache_data.clear()
    app.run()  # what the label does once the kit is ready

    assert "I fit because of my AI projects." in texts(app)  # shown, though the box isn't refreshed
    assert app.text_area(key=f"pipe_pl_{key}_notes").value == ""  # never rewritten under your fingers

    app.button(key=f"rowbtn_ta_{key_of('Decent Fit Role')}").click().run()
    app.button(key=f"rowbtn_ta_{key}").click().run()  # opened again: the box has it, once
    assert "Led a pilot" in app.text_area(key=f"pipe_pl_{key}_notes").value
    assert "I fit because of my AI projects." not in texts(app)
