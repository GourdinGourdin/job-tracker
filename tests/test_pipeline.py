"""The Pipeline tab: contacts and follow-ups, the application kit and the
funnel. Same seam as test_dashboard.py: the real app on a temporary database."""

import re
from datetime import date

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import application_kit
import db
import scoring
from conftest import model_answer, posting
from test_dashboard import APP, key_of, open_tab, pipeline_cards

PIPELINE = ":material/view_kanban: Pipeline"


@pytest.fixture
def pipeline(daily_run):
    """Fill the database, put jobs at the given stages, open the Pipeline tab."""

    def open_with(stages: dict[str, str], answers=None, extra: dict | None = None):
        daily_run([posting(t) for t in stages], answers)
        for title, status in stages.items():
            if status != "new":
                db.set_status(key_of(title), status)
        for title, fields in (extra or {}).items():
            db.update_application(key_of(title), fields)
        st.cache_data.clear()
        app = AppTest.from_file(APP, default_timeout=30)
        app.run()
        return open_tab(app, PIPELINE)

    return open_with


def open_card(app, title):
    app.button(key=f"pl_open_{key_of(title)}").click().run()
    assert not app.exception, app.exception
    return app


def job(title) -> dict:
    with db.connect() as conn:
        return dict(conn.execute("SELECT * FROM jobs WHERE title = ?", (title,)).fetchone())


# ------------------------------------------------------- contacts, follow-up

def test_contact_and_follow_up_date_save_from_the_detail_pane(pipeline):
    # (Streamlit's tester can't fill a date box that starts empty, so start from a date.)
    app = pipeline({"Strong Fit Role": "saved"}, extra={"Strong Fit Role": {"follow_up_date": "2099-01-01"}})
    app = open_card(app, "Strong Fit Role")
    form = f"pipe_pl_{key_of('Strong Fit Role')}"
    app.text_input(key=f"{form}_contact").input("Marie Dupont")
    app.text_input(key=f"{form}_contact_role").input("Product lead")
    app.text_input(key=f"{form}_contact_how").input("HEC alumni, met at forum")
    app.date_input(key=f"{form}_follow_up_date").set_value(date(2099, 1, 12))
    app.button(key=f"FormSubmitter:{form}-Save application").click().run()
    assert not app.exception, app.exception

    saved = job("Strong Fit Role")
    assert (saved["contact"], saved["contact_role"], saved["contact_how"], saved["follow_up_date"]) == (
        "Marie Dupont", "Product lead", "HEC alumni, met at forum", "2099-01-12")
    card = pipeline_cards(app)[0]
    assert "Marie Dupont, Product lead (HEC alumni, met at forum)" in card
    assert "Follow up by 12 Jan" in card and "overdue" not in card


def test_an_overdue_follow_up_is_red_on_the_card(pipeline):
    app = pipeline({"Strong Fit Role": "applied"},
                   extra={"Strong Fit Role": {"contact": "Marie Dupont", "follow_up_date": "2020-03-05"}})
    card = pipeline_cards(app)[0]
    assert 'class="pc-next overdue">Follow-up overdue: 05 Mar' in card


def test_contact_fields_save_on_every_city_of_a_merged_job(pipeline):
    app = pipeline({"Security Engineer - Paris": "saved", "Security Engineer - London": "saved"})
    db.update_application((key_of("Security Engineer - Paris"), key_of("Security Engineer - London")),
                          {"contact_role": "Recruiter"})
    assert job("Security Engineer - London")["contact_role"] == "Recruiter"
    assert len(pipeline_cards(app)) == 1


# ------------------------------------------------------------ application kit

FAKE_KIT = application_kit.ApplicationKit(
    cv_bullets=["Led a pilot", "Built a model", "Ran a team"],
    why_me="I fit because of my AI projects.",
    interview_topics=["Case study", "Why AI", "Client story"])


@pytest.fixture
def fake_kit_model(monkeypatch):
    calls = []

    def fake(system, user):
        calls.append(system)
        return FAKE_KIT

    monkeypatch.setattr(scoring, "load_profile", lambda: "A test profile.")
    monkeypatch.setattr(application_kit, "call_model", fake)
    return calls


