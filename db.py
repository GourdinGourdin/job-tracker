"""All database access lives in this one file.

The database is a single SQLite file (tracker.db). Keeping every SQL query
here means that moving to a cloud database later (e.g. Supabase Postgres)
only requires changing this file.
"""

import gzip
import hashlib
import os
import shutil
import json
import sqlite3
from collections.abc import Iterable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from models import Company, Job

DB_PATH = Path(os.environ.get("JOB_TRACKER_DB", Path(__file__).parent / "tracker.db"))

# A job that is missing from its company's feed this many runs in a row is "closed".
MISSED_RUNS_BEFORE_CLOSED = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
    id                TEXT PRIMARY KEY,
    name              TEXT NOT NULL,
    category          TEXT NOT NULL,
    ats               TEXT NOT NULL,
    ats_id            TEXT,
    careers_url       TEXT NOT NULL,
    starred           INTEGER NOT NULL DEFAULT 0,
    active            INTEGER NOT NULL DEFAULT 1,
    last_fetch_at     TEXT,
    last_fetch_ok     INTEGER,
    last_error        TEXT,
    fail_streak       INTEGER NOT NULL DEFAULT 0,
    last_manual_check TEXT
);

CREATE TABLE IF NOT EXISTS jobs (
    key              TEXT PRIMARY KEY,          -- company_id + ':' + ats_job_id
    company_id       TEXT NOT NULL REFERENCES companies(id),
    ats_job_id       TEXT NOT NULL,
    title            TEXT NOT NULL,
    location         TEXT,
    remote           TEXT,
    department       TEXT,
    employment_type  TEXT,
    url              TEXT NOT NULL,
    description      TEXT,
    description_hash TEXT,
    posted_at        TEXT,
    first_seen       TEXT NOT NULL,
    last_seen        TEXT NOT NULL,
    missed_runs      INTEGER NOT NULL DEFAULT 0,
    closed           INTEGER NOT NULL DEFAULT 0,
    filtered_reason  TEXT,                      -- set by the cheap pre-filter
    -- AI scoring (milestone 3)
    fit_score        INTEGER,
    fit_reason       TEXT,
    role_family      TEXT,
    contract_type    TEXT,
    years_required   INTEGER,
    hidden_reason    TEXT,
    -- Your application pipeline
    status           TEXT NOT NULL DEFAULT 'new',
    status_updated_at TEXT,
    applied_at       TEXT,
    contact          TEXT,
    notes            TEXT,
    next_step        TEXT,
    next_step_date   TEXT,
    dismiss_reason   TEXT
);

CREATE TABLE IF NOT EXISTS runs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at       TEXT NOT NULL,
    finished_at      TEXT,
    companies_ok     INTEGER DEFAULT 0,
    companies_failed INTEGER DEFAULT 0,
    jobs_seen        INTEGER DEFAULT 0,
    jobs_new         INTEGER DEFAULT 0,
    jobs_closed      INTEGER DEFAULT 0,
    log              TEXT
);

