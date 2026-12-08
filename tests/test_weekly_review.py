"""The weekly review (issue #22): every Sunday, a Mac notification with counts,
and a dashboard card listing each item with its link. Same seams as the other
tests: the daily run (notifications) and the real dashboard (the card)."""

from datetime import date, datetime, timedelta, timezone

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import db
import run_daily
from conftest import model_answer, posting
from models import Company
from test_dashboard import APP

SUNDAY = date(2026, 12, 6)
MONDAY, SATURDAY = SUNDAY + timedelta(days=1), SUNDAY - timedelta(days=1)

STRONG = {"Strong Fit Role": model_answer(role_match=10, level_match=10, profile_match=8),   # 95
          "Weak Fit Role": model_answer(role_match=2, level_match=5, profile_match=3)}        # 32


@pytest.fixture
def on_day(monkeypatch):
    """Pretend the run happens on this (local) day."""
    return lambda day: monkeypatch.setattr(run_daily, "today", lambda: day)


def weekly(result):
    return [message for title, message in result.notifications if title == "Job Tracker · weekly review"]


def test_sunday_run_shows_the_weekly_review_with_counts_and_the_dashboard_url(daily_run, on_day):
    on_day(SUNDAY)
    result = daily_run([posting("Strong Fit Role"), posting("Weak Fit Role")], STRONG)
    assert weekly(result) == ["1 strong new job this week. Open http://localhost:8501"]


def run_on(daily_run, on_day, day):
    on_day(day)
    result = daily_run([posting("Strong Fit Role"), posting("Weak Fit Role")], STRONG)
    return weekly(result)


def push_runs_back(days):
    """Move every recorded run `days` days into the past (local dates are what count)."""
    with db.connect() as conn:
        for row in conn.execute("SELECT id, started_at FROM runs").fetchall():
            at = datetime.fromisoformat(row["started_at"]) - timedelta(days=days)
            conn.execute("UPDATE runs SET started_at = ? WHERE id = ?", (at.isoformat(timespec="seconds"), row["id"]))


def test_the_weekly_review_is_shown_only_once_on_sunday(daily_run, on_day):
    assert len(run_on(daily_run, on_day, SUNDAY)) == 1
    assert run_on(daily_run, on_day, SUNDAY) == []   # the hourly catch-up, later that Sunday
    assert run_on(daily_run, on_day, MONDAY) == []


def test_no_weekly_review_on_other_days(daily_run, on_day):
    assert run_on(daily_run, on_day, SATURDAY) == []


def test_a_missed_sunday_is_caught_up_by_the_next_run(daily_run, on_day):
    run_on(daily_run, on_day, SATURDAY)
    # The Mac was off all Sunday: put Saturday's run on that Saturday (runs are stamped with the real clock).
    push_runs_back(days=(date.today() - SATURDAY).days)
    assert len(run_on(daily_run, on_day, MONDAY)) == 1
    assert run_on(daily_run, on_day, MONDAY + timedelta(days=1)) == []


def test_a_new_install_does_not_send_a_review_mid_week(daily_run, on_day):
    assert run_on(daily_run, on_day, MONDAY) == []


# ------------------------------------------- what the review lists

def key_of(title):
    with db.connect() as conn:
        return conn.execute("SELECT key FROM jobs WHERE title = ?", (title,)).fetchone()[0]


def saved_days_ago(title, days):
    db.set_status(key_of(title), "saved")
    at = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    with db.connect() as conn:
        conn.execute("UPDATE jobs SET status_updated_at = ? WHERE title = ?", (at, title))


def add_manual(company_id, name):
    db.add_company(Company(id=company_id, name=name, category="corporate", ats="manual", ats_id=None,
                           careers_url=f"https://{company_id}.example/careers"))


PIPELINE_JOBS = ["Saved Long Ago", "Saved Yesterday", "Applied With Next Step", "Applied With Follow Up",
                 "Applied On Track"]


