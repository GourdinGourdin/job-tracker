"""AI fit scoring: an LLM reads each job and rates how well it fits you.

How it works, for each job that has no score yet:
  1. build a prompt: your profile (CV + brief + recent dismissals and saves) + the job
  2. ask the model for a JSON answer with a fixed shape (JobScore below)
  3. apply the hide rules (3+ years, wrong contract, not a tech role...)
  4. save the score in the database

Test it by hand on a few jobs:   uv run python scoring.py --limit 20

Where the model runs (set in .env, optional):
  SCORING_PROVIDER=ollama   (default) a free open-weight model on this Mac, via the Ollama app
  SCORING_PROVIDER=mistral  Mistral's paid API (needs MISTRAL_API_KEY and a Mistral plan)
  SCORING_MODEL=...         to use another model than the default for that provider
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import statistics
import subprocess
import sys
import threading
import time
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import Literal

import httpx

import prefilter
from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator
from pypdf import PdfReader

import db
from fetchers import DESCRIPTIONS

ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")

DEFAULT_MODELS = {"ollama": "ministral-3:8b", "mistral": "mistral-small-latest"}
PROVIDER = os.environ.get("SCORING_PROVIDER", "ollama")
MODEL = os.environ.get("SCORING_MODEL", DEFAULT_MODELS[PROVIDER])

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
MISTRAL_URL = "https://api.mistral.ai/v1/chat/completions"
# Hosted APIs limit how fast you can call them. Wait at least this many
# seconds between two calls (not needed for a local model).
MIN_SECONDS_BETWEEN_CALLS = float(os.environ.get("SCORING_MIN_INTERVAL", "1.1" if PROVIDER == "mistral" else "0"))
# Longer descriptions are cut. Shorter = faster on a local model.
# 6,000 characters is about 1,500 tokens and covers most of a typical posting.
MAX_DESCRIPTION_CHARS = int(os.environ.get("SCORING_MAX_DESCRIPTION_CHARS", "6000"))

PROFILE_DIR = ROOT / "data" / "profile"

ROLE_FAMILIES = {
    "customer_facing_tech": "Customer-facing tech",
    "strategy_ops": "Strategy & ops",
    "finance_investing": "Finance & investing",
    "product_ai_build": "Product & AI build",
    "other": "Other",
}
CONTRACT_TYPES = {
    "internship": "Internship (6 months)",
    "cdi": "Full-time / CDI",
    "vie": "VIE",
    "grad_program": "Graduate programme",
    "other": "Other",
    "unknown": "Unknown",
}


class JobScore(BaseModel):
    """The exact JSON shape the model must answer with.

    The model rates three parts of the fit from 0 to 10; Python turns them into
    the 0-100 score (fit_score below). Small local models asked for one number
    out of 100 reuse a few favourites (88, 75, 35...), so many jobs tie."""

    role_match: int = Field(ge=0, le=10, description="How close the role is to the candidate's target roles, 0-10")
    level_match: int = Field(ge=0, le=10, description="How well the seniority suits a new graduate, 0-10")
    profile_match: int = Field(ge=0, le=10, description="How well the candidate's CV matches the requirements, 0-10")
    matches: list[str] = Field(max_length=3, description="2-3 short reasons it fits, 1-4 words each")
    concerns: list[str] = Field(max_length=2, description="0-2 short concerns, 1-4 words each")
    reason: str = Field(description="One sentence explaining the fit")
    role_family: Literal["customer_facing_tech", "strategy_ops", "finance_investing", "product_ai_build", "other"]
    contract_type: Literal["internship", "cdi", "vie", "grad_program", "other", "unknown"]
    years_required: int | None = Field(description="Minimum years of experience required, or null if not stated")
    start_date_hint: str | None = Field(description="Start date if the posting gives one, else null")
    start_month: str = Field(description='Start month from the posting: "YYYY-MM", "asap" or "unknown"')
    apply_by: str | None = Field(description="Last day to apply (YYYY-MM-DD) if the posting states one, else null")
    language: Literal["fr", "en", "other"] = Field(description="Language the posting is written in")
    is_tech_ai_data_role: bool

    @field_validator("start_month", mode="before")
    @classmethod
    def _normalise_start(cls, value) -> str:
        """Small models sometimes write "2027-07-01", "ASAP" or "". Keep only
        "YYYY-MM", "asap" or "unknown"."""
        text = str(value or "").strip().lower()
        if text in ("asap", "immediately", "immediate"):
            return "asap"
        match = re.fullmatch(r"(\d{4})-(\d{2})(-\d{2})?", text)
        if match and 1 <= int(match.group(2)) <= 12:
            return f"{match.group(1)}-{match.group(2)}"
        return "unknown"

    @field_validator("apply_by", mode="before")
    @classmethod
    def _normalise_deadline(cls, value) -> str | None:
        try:
            return date.fromisoformat(str(value).strip()[:10]).isoformat() if value else None
        except ValueError:
            return None


# How much each part counts in the 0-100 score.
WEIGHTS = {"role_match": 0.45, "level_match": 0.30, "profile_match": 0.25}
# The months the candidate can start in (first and last, inclusive), and the
# points a job loses when it starts before that. Such jobs are never hidden.
START_WINDOW = ("2027-06", "2027-09")
TOO_EARLY_PENALTY = 10


def start_timing(start_month) -> str:
    """"good" (inside START_WINDOW), "too_early" (before it, or "asap"),
    "late" (after it) or "unknown" (not stated). Decided here, not by the model."""
    if start_month == "asap":
        return "too_early"
    if not isinstance(start_month, str) or not re.fullmatch(r"\d{4}-\d{2}", start_month):
        return "unknown"
    first, last = START_WINDOW
    if start_month < first:
        return "too_early"
    return "good" if start_month <= last else "late"


def fit_score(score: JobScore) -> int:
    """The 0-100 score: the three parts weighted, then the hard caps
    (experience asked, unwanted contract), which a strong match never lifts,
    then the penalty for a job that starts too early."""
    total = round(10 * sum(getattr(score, part) * weight for part, weight in WEIGHTS.items()))
    if score.years_required is not None and score.years_required >= 3:
        total = min(total, 40)
    elif score.years_required == 2:
        total = min(total, 65)
    if score.contract_type == "other":
        total = min(total, 40)
    if start_timing(score.start_month) == "too_early":
        total = max(total - TOO_EARLY_PENALTY, 0)
    return total


INSTRUCTIONS = """You screen job postings for one candidate. Today is {today}.