-- Weekly reviews already shown (issue #22): one row per week, by its Sunday.
CREATE TABLE IF NOT EXISTS weekly_reviews (
    sunday  TEXT PRIMARY KEY,   -- YYYY-MM-DD, your Mac's date
    sent_at TEXT NOT NULL
);

-- Background tasks started from the dashboard (e.g. a rescore), one row per kind.
CREATE TABLE IF NOT EXISTS tasks (
    name        TEXT PRIMARY KEY,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    pid         INTEGER,
    total       INTEGER
);

-- Reminders already shown, so each is shown once per job (kind: 'deadline').
CREATE TABLE IF NOT EXISTS reminders_sent (
    job_key TEXT NOT NULL,
    kind    TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    PRIMARY KEY (job_key, kind)
);

-- Your dashboard choices that must survive a restart (theme, Explore presets...).
-- The value is JSON.
CREATE TABLE IF NOT EXISTS settings (
    name  TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


BACKUP_DIR = DB_PATH.parent / "backups"
BACKUPS_KEPT = 14


def backup(dest_dir: Path | None = None, keep: int = BACKUPS_KEPT) -> Path:
    """Copy the database to backups/tracker-YYYY-MM-DD.db.gz and keep the newest `keep`.
    Uses SQLite's backup API, so it is safe while the dashboard is reading/writing."""
    dest_dir = dest_dir or BACKUP_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    day = datetime.now().strftime("%Y-%m-%d")
    raw = dest_dir / f"tracker-{day}.db"
    src, dst = sqlite3.connect(DB_PATH), sqlite3.connect(raw)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()
    target = raw.with_suffix(".db.gz")
    with open(raw, "rb") as fin, gzip.open(target, "wb", compresslevel=6) as fout:
        shutil.copyfileobj(fin, fout)
    raw.unlink()
    for old in sorted(dest_dir.glob("tracker-*.db.gz"))[:-keep]:
        old.unlink()
    return target


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


# Columns added after the first version. init_db() adds them to an existing
# database file, so you never have to delete tracker.db when the tool grows.
EXTRA_COLUMNS = {
    "jobs": {
        "start_date_hint": "TEXT",
        "language": "TEXT",
        "scored_at": "TEXT",
        "score_model": "TEXT",
        "seen_at": "TEXT",           # unused for now: Triage never marks jobs as seen
        "score_parts": "TEXT",       # JSON: the model's role/level/profile ratings (0-10)
        "matches": "TEXT",           # JSON list: short reasons it fits
        "concerns": "TEXT",          # JSON list: short concerns
        "start_month": "TEXT",       # "YYYY-MM", "asap" or "unknown", from the posting
        "apply_by": "TEXT",          # YYYY-MM-DD application deadline, from the posting
        "profile_hash": "TEXT",      # hash of the profile (brief + CV) the score was made with
        # Contact for the application. Their name is the older `contact` column.
        "contact_role": "TEXT",      # e.g. "Product lead"
        "contact_how": "TEXT",       # how you know them, e.g. "HEC alumni, met at forum"
        "follow_up_date": "TEXT",    # YYYY-MM-DD: when to follow up with them
        "snoozed_until": "TEXT",     # UTC time a job put off with "Later" comes back to Triage
        "page_gone": "TEXT",         # the job page's address when it answered 404: not scored again
    },
    "companies": {
        "domain": "TEXT",            # e.g. mistral.ai, used for the logo
        "last_ok_at": "TEXT",        # time of the last fetch that worked
    },
    "tasks": {
        "job_keys": "TEXT",          # JSON list: the postings an application kit is for
        "error": "TEXT",             # why the task failed, in words to show
    },
    "runs": {
        "jobs_scored": "INTEGER DEFAULT 0",
        "tokens_used": "INTEGER DEFAULT 0",
        "failed_companies": "TEXT",  # JSON list: names of companies that still failed after the retries
    },
}


def init_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        for table, columns in EXTRA_COLUMNS.items():
            existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
            for name, sql_type in columns.items():
                if name not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}")
        # Without this, counting each company's jobs reads every job once per company
        # (about 1 second on each click in the dashboard).
        conn.execute("CREATE INDEX IF NOT EXISTS jobs_by_company ON jobs (company_id, closed)")


# ---------------------------------------------------------------- companies

def sync_companies(companies: list[Company]) -> None:
    """Load the seed list (companies.yaml) into the database.

    New companies are added. For existing ones we update the technical fields
    (name, job system, URL) but keep what you changed in the dashboard
    (starred, active, and the domain once set).
    """
    with connect() as conn:
        for c in companies:
            conn.execute(
                """
                INSERT INTO companies (id, name, category, ats, ats_id, careers_url, starred, domain)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name, category = excluded.category, ats = excluded.ats,
                    ats_id = excluded.ats_id, careers_url = excluded.careers_url,
                    domain = COALESCE(companies.domain, excluded.domain)  -- your edit wins
                """,
                (c.id, c.name, c.category, c.ats, c.ats_id, c.careers_url, int(c.starred), c.domain),
            )


def add_company(c: Company) -> None:
    sync_companies([c])


def all_companies() -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute("SELECT * FROM companies ORDER BY starred DESC, active DESC, name").fetchall()


def active_companies() -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute("SELECT * FROM companies WHERE active = 1 ORDER BY name").fetchall()


def companies_dataframe() -> pd.DataFrame:
    with connect() as conn:
        return pd.read_sql_query(
            """
            SELECT c.*,
                   (SELECT COUNT(*) FROM jobs j WHERE j.company_id = c.id AND j.closed = 0) AS open_jobs
            FROM companies c ORDER BY c.name
            """,
            conn,
        )


# A "relevant" job: passed the rules and scored at least this. Same bar as the
# Triage low-score shelf (ui_common.SHELF_SCORE).
RELEVANT_SCORE = 55
QUIET_DAYS = 30


def company_health() -> pd.DataFrame:
    """One row per company: open jobs, kept (passed the rules), strong (70+, not
    hidden), last successful fetch, fail streak, and the newest relevant job
    (kept, scored RELEVANT_SCORE+) seen in the last QUIET_DAYS days."""
    since = (datetime.now(timezone.utc) - timedelta(days=QUIET_DAYS)).isoformat(timespec="seconds")
    with connect() as conn:
        return pd.read_sql_query(
            """
            SELECT c.*,
                   COALESCE(c.last_ok_at, CASE WHEN c.last_fetch_ok = 1 THEN c.last_fetch_at END) AS last_success,
                   COALESCE(SUM(j.closed = 0), 0) AS open_jobs,
                   COALESCE(SUM(j.closed = 0 AND j.filtered_reason IS NULL), 0) AS kept,
                   COALESCE(SUM(j.closed = 0 AND j.filtered_reason IS NULL AND j.hidden_reason IS NULL
                                AND j.fit_score >= 70 AND j.status != 'dismissed'), 0) AS strong,
                   COALESCE(SUM(j.filtered_reason IS NULL AND j.hidden_reason IS NULL
                                AND j.fit_score >= ? AND j.first_seen >= ?), 0)
                       AS relevant_recent
            FROM companies c LEFT JOIN jobs j ON j.company_id = c.id
            GROUP BY c.id ORDER BY c.name
            """,
            conn, params=(RELEVANT_SCORE, since),
        )


def update_company_domain(company_id: str, domain: str | None) -> None:
    with connect() as conn:
        conn.execute("UPDATE companies SET domain = ? WHERE id = ?", (domain or None, company_id))


def update_company_flags(company_id: str, starred: bool, active: bool) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE companies SET starred = ?, active = ? WHERE id = ?",
            (int(starred), int(active), company_id),
        )


