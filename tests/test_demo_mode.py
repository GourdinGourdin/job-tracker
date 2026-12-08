"""Demo mode: for showing the dashboard on a projector. A switch in Settings (or
?demo=1 in the address) hides notes, contacts, follow-ups, application details,
the kit, the profile and the dismiss-reason examples. Jobs, scores and the AI's
reasons stay. Same seam as test_dashboard.py: the real app on a temporary database."""

import streamlit as st
from streamlit.testing.v1 import AppTest

import db
from conftest import posting
from test_dashboard import ANSWERS, APP, JOBS, dashboard, key_of, open_tab, pipeline_cards, seen_marks  # noqa: F401

SETTINGS = ":material/settings: Settings"
PIPELINE = ":material/view_kanban: Pipeline"
PRIVATE = {"notes": "Ask Marie about the visa", "contact": "Marie Dupont", "contact_role": "Product lead",
           "contact_how": "HEC alumni", "next_step": "Send case study"}


def reopen(**query) -> AppTest:
    """A fresh visit to the dashboard, with these ?name=value parameters in the address."""
    st.cache_data.clear()
    app = AppTest.from_file(APP, default_timeout=30)
    app.query_params.update(query)
    app.run()
    assert not app.exception, app.exception
    return app


def header(app) -> str:
    return next(m.value for m in app.markdown if 'class="app-header' in m.value)


def on_screen(app) -> str:
    """Every text the page shows, typed values included."""
    parts = [m.value for m in app.markdown] + [c.value for c in app.caption]
    parts += [str(w.value) for w in (*app.text_input, *app.text_area)]
    return "\n".join(parts)


def test_the_dashboard_is_called_shortlist(dashboard):
    head = header(dashboard(JOBS, ANSWERS))
    assert "Shortlist" in head and 'class="app-mark"' in head
    assert "Job Tracker" not in head and "demo-pill" not in head


def test_demo_address_parameter_turns_it_on_and_it_is_remembered(dashboard):
    dashboard(JOBS, ANSWERS)
    app = reopen(demo="1")
    assert '<span class="demo-pill">Demo mode</span>' in header(app)
    assert db.get_setting("demo_mode") is True
    assert "demo" not in app.query_params  # the Settings switch is in charge from here

    assert "demo-pill" in header(reopen())  # next visit, plain address: still on
    assert "demo-pill" not in header(reopen(demo="0"))
    assert db.get_setting("demo_mode") is False


def test_settings_switch_hides_the_profile_and_dismiss_examples(dashboard):
    app = dashboard(JOBS, ANSWERS)
    db.set_status(key_of("Strong Fit Role"), "saved")
    db.set_status(key_of("Decent Fit Role"), "dismissed", "Too technical")
    db.set_status(key_of("Weak Fit Role"), "dismissed", "Wrong sector")
    app = open_tab(reopen(), SETTINGS)
    assert any(t.label.startswith("Your brief") for t in app.text_area)
    assert any(c.value.startswith("Top dismiss reasons") for c in app.caption)

    app.toggle(key="demo_switch").set_value(True).run()
    assert not app.exception, app.exception
    assert db.get_setting("demo_mode") is True
    assert "demo-pill" in header(app)
    assert not any(t.label.startswith("Your brief") for t in app.text_area)
    assert not app.get("file_uploader")
    assert "Hidden in demo mode" in on_screen(app)
    assert "Top dismiss reasons" not in on_screen(app) and "Too technical" not in on_screen(app)
    assert any(m.label.startswith("Median score") for m in app.metric)  # the scores themselves stay

    app.toggle(key="demo_switch").set_value(False).run()
    assert any(t.label.startswith("Your brief") for t in app.text_area)
    assert db.get_setting("demo_mode") is False


def test_pipeline_hides_application_details_but_keeps_job_score_and_reason(dashboard):
    dashboard(JOBS, ANSWERS)
    key = key_of("Strong Fit Role")
    db.set_status(key, "applied")
    db.update_application(key, {**PRIVATE, "next_step_date": "2099-01-10", "follow_up_date": "2099-01-12"})

    def opened_card(**query):
        app = open_tab(reopen(**query), PIPELINE)
        app.button(key=f"pl_open_{key}").click().run()
        assert not app.exception, app.exception
        return app

    shown = on_screen(opened_card())  # demo off: everything is there
    assert all(value in shown for value in PRIVATE.values())

    app = opened_card(demo="1")
    shown = on_screen(app)
    assert not [value for value in PRIVATE.values() if value in shown]
    assert "Follow up by" not in shown
    assert not app.text_area and not app.get("date_input")  # no application form
    assert not [b for b in app.button if b.key and b.key.startswith("kit_")]  # no application kit
    card = pipeline_cards(app)[0]
    assert "Strong Fit Role" in card and ">95<" in card
    assert "Good fit." in next(m.value for m in app.markdown if 'class="dfit' in m.value)


def test_weekly_review_hides_what_the_overdue_step_was(dashboard):
    dashboard([posting("Strong Fit Role")], ANSWERS)
    key = key_of("Strong Fit Role")
    db.set_status(key, "applied")
    db.update_application(key, {"next_step": "Send case study", "next_step_date": "2020-01-10"})

    def weekly(app) -> str:
        box = next(e for e in app.expander if e.label.startswith("Weekly review"))
        return "\n".join(m.value for m in box.markdown)

    assert "Send case study was due 10 Jan" in weekly(reopen())
    text = weekly(reopen(demo="1"))
    assert "Send case study" not in text and "overdue" in text
    assert "Strong Fit Role" in text  # the job itself stays


def test_demo_mode_changes_no_job(dashboard):
    dashboard(JOBS, ANSWERS)
    with db.connect() as conn:
        before = conn.execute("SELECT key, status, status_updated_at, seen_at FROM jobs ORDER BY key").fetchall()
    app = open_tab(reopen(demo="1"), SETTINGS)
    app.toggle(key="demo_switch").set_value(False).run()
    open_tab(app, PIPELINE)
    with db.connect() as conn:
        after = conn.execute("SELECT key, status, status_updated_at, seen_at FROM jobs ORDER BY key").fetchall()
    assert [tuple(r) for r in after] == [tuple(r) for r in before]
    assert seen_marks() == 0