## The candidate
{profile}

## Recently rejected by the candidate (learn from these reasons)
{dismissals}

## Recently saved by the candidate (jobs like these fit well)
{saves}

## How to answer
Return JSON only, with these fields:
Rate three parts of the fit, each from 0 to 10. Use the whole scale, including 1, 4, 6 and 9: precise ratings let the candidate rank jobs.
- role_match: how close the role is to the candidate's target role families and to hybrid tech + business work.
  10 = exactly a target role (e.g. AI deployment strategist, solutions engineer, strategy & ops at an AI company). 7 = close, adjacent role. 4 = loosely related. 0 = unrelated (pure sales quota, deep software engineering, research, HR...).
- level_match: how well the seniority suits someone finishing a master's in 2027.
  10 = internship, graduate programme, VIE or "new grad / 0-1 year". 7 = junior, no experience stated. 4 = asks about 2 years. 1 = 3+ years or clearly senior/lead/manager of people.
- profile_match: how well the candidate's CV (studies, past internships, skills, languages) matches what the posting asks.
  10 = the CV ticks nearly every requirement. 5 = half. 0 = needs skills the candidate clearly lacks (e.g. a PhD, years of production coding).
- matches: 2 or 3 short reasons it fits, 1 to 4 words each (e.g. "AI deployment", "Client-facing", "Strategy work").
- concerns: 0 to 2 short concerns, 1 to 4 words each (e.g. "2 yrs asked", "Heavy coding", "German needed"). Empty list if none Only list what the candidate lacks: never a requirement they already meet (e.g. a language they speak).
  Only state facts found in the posting: never call a job an internship, graduate programme or VIE unless the posting says so.