def mark_manual_check(company_id: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE companies SET last_manual_check = ? WHERE id = ?", (now(), company_id))


def record_fetch_result(company_id: str, ok: bool, error: str | None = None) -> None:
    with connect() as conn:
        if ok:
            conn.execute(
                "UPDATE companies SET last_fetch_at = ?, last_ok_at = ?, last_fetch_ok = 1, last_error = NULL,"
                " fail_streak = 0 WHERE id = ?",
                (now(), now(), company_id),
            )
        else:
            conn.execute(
                "UPDATE companies SET last_fetch_at = ?, last_fetch_ok = 0, last_error = ?, fail_streak = fail_streak + 1 WHERE id = ?",
                (now(), (error or "")[:500], company_id),
            )


# --------------------------------------------------------------------- jobs

def _hash(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()


def save_fetched_jobs(company_id: str, fetched: list[tuple[Job, str | None]]) -> tuple[int, int]:
    """Store the jobs one company currently lists.

    `fetched` is a list of (job, filtered_reason) pairs.
    Returns (number of new jobs, number of jobs that just closed).
    """
    ts = now()
    new_count = 0
    seen_keys = set()
    with connect() as conn:
        for job, filtered_reason in fetched:
            key = f"{company_id}:{job.ats_job_id}"
            seen_keys.add(key)
            existing = conn.execute(
                "SELECT description, description_hash FROM jobs WHERE key = ?", (key,)
            ).fetchone()
            description = job.description
            if not description and existing is not None and existing["description"]:
                # Some feeds (Workable) have no description in the list. We fetched
                # it separately for scoring: keep it instead of erasing it.
                description = existing["description"]
            desc_hash = _hash(description)
            values = (
                job.title, job.location, job.remote, job.department, job.employment_type,
                job.url, description, desc_hash,
                job.posted_at.isoformat() if job.posted_at else None, ts, filtered_reason,
            )
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO jobs (title, location, remote, department, employment_type, url,
                                      description, description_hash, posted_at, last_seen,
                                      filtered_reason, key, company_id, ats_job_id, first_seen)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    values + (key, company_id, job.ats_job_id, ts),
                )
                new_count += 1
            else:
                # If the description changed, clear the old AI score so it gets rescored.
                rescore = existing["description_hash"] != desc_hash
                conn.execute(
                    f"""
                    UPDATE jobs SET title = ?, location = ?, remote = ?, department = ?,
                        employment_type = ?, url = ?, description = ?, description_hash = ?,
                        posted_at = ?, last_seen = ?, filtered_reason = ?,
                        missed_runs = 0, closed = 0
                        {", fit_score = NULL, hidden_reason = NULL" if rescore else ""}
                    WHERE key = ?
                    """,
                    values + (key,),
                )

        # Jobs we know about that were not in today's feed. Jobs you added from a
        # link (id "link:...") are never in a feed: they stay open.
        closed_count = 0
        rows = conn.execute(
            "SELECT key, missed_runs FROM jobs WHERE company_id = ? AND closed = 0"
            " AND ats_job_id NOT LIKE 'link:%'", (company_id,)
        ).fetchall()
        for row in rows:
            if row["key"] in seen_keys:
                continue
            missed = row["missed_runs"] + 1
            closed = int(missed >= MISSED_RUNS_BEFORE_CLOSED)
            closed_count += closed
            conn.execute(
                "UPDATE jobs SET missed_runs = ?, closed = ? WHERE key = ?",
                (missed, closed, row["key"]),
            )
    return new_count, closed_count


def save_added_job(company_id: str, job: Job, filtered_reason: str | None) -> str:
    """Store a job you added from a link (see intake.py). Returns its key."""
    key = f"{company_id}:{job.ats_job_id}"
    ts = now()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO jobs (key, company_id, ats_job_id, title, location, remote, department,
                              employment_type, url, description, description_hash, posted_at,
                              first_seen, last_seen, filtered_reason)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (key, company_id, job.ats_job_id, job.title, job.location, job.remote, job.department,
             job.employment_type, job.url, job.description, _hash(job.description),
             job.posted_at.isoformat() if job.posted_at else None, ts, ts, filtered_reason),
        )
    return key