def test_prepare_application_adds_the_kit_to_the_notes(pipeline, fake_kit_model):
    app = pipeline({"Strong Fit Role": "saved"}, extra={"Strong Fit Role": {"notes": "Call Paul first."}})
    app = open_card(app, "Strong Fit Role")
    app.button(key=f"kit_pl_{key_of('Strong Fit Role')}").click().run()
    assert not app.exception, app.exception

    notes = job("Strong Fit Role")["notes"]
    assert notes.startswith("Call Paul first.\n\n## Application kit · ")
    for text in ("CV bullets to stress", "- Led a pilot", "Why me / why this company",
                 "I fit because of my AI projects.", "Likely interview topics", "- Client story"):
        assert text in notes
    assert any("I fit because of my AI projects." in m.value for m in app.markdown)  # shown
    notes_box = app.text_area(key=f"pipe_pl_{key_of('Strong Fit Role')}_notes")
    assert "Led a pilot" in notes_box.value  # saving the form afterwards keeps the kit
    assert "Write every answer in English." in fake_kit_model[0]


def test_a_french_posting_gets_a_french_kit(pipeline, fake_kit_model):
    app = pipeline({"Chargé de mission IA": "saved"}, {"Chargé de mission IA": model_answer(language="fr")})
    app = open_card(app, "Chargé de mission IA")
    app.button(key=f"kit_pl_{key_of('Chargé de mission IA')}").click().run()
    assert "write every answer in French" in fake_kit_model[0]
    assert "Pourquoi moi" in job("Chargé de mission IA")["notes"]


def test_the_kit_shows_a_friendly_message_when_ollama_is_off(pipeline, monkeypatch):
    monkeypatch.setattr(scoring, "load_profile", lambda: "A test profile.")
    monkeypatch.setattr(scoring, "OLLAMA_URL", "http://127.0.0.1:9")  # nothing listens there
    app = open_card(pipeline({"Strong Fit Role": "applied"}), "Strong Fit Role")
    app.button(key=f"kit_pl_{key_of('Strong Fit Role')}").click().run()
    assert not app.exception, app.exception
    assert any("Open the Ollama app" in w.value for w in app.warning)
    assert job("Strong Fit Role")["notes"] is None


def test_no_kit_button_once_at_interview(pipeline):
    app = open_card(pipeline({"Strong Fit Role": "interview"}), "Strong Fit Role")
    assert not [b for b in app.button if b.key and b.key.startswith("kit_")]


# --------------------------------------------------------------------- funnel

def funnel(app) -> str:
    return next(m.value for m in app.markdown if 'class="funnel"' in m.value)


def stages(html: str) -> dict[str, int]:
    return {label: int(n) for n, label in re.findall(r"<b>(\d+)</b><span>([^<]+)</span>", html)}


def test_funnel_counts_each_stage_reached_and_the_rates(pipeline):
    app = pipeline({"Role A": "saved", "Role B": "saved", "Role C": "applied",
                    "Role D": "interview", "Role E": "offer", "Role F": "new"})
    html = funnel(app)
    assert stages(html) == {"saved": 5, "applied": 3, "interview": 2, "offer": 1}
    assert re.findall(r"→ (\d+)% →", html) == ["60", "67", "50"]


def test_funnel_splits_by_role_family(pipeline):
    answers = {"Role A": model_answer(role_family="strategy_ops"), "Role B": model_answer(role_family="strategy_ops")}
    app = pipeline({"Role A": "saved", "Role B": "applied", "Role C": "applied"}, answers)
    app.toggle(key="funnel_by_family").set_value(True).run()
    table = next(m.value for m in app.markdown if 'class="funnel-table' in m.value)
    rows = dict(re.findall(r"<tr><td>([^<]+)</td>(.*?)</tr>", table))
    assert re.findall(r"<td>(\d+)", rows["Strategy &amp; ops"]) == ["2", "1", "0", "0"]
    assert "(50%)" in rows["Strategy &amp; ops"]
    assert re.findall(r"<td>(\d+)", rows["Customer-facing tech"]) == ["1", "1", "0", "0"]


def test_empty_pipeline_explains_where_the_funnel_comes_from(pipeline):
    app = pipeline({"Role A": "new"})
    assert any("Your funnel" in i.value for i in app.info)
