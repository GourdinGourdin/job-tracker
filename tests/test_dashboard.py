"""Test seam 2: the real dashboard (Streamlit's app tester) against a
temporary database filled by a fake daily run."""

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import db
from conftest import model_answer, posting
from models import Company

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

CITIES = [posting("Solutions Consultant - Paris", location="Paris, France"),
          posting("Solutions Consultant - London", location="London, UK"),
          posting("Solutions Consultant (Boulogne-Billancourt)", location="Boulogne-Billancourt, France"),
          posting("Strong Fit Role")]
CITY_ANSWERS = {"Solutions Consultant - Paris": model_answer(role_match=9, level_match=9, profile_match=8)}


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
    assert triage_titles(app) == ["Solutions Consultant - Paris", "Strong Fit Role"]
    assert "Paris, France +2" in row_of(app, "Solutions Consultant - Paris")


def test_header_counts_a_merged_job_once(dashboard):
    app = dashboard(CITIES, CITY_ANSWERS)
    assert header(app)["to triage"] == 2


def test_the_detail_pane_lists_every_city_with_its_link(dashboard):
    app = dashboard(CITIES, CITY_ANSWERS)
    pane = next(m.value for m in app.markdown if 'class="dlocs' in m.value)
    for city in ("Paris", "London", "Boulogne"):
        assert city in pane
    with db.connect() as conn:
        urls = [r[0] for r in conn.execute("SELECT url FROM jobs WHERE title LIKE 'Solutions Consultant%'")]
    assert len(urls) == 3 and all(url in pane for url in urls)


def test_dismissing_a_merged_row_dismisses_every_city(dashboard):
    app = dashboard(CITIES, CITY_ANSWERS)
    app.button(key=f"dismiss_tr_{key_of('Solutions Consultant - Paris')}").click().run()
    assert {t: s for t, s in statuses().items() if t.startswith("Solutions")} == {
        "Solutions Consultant - Paris": "dismissed", "Solutions Consultant - London": "dismissed",
        "Solutions Consultant (Boulogne-Billancourt)": "dismissed"}
    assert statuses()["Strong Fit Role"] == "new"
    assert header(app)["to triage"] == 1


def test_saving_a_merged_row_saves_every_city_and_counts_once(dashboard):
    app = dashboard(CITIES, CITY_ANSWERS)
    app.button(key=f"save_tr_{key_of('Solutions Consultant - Paris')}").click().run()
    assert [s for t, s in statuses().items() if t.startswith("Solutions")] == ["saved"] * 3
    assert header(app)["saved"] == 1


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


# ------------------------------------------- companies to check, company health

def add_manual(company_id, name, last_check=None, active=True):
    db.add_company(Company(id=company_id, name=name, category="corporate", ats="manual", ats_id=None,
                           careers_url=f"https://{company_id}.example/careers"))
    with db.connect() as conn:
        conn.execute("UPDATE companies SET last_manual_check = ?, active = ? WHERE id = ?",
                     (last_check, int(active), company_id))


def days_ago(days) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")


def reopen():
    st.cache_data.clear()
    app = AppTest.from_file(APP, default_timeout=30)
    app.run()
    assert not app.exception, app.exception
    return app


def to_check_label(app) -> str | None:
    """The header button's text, or None when it isn't shown."""
    row = next(n for n in app.main.children.values() if getattr(n, "key", None) == "header_row")
    return next((n.proto.popover.label for n in row.children.values() if n.type == "popover"), None)


def test_pill_counts_manual_companies_not_checked_for_14_days(daily_run):
    daily_run(JOBS, ANSWERS)
    add_manual("never", "Never Checked")
    add_manual("old", "Checked Long Ago", last_check=days_ago(20))
    add_manual("recent", "Checked Last Week", last_check=days_ago(5))
    add_manual("off", "Not Watched", active=False)
    assert to_check_label(reopen()) == "2 companies to check"


def test_no_pill_when_nothing_is_due(dashboard):
    assert to_check_label(dashboard(JOBS, ANSWERS)) is None