def job_by_link(ats_job_id: str, url: str) -> sqlite3.Row | None:
    """A job you already have with this added-link id, or with exactly this URL."""
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM jobs WHERE ats_job_id = ? OR url = ? ORDER BY closed LIMIT 1", (ats_job_id, url)
        ).fetchone()


def job_by_key(key: str) -> sqlite3.Row | None:
    with connect() as conn:
        return conn.execute("SELECT * FROM jobs WHERE key = ?", (key,)).fetchone()


def jobs_dataframe(include_closed: bool = False) -> pd.DataFrame:
    query = """
        SELECT j.*, c.name AS company, c.category, c.starred, c.domain
        FROM jobs j JOIN companies c ON c.id = j.company_id
        WHERE c.active = 1
    """
    if not include_closed:
        query += " AND j.closed = 0"
    with connect() as conn:
        return pd.read_sql_query(query, conn)


def _keys(keys: str | Iterable[str]) -> list[str]:
    """One job key, or several (every posting of a job listed in several cities)."""
    return [keys] if isinstance(keys, str) else list(keys)


def set_status(keys: str | Iterable[str], status: str, dismiss_reason: str | None = None) -> None:
    """Set the status of one job, or of every posting in a group, in one statement.
    Acting on a job put off with "Later" ends the wait."""
    keys = _keys(keys)
    marks = ", ".join("?" * len(keys))
    with connect() as conn:
        conn.execute(
            f"""
            UPDATE jobs SET status = ?, status_updated_at = ?, snoozed_until = NULL,
                dismiss_reason = COALESCE(?, dismiss_reason),
                applied_at = CASE WHEN ? = 'applied' AND applied_at IS NULL THEN ? ELSE applied_at END
            WHERE key IN ({marks})
            """,
            (status, now(), dismiss_reason, status, now()[:10], *keys),
        )


def snooze(keys: str | Iterable[str], until: str | None) -> None:
    """Keep a job (every posting in a group) out of Triage until this UTC time.
    None ends the snooze. The status stays as it is."""
    keys = _keys(keys)
    marks = ", ".join("?" * len(keys))
    with connect() as conn:
        conn.execute(f"UPDATE jobs SET snoozed_until = ? WHERE key IN ({marks})", (until, *keys))


def status_snapshot(keys: str | Iterable[str]) -> list[dict]:
    """Each job's status fields as they are now, to put back with restore_status (Undo)."""
    keys = _keys(keys)
    marks = ", ".join("?" * len(keys))
    with connect() as conn:
        rows = conn.execute(
            f"SELECT key, status, status_updated_at, dismiss_reason, snoozed_until FROM jobs WHERE key IN ({marks})",
            keys)
        return [dict(row) for row in rows]


def restore_status(snapshot: list[dict]) -> None:
    """Put back the status fields saved by status_snapshot."""
    with connect() as conn:
        conn.executemany(
            "UPDATE jobs SET status = :status, status_updated_at = :status_updated_at, "
            "dismiss_reason = :dismiss_reason, snoozed_until = :snoozed_until WHERE key = :key", snapshot)


APPLICATION_FIELDS = ("status", "applied_at", "contact", "contact_role", "contact_how", "follow_up_date",
                      "notes", "next_step", "next_step_date")


def update_application(keys: str | Iterable[str], fields: dict) -> None:
    """Save the application form, on one job or on every posting in a group."""
    keys = _keys(keys)
    fields = {k: v for k, v in fields.items() if k in APPLICATION_FIELDS}
    if not fields:
        return
    marks = ", ".join("?" * len(keys))
    with connect() as conn:
        old = conn.execute("SELECT status FROM jobs WHERE key = ?", (keys[0],)).fetchone()
        if old and fields.get("status", old["status"]) != old["status"]:
            set_status(keys, fields["status"])  # also stamps the date and applied_at
        fields.pop("status", None)
        if fields:
            assignments = ", ".join(f"{k} = ?" for k in fields)
            conn.execute(f"UPDATE jobs SET {assignments} WHERE key IN ({marks})", (*fields.values(), *keys))


