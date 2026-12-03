"""Test seam 2: the real dashboard (Streamlit's app tester) against a
temporary database filled by a fake daily run."""

import re
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import db
from conftest import model_answer, posting

APP = str(Path(__file__).parent.parent / "app.py")


@pytest.fixture
def dashboard(daily_run):
    """Fill the database, then open the dashboard on it."""

    def open_with(postings, answers=None):
        daily_run(postings, answers)
        st.cache_data.clear()  # the job list is cached between runs of the app
        app = AppTest.from_file(APP, default_timeout=30)
        app.run()
        assert not app.exception, app.exception
        return app

    return open_with


def header(app) -> dict[str, int]:
    html = next(m.value for m in app.markdown if 'class="app-header' in m.value)
    return {label: int(value.replace(",", ""))
            for value, label in re.findall(r"<b>([\d,]+)</b><span>([^<]+)</span>", html)}


def triage_titles(app) -> list[str]:
    return [re.search(r'class="rtitle"[^>]*>([^<]+)<', m.value).group(1)
            for m in app.markdown if 'class="jrow' in m.value]


def seen_marks() -> int:
    with db.connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM jobs WHERE seen_at IS NOT NULL").fetchone()[0]


JOBS = [posting("Strong Fit Role"), posting("Decent Fit Role"), posting("Weak Fit Role"),
        posting("Senior Product Manager"), posting("People Partner")]
ANSWERS = {
    "Strong Fit Role": model_answer(role_match=10, level_match=10, profile_match=8),   # 95
    "Decent Fit Role": model_answer(role_match=6, level_match=7, profile_match=5),     # 62
    "Weak Fit Role": model_answer(role_match=2, level_match=5, profile_match=3),       # 32
    "People Partner": model_answer(is_tech_ai_data_role=False),                         # hidden
}                                                                                       # Senior: cut by the rules


def test_triage_hides_low_scores_until_the_toggle_is_on(dashboard):
    app = dashboard(JOBS, ANSWERS)
    assert triage_titles(app) == ["Strong Fit Role", "Decent Fit Role"]

    app.toggle(key="triage_show_low").set_value(True).run()
    assert triage_titles(app) == ["Strong Fit Role", "Decent Fit Role", "Weak Fit Role"]


def test_using_triage_never_marks_jobs_as_seen(dashboard):
    app = dashboard(JOBS, ANSWERS)
    app.toggle(key="triage_show_low").set_value(True).run()
    app.toggle(key="triage_show_low").set_value(False).run()
    assert seen_marks() == 0


def test_header_counts_only_jobs_that_passed_every_rule(dashboard):
    app = dashboard(JOBS, ANSWERS)
    counts = header(app)
    assert counts["to triage"] == len(triage_titles(app)) == 2
    assert counts["strong (70+)"] == 1
    assert counts["saved"] == 0 and counts["applied"] == 0 and counts["interviews"] == 0


def test_when_only_low_scores_remain_the_toggle_is_still_there(dashboard):
    app = dashboard([posting("Weak Fit Role")], {"Weak Fit Role": model_answer(role_match=1, level_match=2, profile_match=1)})
    assert triage_titles(app) == []
    app.toggle(key="triage_show_low").set_value(True).run()
    assert triage_titles(app) == ["Weak Fit Role"]


def test_description_paragraphs_stay_separate(dashboard):
    text = "We build AI agents for banks.\nYou will run pilots with clients."
    app = dashboard([posting("Strong Fit Role", description=text)], ANSWERS)
    pane = next(m.value for m in app.markdown if 'class="jdesc' in m.value)
    assert "<p>We build AI agents for banks.</p>" in pane
    assert "<p>You will run pilots with clients.</p>" in pane


START_JOBS = [posting("Starts January"), posting("Starts July"), posting("No Start Date")]
START_ANSWERS = {"Starts January": model_answer(start_month="2027-01"),
                 "Starts July": model_answer(start_month="2027-07"),
                 "No Start Date": model_answer(start_month="unknown")}


def test_too_early_job_shows_a_chip(dashboard):
    app = dashboard([posting("Starts January")], {"Starts January": model_answer(start_month="2027-01")})
    pane = next(m.value for m in app.markdown if 'class="dfit' in m.value)
    assert "Starts Jan 2027 · too early" in pane


def test_fits_my_start_date_filter_in_triage(dashboard):
    app = dashboard(START_JOBS, START_ANSWERS)
    assert sorted(triage_titles(app)) == ["No Start Date", "Starts January", "Starts July"]
    app.toggle(key="triage_fits_start").set_value(True).run()
    assert sorted(triage_titles(app)) == ["No Start Date", "Starts July"]


def open_tab(app, label):
    app.session_state["main_tab"] = label
    app.run()
    assert not app.exception, app.exception
    return app


def test_fits_my_start_date_filter_in_explore(dashboard):
    app = open_tab(dashboard(START_JOBS, START_ANSWERS), ":material/search: Explore")
    assert sorted(triage_titles(app)) == ["No Start Date", "Starts January", "Starts July"]
    app.checkbox(key="f_fits_start").check().run()
    assert sorted(triage_titles(app)) == ["No Start Date", "Starts July"]


def pipeline_cards(app) -> list[str]:
    return [m.value for m in app.markdown if 'class="pcard' in m.value]


def test_pipeline_cards_show_deadlines_nearest_first_and_overdue_in_red(daily_run):
    deadlines = {"Later Deadline": "2099-03-01", "No Deadline": None,
                 "Passed Deadline": "2020-01-15", "Near Deadline": "2099-01-10"}
    daily_run([posting(t) for t in deadlines], {t: model_answer(apply_by=d) for t, d in deadlines.items()})
    with db.connect() as conn:
        keys = {row["title"]: row["key"] for row in conn.execute("SELECT key, title FROM jobs")}
    for title in deadlines:
        db.set_status(keys[title], "saved")
    st.cache_data.clear()
    app = AppTest.from_file(APP, default_timeout=30)
    app.run()
    app = open_tab(app, ":material/view_kanban: Pipeline")

    cards = pipeline_cards(app)
    order = [re.search(r'target="_blank">([^<]+)<', c).group(1) for c in cards]
    assert order == ["Passed Deadline", "Near Deadline", "Later Deadline", "No Deadline"]
    assert 'class="pc-next overdue">Deadline passed: 15 Jan 2020' in cards[0]
    assert "Apply by 10 Jan 2099" in cards[1] and "overdue" not in cards[1]