def test_checked_drops_the_count_at_once(daily_run):
    daily_run(JOBS, ANSWERS)
    add_manual("google", "Google")
    add_manual("apple", "Apple")
    app = reopen()
    assert to_check_label(app) == "2 companies to check"
    app.button(key="checked_pill_google").click().run()
    assert to_check_label(app) == "1 company to check"
    with db.connect() as conn:
        assert conn.execute("SELECT last_manual_check FROM companies WHERE id = 'google'").fetchone()[0]


def company_rows(app) -> dict[str, dict]:
    table = next(e for e in app.get("dataframe") if e.key == "companies_editor")
    return {row["Name"]: row for row in table.value.to_dict("records")}


def test_company_health_columns(dashboard):
    app = open_tab(dashboard(JOBS, ANSWERS), ":material/settings: Settings")
    acme = company_rows(app)["Acme AI"]
    # 5 open; "Senior Product Manager" is cut by the rules; only "Strong Fit Role" scored 70+.
    assert (acme["Open jobs"], acme["Kept"], acme["Strong"], acme["Failed runs in a row"]) == (5, 4, 1, 0)
    assert acme["Last fetch OK"] is not None and acme["Status"] == "OK"
    for editable in ("starred", "active", "domain"):
        assert editable in acme


def test_company_with_no_relevant_job_in_30_days_is_flagged(daily_run):
    daily_run([posting("Weak Fit Role")], {"Weak Fit Role": model_answer(role_match=1, level_match=2, profile_match=1)})
    app = open_tab(reopen(), ":material/settings: Settings")
    assert company_rows(app)["Acme AI"]["Status"] == "💤 Nothing relevant in 30 days"


def test_a_relevant_job_older_than_30_days_still_flags_the_company(daily_run):
    daily_run(JOBS, ANSWERS)
    with db.connect() as conn:
        conn.execute("UPDATE jobs SET first_seen = ?", (days_ago(40),))
    app = open_tab(reopen(), ":material/settings: Settings")
    assert company_rows(app)["Acme AI"]["Status"].startswith("💤")


def test_failing_feed_shows_its_streak(dashboard):
    def broken_feed(ats_id):
        raise TimeoutError("The read operation timed out")

    app = open_tab(dashboard([], feed=broken_feed), ":material/settings: Settings")
    acme = company_rows(app)["Acme AI"]
    assert acme["Failed runs in a row"] == 1 and acme["Status"] == "Failed last run"


# ------------------------------------------------------------ undo dismiss

def test_undo_after_dismiss_restores_the_job_and_its_reason(dashboard):
    app = dashboard(JOBS, ANSWERS)
    key = key_of("Strong Fit Role")
    app.button(key=f"why0_tr_{key}").click().run()  # dismissed with a reason
    assert statuses()["Strong Fit Role"] == "dismissed"
    assert "gone" in row_of(app, "Strong Fit Role")  # struck through in the list

    app.button(key="undo_tr").click().run()
    assert not app.exception, app.exception
    assert statuses()["Strong Fit Role"] == "new"
    with db.connect() as conn:
        assert conn.execute("SELECT dismiss_reason FROM jobs WHERE key = ?", (key,)).fetchone()[0] is None
    assert "gone" not in row_of(app, "Strong Fit Role")
    assert header(app)["to triage"] == 2
    assert not [b for b in app.button if b.key == "undo_tr"]  # used up


def test_undo_also_restores_a_saved_job_dismissed_in_explore(dashboard):
    app = dashboard(JOBS, ANSWERS)
    key = key_of("Decent Fit Role")
    db.set_status(key, "saved")
    app = open_tab(app, ":material/search: Explore")
    app.session_state["ex_cur"] = key
    app.run()
    app.button(key=f"dismiss_ex_{key}").click().run()
    assert statuses()["Decent Fit Role"] == "dismissed"
    app.button(key="undo_ex").click().run()
    assert statuses()["Decent Fit Role"] == "saved"