def append_notes(keys: str | Iterable[str], text: str) -> None:
    """Add `text` after a blank line at the end of each posting's notes, in one
    statement: whatever the notes hold at that moment stays."""
    keys = _keys(keys)
    marks = ", ".join("?" * len(keys))
    with connect() as conn:
        conn.execute(
            f"""
            UPDATE jobs SET notes = CASE
                WHEN notes IS NULL OR trim(notes, char(32, 9, 10, 13)) = '' THEN ?
                ELSE rtrim(notes, char(32, 9, 10, 13)) || char(10) || char(10) || ? END
            WHERE key IN ({marks})
            """,
            (text, text, *keys),
        )


def job_with_company(key: str) -> dict | None:
    """One posting with its company's name and category (what the AI prompts need)."""
    with connect() as conn:
        row = conn.execute(
            """
            SELECT j.*, c.name AS company, c.category FROM jobs j JOIN companies c ON c.id = j.company_id
            WHERE j.key = ?
            """, (key,)).fetchone()
    return dict(row) if row else None


def notes_of(key: str) -> str | None:
    with connect() as conn:
        row = conn.execute("SELECT notes FROM jobs WHERE key = ?", (key,)).fetchone()
    return row["notes"] if row else None


# ------------------------------------------------------------------ scoring

def jobs_to_score() -> list[sqlite3.Row]:
    """Open jobs that passed the pre-filter and have no AI score yet."""
    with connect() as conn:
        return conn.execute(
            """
            SELECT j.key, j.ats_job_id, j.title, j.location, j.remote, j.department,
                   j.employment_type, j.description, j.posted_at, j.url,
                   c.id AS company_id, c.name AS company, c.category, c.starred, c.ats, c.ats_id
            FROM jobs j JOIN companies c ON c.id = j.company_id
            WHERE c.active = 1 AND j.closed = 0 AND j.filtered_reason IS NULL
              AND j.fit_score IS NULL AND j.status != 'dismissed'
              AND (j.page_gone IS NULL OR j.page_gone != j.url)
            """
        ).fetchall()


def job_to_score(key: str) -> sqlite3.Row | None:
    """One job, in the shape scoring needs (see jobs_to_score)."""
    with connect() as conn:
        return conn.execute(
            """
            SELECT j.key, j.ats_job_id, j.title, j.location, j.remote, j.department,
                   j.employment_type, j.description, j.posted_at, j.url,
                   c.id AS company_id, c.name AS company, c.category, c.starred, c.ats, c.ats_id
            FROM jobs j JOIN companies c ON c.id = j.company_id
            WHERE j.key = ?
            """,
            (key,),
        ).fetchone()


def jobs_to_rescore() -> list[sqlite3.Row]:
    """Jobs you can currently see (scored, not hidden, not dismissed), to score
    again in place after the scoring changes. Their old score stays until the new one."""
    with connect() as conn:
        return conn.execute(
            """
            SELECT j.key, j.ats_job_id, j.title, j.location, j.remote, j.department,
                   j.employment_type, j.description, j.posted_at, j.url,
                   c.id AS company_id, c.name AS company, c.category, c.starred, c.ats, c.ats_id
            FROM jobs j JOIN companies c ON c.id = j.company_id
            WHERE c.active = 1 AND j.closed = 0 AND j.filtered_reason IS NULL
              AND j.fit_score IS NOT NULL AND j.hidden_reason IS NULL AND j.status != 'dismissed'
            """
        ).fetchall()


def count_scoring_progress() -> dict:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT SUM(fit_score IS NOT NULL) AS scored,
                   SUM(fit_score IS NULL AND status != 'dismissed') AS pending,
                   SUM(hidden_reason IS NOT NULL) AS hidden
            FROM jobs j JOIN companies c ON c.id = j.company_id
            WHERE c.active = 1 AND j.closed = 0 AND j.filtered_reason IS NULL
            """
        ).fetchone()
        return {k: row[k] or 0 for k in ("scored", "pending", "hidden")}


def save_description(key: str, description: str) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE jobs SET description = ?, description_hash = ? WHERE key = ?",
            (description, _hash(description), key),
        )


def mark_page_gone(key: str, url: str) -> None:
    """The job's page answered 404: the posting is gone. Close it, and never try to
    score it again while the feed gives the same address."""
    with connect() as conn:
        conn.execute("UPDATE jobs SET page_gone = ?, closed = 1 WHERE key = ?", (url, key))


def save_score(key: str, score: dict, hidden_reason: str | None, model: str,
               profile_hash: str | None = None) -> None:
    with connect() as conn:
        conn.execute(
            """
            UPDATE jobs SET fit_score = ?, fit_reason = ?, role_family = ?, contract_type = ?,
                years_required = ?, start_date_hint = ?, language = ?, hidden_reason = ?,
                scored_at = ?, score_model = ?, score_parts = ?, matches = ?, concerns = ?,
                start_month = ?, apply_by = ?, profile_hash = ?
            WHERE key = ?
            """,
            (score["fit_score"], score["reason"], score["role_family"], score["contract_type"],
             score["years_required"], score["start_date_hint"], score["language"],
             hidden_reason, now(), model,
             json.dumps({k: score.get(k) for k in ("role_match", "level_match", "profile_match")}),
             json.dumps(score.get("matches") or []), json.dumps(score.get("concerns") or []),
             score.get("start_month"), score.get("apply_by"), profile_hash, key),
        )


def clear_scores() -> None:
    """Forget every AI score so all open jobs are scored again (e.g. after editing your brief)."""
    with connect() as conn:
        conn.execute("UPDATE jobs SET fit_score = NULL, hidden_reason = NULL WHERE closed = 0")


def recent_dismissals(limit: int = 20) -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            """
            SELECT j.title, c.name AS company, j.dismiss_reason
            FROM jobs j JOIN companies c ON c.id = j.company_id
            WHERE j.status = 'dismissed' AND j.dismiss_reason IS NOT NULL
              AND j.dismiss_reason NOT IN ('Too late to apply')  -- says nothing about your taste
            ORDER BY j.status_updated_at DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()