- reason: one short sentence, in English, starting with the main reason.
- role_family: customer_facing_tech (solutions, deployment, pre-sales, technical account management), strategy_ops (BizOps, chief of staff, founder's associate, GTM/revenue ops, programs), finance_investing (corp dev, FP&A, VC/PE), product_ai_build (product manager, AI/data engineer, data analyst, AI consultant), or other.
- contract_type: internship (about 6 months, which fits an end-of-studies internship), cdi (any permanent full-time role, in any country), vie, grad_program (structured graduate or new-grad programme), other (work-study/alternance, internships of 4 months or less such as summer or winter internships, part-time, freelance, fixed-term contracts), or unknown.
- years_required: the minimum years of experience the posting asks for, as a number. null if it does not say.
- start_date_hint: the start date as the posting words it (e.g. "July 2027", "ASAP", "September"), else null.
- start_month: when the job starts, as "YYYY-MM", "asap" or "unknown". Use ONLY the posting text, never the candidate's profile or wishes.
  Examples: "start in July 2027" -> "2027-07". "janvier 2027" -> "2027-01". "6-month internship from February" -> the next February after today, e.g. "2027-02".
  "Q1 2027" or "early 2027" -> "2027-01". "summer 2027" -> "2027-06". "September intake" -> the next September after today.
  "ASAP", "immediately", "dès que possible" -> "asap". No start date in the posting -> "unknown" (this is the most common answer).
- apply_by: the last day to apply, as "YYYY-MM-DD", ONLY if the posting states a closing date or application deadline
  (e.g. "applications close 15 January 2027" -> "2027-01-15"). Never use the posting date or the start date. null if none is stated (most postings).
- language: language the posting is written in: fr, en or other.
- is_tech_ai_data_role: false only for roles clearly outside technology, AI and data that are also outside the candidate's target families (for example HR, legal, recruiting, facilities, office management). Otherwise true.
"""


# ------------------------------------------------------------------ profile

def load_profile() -> str:
    """Your CV text + your brief, as one block of text for the prompt."""
    parts = []
    brief = PROFILE_DIR / "brief.md"
    if brief.exists() and brief.read_text().strip():
        parts.append("What the candidate wants (their own words):\n" + brief.read_text().strip())
    cv = PROFILE_DIR / "cv.pdf"
    if cv.exists():
        text = "\n".join(page.extract_text() or "" for page in PdfReader(cv).pages)
        parts.append("CV:\n" + text.strip()[:8000])
    if not parts:
        raise RuntimeError("No profile yet: upload your CV or write your brief in Settings.")
    return "\n\n".join(parts)


def format_dismissals() -> str:
    rows = db.recent_dismissals(20)
    if not rows:
        return "None yet."
    return "\n".join(f"- {r['title']} at {r['company']}: {r['dismiss_reason']}" for r in rows)


def format_saves() -> str:
    """Up to 5 jobs you kept, newest first, as positive examples. Kept short for a small model."""
    rows = db.recent_saves(5)
    if not rows:
        return "None yet."
    lines = []
    for r in rows:
        matches = json.loads(r["matches"]) if r["matches"] else []
        why = ", ".join(matches) if matches else (r["fit_reason"] or "")[:80]
        lines.append(f"- {r['title']} at {r['company']}" + (f": {why}" if why else ""))
    return "\n".join(lines)


def profile_hash() -> str | None:
    """A short fingerprint of your profile (brief + CV text), stored with each score
    so the dashboard can tell when scores were made with an older profile.
    None when there is no profile yet."""
    try:
        text = load_profile()
    except RuntimeError:
        return None
    return hashlib.sha1(text.encode()).hexdigest()[:16]


def hide_reason(score: JobScore) -> str | None:
    """Rules that hide a job whatever its score (from the interview decisions)."""
    if score.years_required is not None and score.years_required >= 3:
        return f"asks for {score.years_required}+ years of experience"
    if score.contract_type == "other":
        return "contract type not wanted"
    if not score.is_tech_ai_data_role:
        return "not a tech, AI or data role"
    if score.language == "other":
        return "posting not in French or English"
    return None


# ---------------------------------------------------------------- model call

class RateLimited(Exception):
    pass


class SetupError(Exception):
    """Something only you can fix (app not running, model not downloaded, no plan...).
    Scoring stops at once instead of failing on every job."""


class OllamaDown(SetupError):
    """Ollama isn't answering (not started, quit, or restarting for an update)."""


OLLAMA_RESTARTS_PER_RUN = 3


def ensure_ollama_running(wait_seconds: int = 90) -> bool:
    """Start Ollama's background server if it isn't answering, and wait until it does.
    Returns True when Ollama answers."""
    def answers() -> bool:
        try:
            return httpx.get(f"{OLLAMA_URL}/api/version", timeout=3).status_code == 200
        except httpx.HTTPError:
            return False

    if answers():
        return True
    # Start Ollama's background server, not the Ollama app: the app opens a welcome
    # window asking you to type commands in a terminal. Its output goes to logs/ollama.log.
    binary = next((p for p in (shutil.which("ollama"), "/usr/local/bin/ollama", "/opt/homebrew/bin/ollama",
                                "/Applications/Ollama.app/Contents/Resources/ollama") if p and Path(p).exists()), None)
    if binary is None:
        return False
    log_dir = Path(__file__).parent / "logs"
    log_dir.mkdir(exist_ok=True)
    with open(log_dir / "ollama.log", "a") as out:
        subprocess.Popen([binary, "serve"], stdout=out, stderr=out, stdin=subprocess.DEVNULL,
                         start_new_session=True)  # keeps running after the update ends
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        time.sleep(3)
        if answers():
            return True
    return False


_client = httpx.Client(timeout=300)  # a local model can take a while on long postings
_last_call = 0.0


def call_model(system: str, user: str, model: str = MODEL) -> tuple[JobScore, int]:
    """Ask the model for a score. Returns (score, tokens used)."""
    if PROVIDER == "ollama":
        return _call_ollama(system, user, model)
    if PROVIDER == "mistral":
        return _call_mistral(system, user)
    raise SetupError(f"Unknown SCORING_PROVIDER '{PROVIDER}' in .env (use ollama or mistral)")


_thinking_models: dict[str, bool] = {}


def _can_think(model: str) -> bool:
    """Ask Ollama once whether this model has a 'thinking' mode (e.g. Qwen 3.5)."""
    if model not in _thinking_models:
        try:
            info = _client.post(f"{OLLAMA_URL}/api/show", json={"model": model}).json()
            _thinking_models[model] = "thinking" in info.get("capabilities", [])
        except Exception:
            _thinking_models[model] = False
    return _thinking_models[model]


def _call_ollama(system: str, user: str, model: str = MODEL) -> tuple[JobScore, int]:
    """Local model through the Ollama app (http://localhost:11434)."""
    body = {
        "model": model,
        "stream": False,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "format": JobScore.model_json_schema(),  # forces an answer in our JSON shape
        "options": {"temperature": 0, "num_ctx": 8192},  # room for profile + job
        "keep_alive": "5m",  # keep the model loaded between jobs, free the RAM 5 min after the last one
    }
    if _can_think(model):
        # Thinking models write out their reasoning first: much slower, and
        # not needed for a short rating task. Turn it off.
        body["think"] = False
    try:
        response = _client.post(f"{OLLAMA_URL}/api/chat", json=body)
    except (httpx.ConnectError, httpx.RemoteProtocolError):
        raise OllamaDown("Ollama is not running and couldn't be started.")
    if response.status_code == 404:
        raise SetupError(f"The model {model} is not downloaded. In a terminal, run:  ollama pull {model}")
    response.raise_for_status()
    data = response.json()
    tokens = data.get("prompt_eval_count", 0) + data.get("eval_count", 0)
    return JobScore.model_validate_json(data["message"]["content"]), tokens


def _call_mistral(system: str, user: str) -> tuple[JobScore, int]:
    """Mistral's hosted API. Retries when rate-limited."""
    global _last_call
    api_key = os.environ.get("MISTRAL_API_KEY")
    if not api_key:
        raise SetupError("MISTRAL_API_KEY is missing from job-tracker/.env")

    body = {
        "model": MODEL,
        "temperature": 0,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "job_score", "schema": JobScore.model_json_schema(), "strict": True},
        },
    }
    for attempt in range(6):
        wait = MIN_SECONDS_BETWEEN_CALLS - (time.monotonic() - _last_call)
        if wait > 0:
            time.sleep(wait)
        _last_call = time.monotonic()
        response = _client.post(MISTRAL_URL, json=body, headers={"Authorization": f"Bearer {api_key}"})

        if response.status_code in (401, 402):
            raise SetupError(f"Mistral refused the request: {response.json().get('message', response.text)}")
        if response.status_code == 429 or response.status_code >= 500:
            # Too many requests, or a temporary server problem: wait longer each time.
            delay = float(response.headers.get("retry-after") or 2 ** (attempt + 1))
            time.sleep(min(delay, 60))
            continue
        response.raise_for_status()
        data = response.json()
        content = data["choices"][0]["message"]["content"]
        return JobScore.model_validate_json(content), data.get("usage", {}).get("total_tokens", 0)
    raise RateLimited("Mistral kept refusing requests (rate limit). Try again later.")


