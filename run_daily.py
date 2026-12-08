"""The daily job: fetch every company's postings and store them.

Run it by hand with:   uv run python run_daily.py
(A LaunchAgent runs it every morning at 07:30. A second one runs
`run_daily.py --catch-up` every hour: it updates only if the last good
update is over 20 hours old, e.g. when the Mac slept through 07:30.
See launchd/.)

Steps:
  0. back up the database (backups/, newest 14 kept) and delete daily logs
     over 30 days old (logs/daily-YYYY-MM-DD.log; each run also writes there)
  1. load the company list (data/companies.yaml) into the database
  2. wait for the network if the Mac is just waking up, then download each
     company's current postings (many companies at a time, each site retried on its own)
  3. apply the cheap pre-filter to each job
  4. save: new jobs are added, missing jobs are eventually marked closed
  5. AI scoring of new jobs (scoring.py), for up to 25 minutes
  6. a Mac notification if strong new jobs arrived (score 80 or more: the best 3)
  7. a reminder for jobs you saved whose application deadline is 3 days away or less
  8. on Sundays, the weekly review notification (weekly_review.py)
"""

import argparse
import re
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml

import db
from fetchers import FETCHERS
from models import Company, Job
from prefilter import filter_reason, title_matches
from refilter import refilter
from scoring import score_pending

COMPANIES_FILE = Path(__file__).parent / "data" / "companies.yaml"
# The first run has thousands of jobs to score; later runs only a few dozen.
# This cap stops a run from going on for hours: the rest waits for the next run
# (newest postings are scored first). 25 minutes: the 07:30 update is done by about 08:00.
SCORING_MINUTES_PER_RUN = 25
# If the Mac is half-asleep at 07:30, the network drops and many sites fail.
# Failed companies are tried again after these waits (in seconds).
RETRY_WAITS = [30, 120, 300, 600]
# How many sites are read at the same time (each site also has its own limit:
# see SITE_LIMITS in fetchers/base.py).
SITES_AT_ONCE = 16
# At 07:30 the Mac is often just waking up, without network for a few minutes. The
# update first waits (up to this long) for the network, checking every few seconds.
NETWORK_WAIT_MINUTES = 20
NETWORK_CHECK_SECONDS = 15
# The network check opens (and closes) a connection to Greenhouse's job boards,
# which most companies use. Nothing is sent.
NETWORK_CHECK_HOST = ("boards-api.greenhouse.io", 443)
# A notification is shown for new jobs that pass every rule and score at least this.
NOTIFY_MIN_SCORE = 80
# Notification titles start with the product's name.
APP_NAME = "Shortlist"
# A job you saved gets one reminder when its application deadline is this many days away (or less).
REMINDER_DAYS = 3
# "New" = first seen in the last 2 days (a job found yesterday but scored today
# still counts; old jobs scored again after "Rescore everything" do not).
NEW_JOB_DAYS = 2
# --catch-up runs the update only if the last good one is older than this.
CATCH_UP_AFTER_HOURS = 20
# ...and not if another update started less than this ago and is still going.
RUN_MAX_HOURS = 3
DASHBOARD_URL = "http://localhost:8501"
# Each run also writes its log to logs/daily-YYYY-MM-DD.log; those older than this are deleted.
LOG_DIR = Path(__file__).parent / "logs"
LOGS_KEPT_DAYS = 30
DAILY_LOG = re.compile(r"daily-(\d{4}-\d{2}-\d{2})\.log")


def load_seed_companies() -> list[Company]:
    data = yaml.safe_load(COMPANIES_FILE.read_text())
    return [Company(**entry) for entry in data["companies"]]


def fetch_one(company) -> list[Job]:
    return FETCHERS[company["ats"]](company["ats_id"])


def network_up() -> bool:
    """Can the Mac reach the job sites? Tests replace this."""
    try:
        socket.create_connection(NETWORK_CHECK_HOST, timeout=5).close()
        return True
    except OSError:
        return False