def test_undo_disappears_after_10_seconds(dashboard, monkeypatch):
    import ui_split
    clock = [1000.0]
    monkeypatch.setattr(ui_split, "_clock", lambda: clock[0])
    app = dashboard(JOBS, ANSWERS)
    app.button(key=f"dismiss_tr_{key_of('Strong Fit Role')}").click().run()
    clock[0] += 9
    app.run()
    assert [b for b in app.button if b.key == "undo_tr"]
    clock[0] += 2
    app.run()
    assert not [b for b in app.button if b.key == "undo_tr"]
    assert statuses()["Strong Fit Role"] == "dismissed"


# ------------------------------------------------------------ Explore presets

EXPLORE = ":material/search: Explore"
PRESET_JOBS = START_JOBS + [posting("Weak July Role")]
PRESET_ANSWERS = {**START_ANSWERS,
                  "Weak July Role": model_answer(role_match=2, level_match=5, profile_match=3, start_month="2027-07")}


def preset_button(app, label):
    return next(b for b in app.button if b.key and b.key.startswith("preset_") and b.label == label)


def test_a_built_in_preset_applies_its_filters_in_one_click(dashboard):
    app = open_tab(dashboard(PRESET_JOBS, PRESET_ANSWERS), EXPLORE)
    assert len(triage_titles(app)) == 4
    preset_button(app, "Strong & fits start").click().run()
    assert not app.exception, app.exception
    assert sorted(triage_titles(app)) == ["No Start Date", "Starts July"]
    assert app.session_state["f_min_score"] == 70


def test_current_filters_can_be_saved_as_a_preset_that_survives_a_restart(dashboard):
    app = open_tab(dashboard(PRESET_JOBS, PRESET_ANSWERS), EXPLORE)
    app.text_input(key="f_keywords").input("July").run()
    app.text_input(key="preset_name").input("July only").run()
    app.button(key="preset_save").click().run()
    assert not app.exception, app.exception

    restarted = open_tab(AppTest.from_file(APP, default_timeout=30), EXPLORE)
    assert len(triage_titles(restarted)) == 4
    preset_button(restarted, "July only").click().run()
    assert sorted(triage_titles(restarted)) == ["Starts July", "Weak July Role"]

    restarted.button(key="preset_del_0").click().run()
    assert not [b for b in restarted.button if b.label == "July only"]


# ------------------------------------------------------------------ theme

SETTINGS = ":material/settings: Settings"


@pytest.fixture
def restore_theme():
    from streamlit import config
    before = {name: config.get_option(f"theme.{name}") for name in ("base", "backgroundColor", "textColor")}
    yield
    for name, value in before.items():
        config.set_option(f"theme.{name}", value)


def page_css(app) -> str:
    return next(m.value for m in app.markdown if "<style>" in m.value)


def test_theme_is_cream_until_you_pick_dark_and_dark_is_remembered(dashboard, restore_theme):
    from streamlit import config
    app = dashboard(JOBS, ANSWERS)
    assert "--paper-card:#FFFCF6" in page_css(app)

    app = open_tab(app, SETTINGS)
    app.segmented_control(key="theme_choice").set_value("Dark").run()
    assert not app.exception, app.exception
    assert "--paper-card:#26221D" in page_css(app)
    assert config.get_option("theme.base") == "dark"

    restarted = AppTest.from_file(APP, default_timeout=30)
    restarted.run()
    assert "--paper-card:#26221D" in page_css(restarted)  # remembered across restarts

    restarted = open_tab(restarted, SETTINGS)
    restarted.segmented_control(key="theme_choice").set_value("Cream").run()
    assert "--paper-card:#FFFCF6" in page_css(restarted)
    assert config.get_option("theme.base") == "light"


def test_triage_waits_for_the_score_before_showing_a_job(daily_run):
    """A big feed can leave thousands of jobs waiting for the AI: they must not
    flood Triage or its count. They appear once they have a score."""
    daily_run(JOBS, ANSWERS)
    with db.connect() as conn:
        conn.execute("UPDATE jobs SET fit_score = NULL WHERE title = 'Decent Fit Role'")
    st.cache_data.clear()
    app = AppTest.from_file(APP, default_timeout=30)
    app.run()
    assert not app.exception, app.exception
    assert triage_titles(app) == ["Strong Fit Role"]
    assert header(app)["to triage"] == 1