def job_prompt(job) -> str:
    return "\n".join([
        f"Company: {job['company']} ({job['category']})",
        f"Title: {job['title']}",
        f"Location: {job['location'] or 'not given'}" + (f" ({job['remote']})" if job["remote"] else ""),
        f"Employment type: {job['employment_type'] or 'not given'}",
        f"Department: {job['department'] or 'not given'}",
        "",
        "Description:",
        (job["description"] or "No description available; judge from the title.")[:MAX_DESCRIPTION_CHARS],
    ])


# ----------------------------------------------------------------- main loop



def system_prompt() -> str:
    return INSTRUCTIONS.format(today=date.today().isoformat(), profile=load_profile(),
                               dismissals=format_dismissals(), saves=format_saves())


def jobs_in_priority_order(rescore: bool = False) -> list[dict]:
    """Jobs waiting for a score, newest posting first. If scoring stops (or
    old postings get cut meanwhile), the fresh jobs are already scored.
    With `rescore`, the visible jobs that already have a score instead."""
    rows = db.jobs_to_rescore() if rescore else db.jobs_to_score()
    jobs = sorted(rows, key=lambda j: j["posted_at"] or "", reverse=True)
    return [dict(j) for j in jobs]


NETWORK_WAIT_SECONDS = 600   # a network blip: wait up to 10 minutes for it to come back
NETWORK_POLL_SECONDS = 15
NETWORK_WAITS_PER_RUN = 3     # then stop: the rest is scored next run