def wait_for_network(log=print) -> None:
    """Wait until the network is up (at most NETWORK_WAIT_MINUTES), so every site is
    read as soon as it is back, instead of failing and waiting for its retries."""
    if network_up():
        return
    log(f"No network yet (the Mac may be waking up): waiting for it, up to {NETWORK_WAIT_MINUTES} minutes...")
    started = time.monotonic()
    while time.monotonic() - started < NETWORK_WAIT_MINUTES * 60:
        time.sleep(NETWORK_CHECK_SECONDS)
        if network_up():
            log(f"Network back after {time.monotonic() - started:.0f} seconds.")
            return
    log("Still no network: trying the sites anyway.")


def mac_notification(title: str, message: str) -> None:
    """Show a macOS notification. Nothing leaves the Mac.
    The text goes in as arguments, so quotes in company names can't break the script.
    (AppleScript notifications can't open a link when clicked: clicking just
    dismisses it, so the message says where the dashboard is.)"""
    subprocess.run(
        ["osascript", "-e", "on run argv", "-e",
         "display notification (item 2 of argv) with title (item 1 of argv)", "-e", "end run",
         title, message],
        check=False, timeout=30,
    )


# Tests replace this, so they never show a real notification.
notify = mac_notification


def notify_strong_new_jobs(run_started_at: str, log=print) -> None:
    """One notification for the new jobs scored NOTIFY_MIN_SCORE or more: the 3 best as
    "Title · Company · score", then the dashboard address. None if there are none."""
    first_seen_since = (datetime.fromisoformat(run_started_at) - timedelta(days=NEW_JOB_DAYS)).isoformat(timespec="seconds")
    jobs = db.strong_new_jobs(run_started_at, first_seen_since, NOTIFY_MIN_SCORE)
    if not jobs:
        return
    title = f"{APP_NAME}: {len(jobs)} new job{'s' if len(jobs) > 1 else ''} scored {NOTIFY_MIN_SCORE}+"
    best = [f"{job['title']} · {job['company']} · {job['fit_score']}" for job in jobs[:3]]
    try:  # a notification problem must not fail the update
        notify(title, "\n".join(best + [f"Open {DASHBOARD_URL}"]))
        log(f"Notification: {title} ({'; '.join(best)}).")
    except Exception as error:
        log(f"Notification FAILED: {error}")


def today() -> date:
    """Your Mac's date. Tests replace this to pretend it is Sunday."""
    return date.today()


def weekly_review_due() -> bool:
    """Once per week: on Sunday, or, if the Mac was off all Sunday, at the first
    run after it (that week). A new install doesn't send one mid-week."""
    day = today()
    sunday = db.last_sunday(day)
    if db.weekly_review_sent(sunday):
        return False
    if day == sunday:
        return True
    yesterday = day - timedelta(days=1)
    # Missed Sunday: the tool was in use before Sunday, and nothing ran from Sunday until today.
    return db.ran_before(sunday) and not db.ran_between(sunday, yesterday)


def notify_weekly_review(log=print) -> None:
    """The weekly review notification: counts of what needs attention (see weekly_review.py)."""
    if not weekly_review_due():
        return
    import weekly_review  # loads the dashboard helpers: only when needed

    try:  # a review problem must not fail the update
        text = weekly_review.summary(weekly_review.build())
        if text:
            notify(f"{APP_NAME} · weekly review", f"{text}. Open {DASHBOARD_URL}")
        db.record_weekly_review(db.last_sunday(today()))
        log(f"Weekly review: {text or 'nothing needs attention'}.")
    except Exception as error:
        log(f"Weekly review FAILED: {error}")


