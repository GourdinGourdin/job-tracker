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

    def open_with(postings, answers=None, feed=None):
        daily_run(postings, answers, feed=feed)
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


def header_status(app) -> str:
    html = next(m.value for m in app.markdown if 'class="app-header' in m.value)
    return re.search(r'class="app-sub">(.*?)</div>', html).group(1)


def test_header_shows_a_tick_when_every_company_loaded(dashboard):
    status = header_status(dashboard(JOBS, ANSWERS))
    assert "Updated today" in status and "✓" in status
    assert "failed" not in status


def test_header_names_the_companies_that_failed(dashboard):
    def broken_feed(ats_id):
        raise TimeoutError("The read operation timed out")

    status = header_status(dashboard([], feed=broken_feed))
    assert "⚠ 1 company failed" in status
    assert 'title="Failed: Acme AI"' in status
    assert "✓" not in status


# ------------------------------------------------- same job in several cities

CITIES = [posting("Security Engineer - Paris", location="Paris, France"),
          posting("Security Engineer - London", location="London, UK"),
          posting("Security Engineer (Utrecht)", location="Utrecht, Netherlands"),
          posting("Strong Fit Role")]
CITY_ANSWERS = {"Security Engineer - Paris": model_answer(role_match=9, level_match=9, profile_match=8)}


def statuses() -> dict[str, str]:
    with db.connect() as conn:
        return dict(conn.execute("SELECT title, status FROM jobs").fetchall())


def row_of(app, title) -> str:
    return next(m.value for m in app.markdown if 'class="jrow' in m.value and title in m.value)


def key_of(title) -> str:
    with db.connect() as conn:
        return conn.execute("SELECT key FROM jobs WHERE title = ?", (title,)).fetchone()[0]


def test_a_job_in_three_cities_is_one_row_with_its_best_score(dashboard):
    app = dashboard(CITIES, CITY_ANSWERS)
    assert triage_titles(app) == ["Security Engineer - Paris", "Strong Fit Role"]
    assert "Paris, France +2" in row_of(app, "Security Engineer - Paris")


def test_header_counts_a_merged_job_once(dashboard):
    app = dashboard(CITIES, CITY_ANSWERS)
    assert header(app)["to triage"] == 2


def test_the_detail_pane_lists_every_city_with_its_link(dashboard):
    app = dashboard(CITIES, CITY_ANSWERS)
    pane = next(m.value for m in app.markdown if 'class="dlocs' in m.value)
    for city in ("Paris", "London", "Utrecht"):
        assert city in pane
    with db.connect() as conn:
        urls = [r[0] for r in conn.execute("SELECT url FROM jobs WHERE title LIKE 'Security Engineer%'")]
    assert len(urls) == 3 and all(url in pane for url in urls)


def test_dismissing_a_merged_row_dismisses_every_city(dashboard):
    app = dashboard(CITIES, CITY_ANSWERS)
    app.button(key=f"dismiss_tr_{key_of('Security Engineer - Paris')}").click().run()
    assert {t: s for t, s in statuses().items() if t.startswith("Security")} == {
        "Security Engineer - Paris": "dismissed", "Security Engineer - London": "dismissed",
        "Security Engineer (Utrecht)": "dismissed"}
    assert statuses()["Strong Fit Role"] == "new"
    assert header(app)["to triage"] == 1


def test_saving_a_merged_row_saves_every_city_and_counts_once(dashboard):
    app = dashboard(CITIES, CITY_ANSWERS)
    app.button(key=f"save_tr_{key_of('Security Engineer - Paris')}").click().run()
    assert [s for t, s in statuses().items() if t.startswith("Security")] == ["saved"] * 3
    assert header(app)["saved"] == 1