def network_up(url: str) -> bool:
    """Can the Mac reach this job's site? Tests replace this."""
    host = httpx.URL(url).host or "www.google.com"
    try:
        socket.create_connection((host, 443), timeout=5).close()
        return True
    except OSError:
        return False


def wait_for_network(url: str, log=print) -> bool:
    """Wait until the job's site answers again. True if it did within NETWORK_WAIT_SECONDS."""
    log(f"Network problem: waiting for it to come back (up to {NETWORK_WAIT_SECONDS // 60} minutes)...")
    deadline = time.monotonic() + NETWORK_WAIT_SECONDS
    while time.monotonic() < deadline:
        if network_up(url):
            log("Network back.")
            return True
        time.sleep(NETWORK_POLL_SECONDS)
    return network_up(url)


class PageGone(Exception):
    """The job's page answered "404 Not Found" or "410 Gone": the posting was taken down."""


def ensure_description(job: dict) -> None:
    """Some lists (Workable, Workday, Microsoft) have no description: download it once and keep it."""
    if not job["description"] and job["ats"] in DESCRIPTIONS:
        try:
            job["description"] = DESCRIPTIONS[job["ats"]](job)
        except httpx.HTTPStatusError as error:
            if error.response.status_code in (404, 410):
                raise PageGone(f"the job page no longer exists ({error.response.status_code})") from error
            raise
        db.save_description(job["key"], job["description"])