# A job you kept: saved, applied or further along (not rejected by the company).
KEPT_STATUSES = ("saved", "applied", "interview", "offer")


def recent_saves(limit: int = 5) -> list[sqlite3.Row]:
    """The jobs you kept most recently, newest first (ties broken by key, so the order is stable)."""
    marks = ", ".join("?" * len(KEPT_STATUSES))
    with connect() as conn:
        return conn.execute(
            f"""
            SELECT j.title, c.name AS company, j.fit_reason, j.matches
            FROM jobs j JOIN companies c ON c.id = j.company_id
            WHERE j.status IN ({marks})
            ORDER BY j.status_updated_at DESC, j.key LIMIT ?
            """,
            (*KEPT_STATUSES, limit),
        ).fetchall()


def decisions() -> list[sqlite3.Row]:
    """Every job you kept or dismissed, with its score and dismiss reason."""
    marks = ", ".join("?" * len(KEPT_STATUSES))
    with connect() as conn:
        return conn.execute(
            f"""
            SELECT CASE WHEN status = 'dismissed' THEN 'dismissed' ELSE 'kept' END AS decision,
                   fit_score, dismiss_reason
            FROM jobs WHERE status = 'dismissed' OR status IN ({marks})
            """,
            KEPT_STATUSES,
        ).fetchall()


def rescore_profile_hashes() -> list[str | None]:
    """The profile hash of each job a rescore would score again (None = scored before hashes)."""
    with connect() as conn:
        return [row[0] for row in conn.execute(
            """
            SELECT j.profile_hash FROM jobs j JOIN companies c ON c.id = j.company_id
            WHERE c.active = 1 AND j.closed = 0 AND j.filtered_reason IS NULL
              AND j.fit_score IS NOT NULL AND j.hidden_reason IS NULL AND j.status != 'dismissed'
            """
        )]


def recent_score_times(limit: int = 200) -> list[str]:
    """When the last `limit` scores were saved (UTC, ISO), newest first."""
    with connect() as conn:
        return [row[0] for row in conn.execute(
            "SELECT scored_at FROM jobs WHERE scored_at IS NOT NULL ORDER BY scored_at DESC LIMIT ?", (limit,)
        )]


def count_scored_since(iso_time: str) -> int:
    with connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM jobs WHERE scored_at >= ?", (iso_time,)).fetchone()[0]


# ----------------------------------------------------------------- settings

def get_setting(name: str, default=None):
    with connect() as conn:
        row = conn.execute("SELECT value FROM settings WHERE name = ?", (name,)).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row["value"])
    except ValueError:
        return default


def set_setting(name: str, value) -> None:
    with connect() as conn:
        conn.execute("INSERT OR REPLACE INTO settings (name, value) VALUES (?, ?)", (name, json.dumps(value)))


# ------------------------------------------------------- background tasks

def get_task(name: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE name = ?", (name,)).fetchone()
    return dict(row) if row else None


def start_task(name: str, total: int) -> str:
    """Record that a task starts now (replacing the last one of that kind). Returns the start time."""
    started = now()
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO tasks (name, started_at, finished_at, pid, total) VALUES (?, ?, NULL, NULL, ?)",
            (name, started, total),
        )
    return started


def set_task_pid(name: str, pid: int) -> None:
    with connect() as conn:
        conn.execute("UPDATE tasks SET pid = ? WHERE name = ?", (pid, name))


