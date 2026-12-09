"""Test seam 1: the whole daily update, against a temporary database, with
fake job feeds and a fake model. Nothing touches the network or Ollama.

Usage in a test:
    result = daily_run([posting("AI Deployment Strategist"), ...])
    result.job("AI Deployment Strategist")["filtered_reason"]
"""

from datetime import date, datetime, timedelta, timezone

import pytest

import application_kit
import db
import run_daily
import scoring
from fetchers.base import html_to_text
from models import Company, Job

COMPANY = Company(id="acme", name="Acme AI", category="startup", ats="fake", ats_id="acme",
                  careers_url="https://acme.example/careers", domain="acme.example")


def posting(title, location="Paris, France", description="Join our team.", days_old=2, html=None):
    """A job as a feed would return it. `html` goes through the real HTML cleanup."""
    return Job(
        ats_job_id=title.lower().replace(" ", "-"), title=title, location=location,
        url=f"https://acme.example/jobs/{abs(hash(title))}",
        description=html_to_text(html) if html is not None else description,
        posted_at=datetime.now(timezone.utc) - timedelta(days=days_old),
    )


def model_answer(**overrides) -> scoring.JobScore:
    """A plausible model answer for a good-fit job; override any field."""
    fields = dict(role_match=8, level_match=9, profile_match=7, matches=["AI deployment"], concerns=[],
                  reason="Good fit.", role_family="customer_facing_tech", contract_type="cdi",
                  years_required=None, start_date_hint=None, start_month="unknown", apply_by=None, language="en", is_tech_ai_data_role=True)
    return scoring.JobScore(**{**fields, **overrides})


class RunResult:
    def __init__(self, stats, notifications):
        self.stats = stats
        self.notifications = notifications  # (title, message) pairs the run would have shown

    def job(self, title):
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE title = ?", (title,)).fetchone()
        assert row is not None, f"no job titled {title!r}"
        return dict(row)


@pytest.fixture
def tracker(tmp_path, monkeypatch):
    """Point the app at an empty temporary database and fake the outside world."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "tracker.db")
    monkeypatch.setattr(db, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(run_daily, "LOG_DIR", tmp_path / "logs")  # never the real logs/
    monkeypatch.setattr(run_daily, "RETRY_WAITS", [0])
    monkeypatch.setattr(run_daily, "load_seed_companies", lambda: [COMPANY])
    monkeypatch.setattr(scoring, "system_prompt", lambda: "test prompt")
    monkeypatch.setattr(scoring, "PROFILE_DIR", tmp_path / "profile")  # never the real profile
    monkeypatch.setattr(scoring, "free_model_memory", lambda: None)
    monkeypatch.setattr(run_daily, "notify", lambda title, message: None)  # never a real notification
    monkeypatch.setattr(run_daily, "start_ollama", lambda: None)
    monkeypatch.setattr(run_daily, "network_up", lambda: True)  # never checks the real network
    monkeypatch.setattr(scoring, "ensure_ollama_running", lambda: True)  # never starts the real Ollama
    monkeypatch.setattr(scoring, "network_up", lambda url: True)  # no real network checks
    monkeypatch.setattr(scoring, "NETWORK_POLL_SECONDS", 0)
    monkeypatch.setattr(application_kit, "_launch_worker", lambda: None)  # tests call application_kit.work()
    # A Wednesday, so the Sunday weekly review stays out of tests that don't ask for it.
    monkeypatch.setattr(run_daily, "today", lambda: date(2026, 12, 9))
    return tmp_path


@pytest.fixture
def daily_run(tracker, monkeypatch):
    """Run the daily update with these postings. `answers` maps a title to the
    fake model's answer for it (default: a good-fit answer). `company` and
    `feed` let a test run a real fetcher (see tests/test_fetchers.py);
    `companies` runs several companies, all read with `feed`."""

    def run(postings, answers=None, feed=None, company=COMPANY, companies=None):
        answers = answers or {}
        companies = companies or [company]
        monkeypatch.setattr(run_daily, "load_seed_companies", lambda: companies)
        monkeypatch.setattr(run_daily, "FETCHERS", {c.ats: feed or (lambda ats_id: postings) for c in companies})

        def fake_model(system, user, model=None):
            title = next(line[len("Title: "):] for line in user.splitlines() if line.startswith("Title: "))
            if title in answers:
                return answers[title], 100
            return model_answer(), 100

        monkeypatch.setattr(scoring, "call_model", fake_model)
        notifications = []
        monkeypatch.setattr(run_daily, "notify", lambda title, message: notifications.append((title, message)))
        return RunResult(run_daily.run(log=lambda message: None), notifications)

    return run