def score_pending(max_jobs: int | None = None, max_minutes: float | None = None, log=print,
                  rescore: bool = False) -> dict:
    """Score jobs that have no score yet, most promising first. Returns stats.
    With `rescore`, score the visible jobs again instead (safe to stop midway)."""
    stats = {"scored": 0, "hidden": 0, "errors": 0, "gone": 0, "tokens": 0, "stopped_early": False}
    system = system_prompt()
    profile = profile_hash()
    jobs = jobs_in_priority_order(rescore)
    if max_jobs is not None:
        jobs = jobs[:max_jobs]
    log(f"Scoring {len(jobs)} jobs with {MODEL} ({PROVIDER})...")
    if PROVIDER == "ollama" and jobs and not ensure_ollama_running():
        log("Stopped: Ollama didn't start. The jobs will be scored next run.")
        stats["stopped_early"] = True
        return stats

    started = time.monotonic()
    errors_in_a_row = 0
    restarts = 0
    network_waits = 0
    for job in jobs:
        if max_minutes is not None and time.monotonic() - started > max_minutes * 60:
            stats["stopped_early"] = True
            log(f"Time limit reached; the remaining jobs will be scored next run.")
            break
        try:
            try:
                ensure_description(job)
            except httpx.TransportError as error:
                # No internet or DNS for a moment: not this job's fault. Wait, then retry it once.
                network_waits += 1
                if network_waits > NETWORK_WAITS_PER_RUN or not wait_for_network(job["url"], log):
                    log(f"Stopped: no internet ({error}). The remaining jobs will be scored next run.")
                    stats["stopped_early"] = True
                    break
                ensure_description(job)
            years = prefilter.years_asked(job["description"])
            if (not rescore and years is not None and years >= prefilter.MIN_YEARS_ASKED
                    and not prefilter.ENTRY.search(job["title"])):
                db.set_filtered_reason(job["key"], f"asks for {years}+ years of experience")
                log(f"  -  asks for {years}+ years: {job['company']} · {job['title']}")
                continue
            try:
                score, tokens = call_model(system, job_prompt(job))
            except OllamaDown:
                # The app quit or restarted mid-run: open it again and retry this job.
                restarts += 1
                if restarts > OLLAMA_RESTARTS_PER_RUN or not ensure_ollama_running():
                    raise
                log("Ollama had stopped; started it again.")
                score, tokens = call_model(system, job_prompt(job))
        except (RateLimited, SetupError) as error:
            log(f"Stopped: {error}")
            stats["stopped_early"] = True
            break
        except PageGone as error:  # close it and don't try again
            db.mark_page_gone(job["key"], job["url"])
            stats["gone"] += 1
            errors_in_a_row = 0
            log(f"gone    {job['company']} · {job['title']}: {error} (closed)")
            continue
        except Exception as error:  # network down, site busy...: tried again next run
            stats["errors"] += 1
            errors_in_a_row += 1
            log(f"error   {job['company']} · {job['title']}: {error}")
            if errors_in_a_row >= 5:
                log("5 errors in a row: stopping. The remaining jobs will be scored next run.")
                stats["stopped_early"] = True
                break
            continue

        errors_in_a_row = 0
        hidden = hide_reason(score)
        db.save_score(job["key"], {**score.model_dump(), "fit_score": fit_score(score)}, hidden, MODEL,
                      profile_hash=profile)
        stats["scored"] += 1
        stats["hidden"] += hidden is not None
        stats["tokens"] += tokens
        log(f"{fit_score(score):>3}  {score.role_match}/{score.level_match}/{score.profile_match}  "
            f"{job['company']} · {job['title']}" + (f"  [hidden: {hidden}]" if hidden else ""))

    log(f"Scored {stats['scored']} jobs ({stats['hidden']} hidden by the rules), "
        + (f"{stats['gone']} pages gone (closed), " if stats["gone"] else "")
        + f"{stats['errors']} errors, {stats['tokens']:,} tokens.")
    free_model_memory()
    return stats


