"""The daily job: fetch every company's postings and store them.

Run it by hand with:   uv run python run_daily.py
(A LaunchAgent runs it every morning at 07:30.)

Steps:
  0. back up the database (backups/, newest 14 kept)
  1. load the company list (data/companies.yaml) into the database
  2. download each company's current postings (several companies at a time)
  3. apply the cheap pre-filter to each job
  4. save: new jobs are added, missing jobs are eventually marked closed
  5. AI scoring of new jobs (scoring.py)
"""

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import yaml

import db
from fetchers import FETCHERS
from models import Company, Job
from prefilter import filter_reason
from refilter import refilter
from scoring import score_pending

COMPANIES_FILE = Path(__file__).parent / "data" / "companies.yaml"
# The first run has thousands of jobs to score; later runs only a few dozen.
# This cap stops a run from going on for hours: the rest waits for the next run.
SCORING_MINUTES_PER_RUN = 60
# If the Mac is half-asleep at 07:30, the network drops and many sites fail.
# Failed companies are tried again after these waits (in seconds).
RETRY_WAITS = [30, 120, 300, 600]


def load_seed_companies() -> list[Company]:
    data = yaml.safe_load(COMPANIES_FILE.read_text())
    return [Company(**entry) for entry in data["companies"]]


def fetch_one(company) -> list[Job]:
    return FETCHERS[company["ats"]](company["ats_id"])


def run(log=print) -> dict:
    db.init_db()
    try:  # a failed backup must not stop the update
        log(f"Backup: {db.backup().name}")
    except Exception as error:
        log(f"Backup FAILED: {error}")
    db.sync_companies(load_seed_companies())
    run_id = db.start_run()

    stats = {"companies_ok": 0, "companies_failed": 0, "jobs_seen": 0, "jobs_new": 0, "jobs_closed": 0}
    lines: list[str] = []

    def note(message: str) -> None:
        lines.append(message)
        log(message)

    companies = [c for c in db.active_companies() if c["ats"] in FETCHERS]

    def fetch_all(batch, last_try):
        failed = []
        # Downloading is slow and mostly waiting, so we ask 8 sites at the same time.
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = {pool.submit(fetch_one, c): c for c in batch}
            for future in as_completed(futures):
                company = futures[future]
                try:
                    jobs = future.result()
                except Exception as error:  # one broken site must not stop the run
                    failed.append(company)
                    if last_try:
                        db.record_fetch_result(company["id"], ok=False, error=str(error))
                        stats["companies_failed"] += 1
                    note(f"FAILED  {company['name']}: {error}" + ("" if last_try else " (will retry)"))
                    continue

                fetched = [(job, filter_reason(job.title, job.location, job.description, job.posted_at,
                                                  starred=bool(company["starred"])))
                           for job in jobs]
                new, closed = db.save_fetched_jobs(company["id"], fetched)
                db.record_fetch_result(company["id"], ok=True)
                kept = sum(1 for _, reason in fetched if reason is None)
                stats["companies_ok"] += 1
                stats["jobs_seen"] += len(jobs)
                stats["jobs_new"] += new
                stats["jobs_closed"] += closed
                note(f"ok      {company['name']}: {len(jobs)} jobs ({kept} kept), {new} new, {closed} closed")
        return failed

    failed = fetch_all(companies, last_try=not RETRY_WAITS)
    for attempt, wait in enumerate(RETRY_WAITS, start=1):
        if not failed:
            break
        note(f"{len(failed)} companies failed; trying again in {wait} seconds...")
        time.sleep(wait)
        failed = fetch_all(failed, last_try=attempt == len(RETRY_WAITS))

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

    db.finish_run(run_id, stats, lines)
    db.add_scoring_stats(run_id, scored["scored"], scored["tokens"])
    return stats


if __name__ == "__main__":
    run()