def notify_deadlines(log=print) -> None:
    """Once per job: a reminder when a job you saved (not applied to yet) has its
    application deadline in the next REMINDER_DAYS days. If the Mac was off on the
    first of those days, the reminder comes at the next run before the deadline."""
    day = today()
    jobs = db.deadlines_to_remind(day, REMINDER_DAYS)
    if not jobs:
        return
    try:  # a reminder problem must not fail the update
        if len(jobs) == 1:
            days_left = (date.fromisoformat(jobs[0]["apply_by"]) - day).days
            when = {0: "today", 1: "tomorrow"}.get(days_left, f"in {days_left} days")
            title = f"{APP_NAME}: deadline {when}"
        else:
            title = f"{APP_NAME}: {len(jobs)} deadlines in the next {REMINDER_DAYS} days"
        lines = [f"{job['title']} · {job['company']} · apply by {_short_date(job['apply_by'])}" for job in jobs]
        notify(title, "\n".join(lines + [f"Open {DASHBOARD_URL}"]))
        db.record_reminders([job["key"] for job in jobs], "deadline")  # only once shown: never twice
        log(f"Deadline reminder: {'; '.join(lines)}.")
    except Exception as error:
        log(f"Deadline reminder FAILED: {error}")


def _short_date(iso_day: str) -> str:
    """'2026-12-12' -> 'Sat 12 Dec'."""
    day = date.fromisoformat(iso_day)
    return f"{day:%a} {day.day} {day:%b}"


def delete_old_daily_logs(log=print) -> None:
    """Delete logs/daily-YYYY-MM-DD.log files older than LOGS_KEPT_DAYS (by the date in
    the name). Any other file in logs/ (daily.log, dashboard.log...) is never touched."""
    if not LOG_DIR.is_dir():
        return
    cutoff = datetime.now().date() - timedelta(days=LOGS_KEPT_DAYS)
    for path in LOG_DIR.iterdir():
        match = DAILY_LOG.fullmatch(path.name)
        if not match or not path.is_file():
            continue
        try:
            day = datetime.strptime(match.group(1), "%Y-%m-%d").date()
        except ValueError:
            continue
        if day < cutoff:
            path.unlink()
            log(f"Old log deleted: {path.name}")


def with_daily_log(log):
    """`log`, plus a copy of every message in today's logs/daily-YYYY-MM-DD.log."""
    def both(message: str) -> None:
        log(message)
        try:  # a log file problem must not fail the update
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            with open(LOG_DIR / f"daily-{datetime.now():%Y-%m-%d}.log", "a") as file:
                file.write(f"{datetime.now():%H:%M:%S} {message}\n")
        except OSError:
            pass
    return both