def score_job(key: str) -> int:
    """Score one job now (a job you added from a link) and save it. Returns its
    0-100 score. Leaves the model loaded: a running batch may still need it."""
    job = dict(db.job_to_score(key))
    ensure_description(job)
    score, _ = call_model(system_prompt(), job_prompt(job))
    total = fit_score(score)
    db.save_score(key, {**score.model_dump(), "fit_score": total}, hide_reason(score), MODEL)
    return total


def free_model_memory() -> None:
    """Unload the local model now (frees ~6 GB of RAM) instead of after keep_alive."""
    if PROVIDER != "ollama":
        return
    try:
        _client.post(f"{OLLAMA_URL}/api/generate", json={"model": MODEL, "keep_alive": 0}, timeout=30)
    except httpx.HTTPError:
        pass  # Ollama not running: nothing to free


# ------------------------------------------- rescore after a profile change

RESCORE_TASK = "rescore"
DEFAULT_SECONDS_PER_JOB = 10


def profile_change() -> int | None:
    """When most visible jobs were scored with another version of your profile:
    how many jobs a rescore would score again. None otherwise, including when
    most jobs were scored before profiles were tracked (unknown, not changed)."""
    current = profile_hash()
    hashes = db.rescore_profile_hashes()
    if current is None or not hashes:
        return None
    most_common = Counter(hashes).most_common(1)[0][0]
    if most_common is None or most_common == current:
        return None
    return len(hashes)


def seconds_per_job() -> float:
    """How long one score takes on this Mac, from the gaps between recent scores."""
    times = [datetime.fromisoformat(t) for t in db.recent_score_times()]
    gaps = [(a - b).total_seconds() for a, b in zip(times, times[1:])]
    gaps = [g for g in gaps if 0 < g <= 120]  # longer gaps are between runs, not between jobs
    return statistics.median(gaps) if len(gaps) >= 5 else DEFAULT_SECONDS_PER_JOB


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def rescore_status() -> dict | None:
    """The rescore started from the dashboard, while it runs: {"done", "total"}. Else None."""
    task = db.get_task(RESCORE_TASK)
    if task is None or task["finished_at"]:
        return None
    if task["pid"] is None:  # just started: the process id is saved a moment later
        started = datetime.fromisoformat(task["started_at"])
        if (datetime.now(started.tzinfo) - started).total_seconds() > 60:
            return None
    elif not _alive(task["pid"]):  # stopped without finishing (crash, Mac restarted)
        return None
    total = task["total"] or 0
    return {"done": min(db.count_scored_since(task["started_at"]), total), "total": total}


def _launch(args: list[str]) -> int:
    """Start a process in the background and return its id. Its output goes to logs/rescore.log."""
    log_dir = ROOT / "logs"
    log_dir.mkdir(exist_ok=True)
    with open(log_dir / "rescore.log", "a") as log:
        process = subprocess.Popen(args, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                   env={**os.environ, "JOB_TRACKER_DB": str(db.DB_PATH)},
                                   start_new_session=True)
    threading.Thread(target=process.wait, daemon=True).start()  # collect it when it ends
    return process.pid