@pytest.fixture
def busy_week(daily_run):
    """A week with something in every section of the review, built before the Sunday run."""
    daily_run([posting(t) for t in PIPELINE_JOBS], {t: model_answer(role_match=5, level_match=5, profile_match=5)
                                                    for t in PIPELINE_JOBS})  # 50: not strong
    saved_days_ago("Saved Long Ago", 6)
    saved_days_ago("Saved Yesterday", 1)
    for title in PIPELINE_JOBS[2:]:
        db.set_status(key_of(title), "applied")
    db.update_application(key_of("Applied With Next Step"), {"next_step": "Send case study", "next_step_date": "2020-01-10"})
    db.update_application(key_of("Applied With Follow Up"), {"follow_up_date": "2020-02-01"})
    db.update_application(key_of("Applied On Track"), {"next_step": "Interview", "next_step_date": "2099-01-01",
                                                       "follow_up_date": "2099-01-01"})
    add_manual("vinci", "Vinci")
    return daily_run


def test_the_review_counts_saved_jobs_overdue_steps_and_companies_to_check(busy_week, on_day):
    on_day(SUNDAY)
    result = busy_week([posting(t) for t in PIPELINE_JOBS] + [posting("Strong Fit Role")], STRONG)
    assert weekly(result) == ["1 strong new job this week, 1 saved job not applied for 5+ days, "
                              "2 overdue next steps or follow-ups, 1 company to check by hand. "
                              "Open http://localhost:8501"]


# ------------------------------------------- the dashboard card

def open_dashboard():
    st.cache_data.clear()
    app = AppTest.from_file(APP, default_timeout=30)
    app.run()
    assert not app.exception, app.exception
    return app


def card(app):
    """The weekly review card: its label and the text inside it (None when not shown)."""
    found = [e for e in app.expander if e.label.startswith("Weekly review")]
    if not found:
        return None
    box = found[0]
    return box.label, "\n".join(m.value for m in box.markdown), box


def test_the_card_lists_each_item_with_its_link(busy_week):
    busy_week([posting(t) for t in PIPELINE_JOBS] + [posting("Strong Fit Role")], STRONG)
    label, text, box = card(open_dashboard())
    assert label == "Weekly review · 5 to look at"
    with db.connect() as conn:
        url = {r["title"]: r["url"] for r in conn.execute("SELECT title, url FROM jobs")}
    assert f'href="{url["Strong Fit Role"]}"' in text and "fit 95" in text
    assert f'href="{url["Saved Long Ago"]}"' in text and "saved 6 days ago" in text
    assert "Saved Yesterday" not in text and "Applied On Track" not in text
    assert "Send case study was due 10 Jan" in text and "follow-up was due 01 Feb" in text
    assert "Vinci" in text
    assert [b.proto.url for b in box.get("link_button")] == ["https://vinci.example/careers"]


def test_no_card_when_nothing_needs_attention(daily_run):
    daily_run([posting("Weak Fit Role")], STRONG)
    assert card(open_dashboard()) is None


def test_showing_the_card_changes_nothing(busy_week):
    busy_week([posting(t) for t in PIPELINE_JOBS] + [posting("Strong Fit Role")], STRONG)
    with db.connect() as conn:
        before = conn.execute("SELECT key, status, status_updated_at, seen_at FROM jobs ORDER BY key").fetchall()
    open_dashboard()
    with db.connect() as conn:
        after = conn.execute("SELECT key, status, status_updated_at, seen_at FROM jobs ORDER BY key").fetchall()
    assert [tuple(r) for r in after] == [tuple(r) for r in before]
    assert all(r["seen_at"] is None for r in after)


def test_checked_in_the_card_takes_the_company_off_the_review(busy_week):
    busy_week([posting(t) for t in PIPELINE_JOBS], STRONG)
    app = open_dashboard()
    app.button(key="checked_weekly_vinci").click().run()
    assert not app.exception, app.exception
    assert "Vinci" not in card(app)[1] and not card(app)[2].get("link_button")


def test_a_dismissed_strong_job_is_not_in_the_review(daily_run):
    daily_run([posting("Strong Fit Role")], STRONG)
    db.set_status(key_of("Strong Fit Role"), "dismissed")
    assert card(open_dashboard()) is None