def finish_task(name: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE tasks SET finished_at = ? WHERE name = ? AND finished_at IS NULL", (now(), name))


# Application kits drafted in the background (application_kit.py): one tasks row per
# job, named "kit:<key of its first posting>". started_at = when it was queued, pid =
# the worker drafting it (NULL while it waits), finished_at = when it was done or failed.
KIT_PREFIX = "kit:"


def queue_kit(keys: str | Iterable[str]) -> bool:
    """Queue an application kit for a job (every posting in `keys`). Returns False, and
    queues nothing, if one of these postings already had a kit queued, drafted or tried."""
    keys = _keys(keys)
    names = [KIT_PREFIX + k for k in keys]
    marks = ", ".join("?" * len(names))
    with connect() as conn:
        if conn.execute(f"SELECT 1 FROM tasks WHERE name IN ({marks})", names).fetchone():
            return False
        added = conn.execute("INSERT OR IGNORE INTO tasks (name, started_at, job_keys) VALUES (?, ?, ?)",
                             (names[0], now(), json.dumps(keys)))
    return added.rowcount == 1


def claim_next_kit(pid: int) -> dict | None:
    """Give the oldest waiting kit to worker `pid`: {"name", "job_keys"}. None when none waits."""
    with connect() as conn:
        while True:
            row = conn.execute(
                f"SELECT name, job_keys FROM tasks WHERE name LIKE '{KIT_PREFIX}%' AND finished_at IS NULL "
                "AND pid IS NULL ORDER BY started_at, rowid LIMIT 1").fetchone()
            if row is None:
                return None
            taken = conn.execute("UPDATE tasks SET pid = ? WHERE name = ? AND pid IS NULL", (pid, row["name"]))
            conn.commit()
            if taken.rowcount == 1:
                return {"name": row["name"], "job_keys": json.loads(row["job_keys"])}


def kit_of(keys: str | Iterable[str]) -> dict | None:
    """The kit task of a job (any of its postings), or None if it never had one."""
    names = [KIT_PREFIX + k for k in _keys(keys)]
    marks = ", ".join("?" * len(names))
    with connect() as conn:
        row = conn.execute(f"SELECT * FROM tasks WHERE name IN ({marks}) ORDER BY started_at LIMIT 1",
                           names).fetchone()
    return dict(row) if row else None


def kits_waiting() -> bool:
    """Kits queued or being drafted."""
    with connect() as conn:
        return conn.execute(f"SELECT 1 FROM tasks WHERE name LIKE '{KIT_PREFIX}%' "
                            "AND finished_at IS NULL LIMIT 1").fetchone() is not None


def requeue_unfinished_kits() -> None:
    """Kits a stopped worker left half-drafted wait in the queue again."""
    with connect() as conn:
        conn.execute(f"UPDATE tasks SET pid = NULL WHERE name LIKE '{KIT_PREFIX}%' AND finished_at IS NULL")


def drop_kit(name: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM tasks WHERE name = ?", (name,))


def finish_kit(name: str, error: str | None = None) -> None:
    with connect() as conn:
        conn.execute("UPDATE tasks SET finished_at = ?, error = ? WHERE name = ?", (now(), error, name))


def add_scoring_stats(run_id: int, jobs_scored: int, tokens_used: int) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE runs SET jobs_scored = ?, tokens_used = ? WHERE id = ?",
            (jobs_scored, tokens_used, run_id),
        )


# --------------------------------------------------------------------- runs

def start_run() -> int:
    with connect() as conn:
        return conn.execute("INSERT INTO runs (started_at) VALUES (?)", (now(),)).lastrowid


def finish_run(run_id: int, stats: dict, log_lines: list[str], failed_companies: list[str] | None = None) -> None:
    with connect() as conn:
        conn.execute(
            """
            UPDATE runs SET finished_at = ?, companies_ok = ?, companies_failed = ?,
                jobs_seen = ?, jobs_new = ?, jobs_closed = ?, log = ?, failed_companies = ?
            WHERE id = ?
            """,
            (now(), stats["companies_ok"], stats["companies_failed"], stats["jobs_seen"],
             stats["jobs_new"], stats["jobs_closed"], "\n".join(log_lines),
             json.dumps(sorted(failed_companies or [])), run_id),
        )


def last_finished_run() -> dict | None:
    """The newest run that got to the end, with `failed_companies` as a list of names."""
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if row is None:
        return None
    run = dict(row)
    if run.get("failed_companies") is not None:
        run["failed_companies"] = json.loads(run["failed_companies"])
    else:  # runs saved before the names had their own column: read them from the log
        run["failed_companies"] = sorted(
            line[len("FAILED  "):].split(": ", 1)[0]
            for line in (run["log"] or "").splitlines()
            if line.startswith("FAILED  ") and not line.endswith("(will retry)")
        )
    return run


def last_successful_run_at() -> str | None:
    """When the newest run that loaded at least one company finished (UTC, ISO)."""
    with connect() as conn:
        return conn.execute(
            "SELECT MAX(finished_at) FROM runs WHERE finished_at IS NOT NULL AND companies_ok > 0"
        ).fetchone()[0]


def run_started_since(iso_time: str) -> bool:
    """Is a run that started after `iso_time` still going? (Crashed runs never finish,
    so callers pass a recent time.)"""
    with connect() as conn:
        return conn.execute(
            "SELECT 1 FROM runs WHERE finished_at IS NULL AND started_at >= ? LIMIT 1", (iso_time,)
        ).fetchone() is not None


def strong_new_jobs(scored_since: str, first_seen_since: str, min_score: int) -> list[sqlite3.Row]:
    """Jobs scored since `scored_since` that are new (first seen since `first_seen_since`,
    still untouched in Triage), open, passed every rule, and scored `min_score` or more.
    Best score first."""
    with connect() as conn:
        return conn.execute(
            """
            SELECT j.key, j.title, j.fit_score, c.name AS company
            FROM jobs j JOIN companies c ON c.id = j.company_id
            WHERE j.scored_at >= ? AND j.first_seen >= ? AND j.fit_score >= ?
              AND j.closed = 0 AND j.filtered_reason IS NULL AND j.hidden_reason IS NULL
              AND j.status = 'new'
            ORDER BY j.fit_score DESC, j.first_seen DESC
            """,
            (scored_since, first_seen_since, min_score),
        ).fetchall()


def runs_dataframe(limit: int = 20) -> pd.DataFrame:
    with connect() as conn:
        return pd.read_sql_query(
            "SELECT * FROM runs ORDER BY id DESC LIMIT ?", conn, params=(limit,)
        )


# ------------------------------------------------------------ weekly review

def last_sunday(day: date) -> date:
    """`day` itself if it is a Sunday, else the Sunday before it."""
    return day - timedelta(days=(day.weekday() + 1) % 7)


def weekly_review_sent(sunday: date) -> bool:
    with connect() as conn:
        return conn.execute("SELECT 1 FROM weekly_reviews WHERE sunday = ?", (sunday.isoformat(),)).fetchone() is not None


def record_weekly_review(sunday: date) -> None:
    with connect() as conn:
        conn.execute("INSERT OR IGNORE INTO weekly_reviews (sunday, sent_at) VALUES (?, ?)", (sunday.isoformat(), now()))


def _local_midnight_utc(day: date) -> str:
    """The start of `day` in your Mac's time zone, as a UTC time like the runs table stores."""
    start = datetime.combine(day, datetime.min.time()).astimezone()
    return start.astimezone(timezone.utc).isoformat(timespec="seconds")


def ran_between(first_day: date, last_day: date) -> bool:
    """Did a run start between the start of `first_day` and the end of `last_day` (your Mac's dates)?"""
    with connect() as conn:
        return conn.execute(
            "SELECT 1 FROM runs WHERE started_at >= ? AND started_at < ? LIMIT 1",
            (_local_midnight_utc(first_day), _local_midnight_utc(last_day + timedelta(days=1))),
        ).fetchone() is not None


def ran_before(day: date) -> bool:
    """Did any run start before `day` (your Mac's date)?"""
    with connect() as conn:
        return conn.execute("SELECT 1 FROM runs WHERE started_at < ? LIMIT 1",
                            (_local_midnight_utc(day),)).fetchone() is not None


def set_filtered_reason(key: str, reason: str | None) -> None:
    """Mark a job as removed by a rule (or put it back with None)."""
    with connect() as conn:
        conn.execute("UPDATE jobs SET filtered_reason = ? WHERE key = ?", (reason, key))


# -------------------------------------------------------- deadline reminders

def deadlines_to_remind(today: date, days: int) -> list[sqlite3.Row]:
    """Jobs you saved (not applied to yet), still open, whose application deadline
    (apply_by) is between `today` and `days` days later, and not reminded yet.
    Soonest deadline first."""
    with connect() as conn:
        return conn.execute(
            """
            SELECT j.key, j.title, j.apply_by, c.name AS company
            FROM jobs j JOIN companies c ON c.id = j.company_id
            WHERE j.status = 'saved' AND j.closed = 0 AND j.apply_by BETWEEN ? AND ?
              AND NOT EXISTS (SELECT 1 FROM reminders_sent r WHERE r.job_key = j.key AND r.kind = 'deadline')
            ORDER BY j.apply_by, j.title
            """,
            (today.isoformat(), (today + timedelta(days=days)).isoformat()),
        ).fetchall()


def record_reminders(keys: Iterable[str], kind: str) -> None:
    with connect() as conn:
        conn.executemany("INSERT OR IGNORE INTO reminders_sent (job_key, kind, sent_at) VALUES (?, ?, ?)",
                         [(key, kind, now()) for key in keys])