def start_background_rescore() -> bool:
    """Rescore the visible jobs in a separate process, so the dashboard stays usable.
    Returns False (and starts nothing) if a rescore is already running."""
    if rescore_status() is not None:
        return False
    db.start_task(RESCORE_TASK, len(db.rescore_profile_hashes()))
    pid = _launch([sys.executable, str(ROOT / "scoring.py"), "--rescore", "--task", RESCORE_TASK])
    db.set_task_pid(RESCORE_TASK, pid)
    return True


# ------------------------------------------------------- compare local models

def compare_models(models: list[str], count: int, report_path: Path) -> None:
    """Score the same jobs with several local models, WITHOUT saving scores.
    Writes a side-by-side table (Markdown) to report_path and prints timings."""
    system = system_prompt()
    # One job per company, so the sample is varied (not 20 Mistral jobs).
    sample, seen = [], set()
    for job in jobs_in_priority_order():
        if job["company_id"] not in seen:
            seen.add(job["company_id"])
            sample.append(job)
        if len(sample) == count:
            break
    for job in sample:
        ensure_description(job)

    results: dict[str, list] = {}
    for model in models:
        print(f"\n== {model}")
        call_model(system, job_prompt(sample[0]), model)  # warm-up: loads the model into memory
        results[model] = []
        start = time.monotonic()
        for job in sample:
            t0 = time.monotonic()
            try:
                score, _ = call_model(system, job_prompt(job), model)
            except Exception as error:
                score = None
                print(f"  error on {job['title']}: {error}")
            seconds = time.monotonic() - t0
            results[model].append((score, seconds))
            if score:
                print(f"  {fit_score(score):>3}  {seconds:5.1f}s  {job['company']} · {job['title']}")
        total = time.monotonic() - start
        print(f"  average: {total / len(sample):.1f} s per job")

    lines = [f"# Model comparison ({date.today().isoformat()})", ""]
    for model in models:
        avg = sum(s for _, s in results[model]) / len(sample)
        lines.append(f"- **{model}**: {avg:.1f} s per job on average")
    lines += ["", "| Job | " + " | ".join(models) + " |", "|---|" + "---|" * len(models)]
    for i, job in enumerate(sample):
        cells = []
        for model in models:
            score, _ = results[model][i]
            if score is None:
                cells.append("error")
            else:
                hidden = hide_reason(score)
                cells.append(f"**{fit_score(score)}** · {ROLE_FAMILIES[score.role_family]} · "
                             f"{CONTRACT_TYPES[score.contract_type]}"
                             + (f" · *hidden: {hidden}*" if hidden else "")
                             + f"<br>{score.reason}")
        title = f"{job['company']} · [{job['title']}]({job.get('url', '')})"
        lines.append(f"| {title} | " + " | ".join(c.replace("|", "/") for c in cells) + " |")
    report_path.write_text("\n".join(lines) + "\n")
    print(f"\nReport written to {report_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Score jobs that have no AI score yet.")
    parser.add_argument("--limit", type=int, help="score at most this many jobs")
    parser.add_argument("--minutes", type=float, help="stop after this many minutes")
    parser.add_argument("--rescore", action="store_true",
                        help="score the visible jobs again (after a change to the scoring); "
                             "each keeps its old score until its new one is saved")
    parser.add_argument("--compare", nargs="+", metavar="MODEL",
                        help="compare local models on the same jobs without saving, e.g. "
                             "--compare ministral-3:8b qwen3.5:4b --limit 20")
    parser.add_argument("--task", help=argparse.SUPPRESS)  # set by the dashboard: marks the task done at the end
    args = parser.parse_args()
    db.init_db()
    if args.compare:
        compare_models(args.compare, args.limit or 20, ROOT / "model-comparison.md")
    else:
        try:
            score_pending(max_jobs=args.limit, max_minutes=args.minutes, rescore=args.rescore)
        finally:
            if args.task:
                db.finish_task(args.task)