def run(log=print) -> dict:
    log = with_daily_log(log)
    try:
        delete_old_daily_logs(log)
    except OSError as error:
        log(f"Old log cleanup FAILED: {error}")
    db.init_db()
    try:  # a failed backup must not stop the update
        log(f"Backup: {db.backup().name}")
    except Exception as error:
        log(f"Backup FAILED: {error}")
    seed = load_seed_companies()
    db.sync_companies(seed)
    title_keywords = {c.id: c.title_keywords for c in seed if c.title_keywords}
    run_started_at = db.now()
    run_id = db.start_run()

    stats = {"companies_ok": 0, "companies_failed": 0, "jobs_seen": 0, "jobs_new": 0, "jobs_closed": 0}
    lines: list[str] = []

    note_lock = threading.Lock()  # sites report from several threads at once

    def note(message: str) -> None:
        with note_lock:
            lines.append(message)
            log(message)

    companies = [c for c in db.active_companies() if c["ats"] in FETCHERS]
    sites_at_once = threading.Semaphore(SITES_AT_ONCE)

    def fetch_with_retries(company):
        """One company's postings, tried again after each of RETRY_WAITS if it fails.
        Each site waits on its own, so a slow site (Microsoft) never holds up the
        retries of the others. Returns (jobs, None), or (None, the last error)."""
        for wait in [*RETRY_WAITS, None]:
            with sites_at_once:  # not held while waiting to retry
                try:
                    return fetch_one(company), None
                except Exception as error:  # one broken site must not stop the run
                    failure = error
            if wait is None:
                return None, failure
            note(f"FAILED  {company['name']}: {failure} (will retry in {wait} seconds)")
            time.sleep(wait)

    wait_for_network(note)
    failed = []
    # Downloading is mostly waiting, so many sites are read at the same time
    # (fetchers/base.py limits how many requests each site gets at once).
    # The database is written here, in one thread, as each site finishes.
    with ThreadPoolExecutor(max_workers=max(len(companies), 1)) as pool:
        futures = {pool.submit(fetch_with_retries, c): c for c in companies}
        for future in as_completed(futures):
            company = futures[future]
            jobs, error = future.result()
            if error is not None:  # only the last try counts as a failure
                failed.append(company)
                db.record_fetch_result(company["id"], ok=False, error=str(error))
                stats["companies_failed"] += 1
                note(f"FAILED  {company['name']}: {error}")
                continue

            seen = len(jobs)
            keywords = title_keywords.get(company["id"])
            if keywords:  # huge feeds: drop unrelated jobs before they reach the database
                jobs = [job for job in jobs if title_matches(job.title, keywords)]
            fetched = [(job, filter_reason(job.title, job.location, job.description, job.posted_at,
                                              starred=bool(company["starred"]), category=company["category"]))
                       for job in jobs]
            new, closed = db.save_fetched_jobs(company["id"], fetched)
            db.record_fetch_result(company["id"], ok=True)
            kept = sum(1 for _, reason in fetched if reason is None)
            stats["companies_ok"] += 1
            stats["jobs_seen"] += seen
            stats["jobs_new"] += new
            stats["jobs_closed"] += closed
            note(f"ok      {company['name']}: {seen} jobs"
                 + (f", {len(jobs)} match its title keywords" if keywords else "")
                 + f" ({kept} kept), {new} new, {closed} closed")

    note(
        f"Fetch done: {stats['companies_ok']} companies ok, {stats['companies_failed']} failed, "
        f"{stats['jobs_seen']} jobs seen, {stats['jobs_new']} new, {stats['jobs_closed']} closed."
    )

    # Jobs already in the database age too: re-apply the rules (e.g. "over a month old").
    changed = refilter()
    note(f"Rules re-applied: {changed['removed']} jobs removed, {changed['restored']} restored.")

    # Step 5: AI scoring of jobs that have no score yet (best candidates first).
    scored = {"scored": 0, "tokens": 0}
    try:
        scored = score_pending(max_minutes=SCORING_MINUTES_PER_RUN, log=note)
    except Exception as error:  # no profile or key yet: fetching still counts
        note(f"Scoring skipped: {error}")

    db.finish_run(run_id, stats, lines, failed_companies=[c["name"] for c in failed])
    db.add_scoring_stats(run_id, scored["scored"], scored["tokens"])
    notify_strong_new_jobs(run_started_at, log=log)
    notify_deadlines(log=log)
    notify_weekly_review(log=log)
    return stats


def start_ollama() -> None:
    """Make sure Ollama's background server is up (needed for scoring). No window opens."""
    import scoring
    scoring.ensure_ollama_running()


def catch_up_reason() -> str | None:
    """Why a catch-up update is needed, or None if the last good update is recent enough."""
    db.init_db()
    now = datetime.now(timezone.utc)
    if db.run_started_since((now - timedelta(hours=RUN_MAX_HOURS)).isoformat(timespec="seconds")):
        return None  # an update is running right now (e.g. the 07:30 one)
    last = db.last_successful_run_at()
    if last is None:
        return "no successful update yet"
    hours = (now - datetime.fromisoformat(last)).total_seconds() / 3600
    if hours <= CATCH_UP_AFTER_HOURS:
        return None
    return f"last successful update was {hours:.0f} hours ago"


def main(argv: list[str] | None = None, log=print) -> dict | None:
    parser = argparse.ArgumentParser(description="Fetch, filter and score every company's jobs.")
    parser.add_argument("--catch-up", action="store_true",
                        help=f"only update if the last successful update is over {CATCH_UP_AFTER_HOURS} hours old")
    args = parser.parse_args(argv)
    if args.catch_up:
        reason = catch_up_reason()
        if reason is None:
            return None  # nothing to do: exit quietly
        log(f"=== {datetime.now():%a %d %b %H:%M} catch-up: {reason}")
        start_ollama()
    return run(log=log)


if __name__ == "__main__":
    main()
