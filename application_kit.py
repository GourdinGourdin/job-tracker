"""Application kit: the local model drafts help for one application.

For a saved or applied job, it writes three things from your profile (CV +
brief) and the posting:
  - 3 CV bullets to stress
  - a short "why me / why this company" paragraph
  - 3-5 likely interview topics

The result is added to the job's notes under a dated heading.

It always runs on the local model (Ollama), even when scoring uses a hosted
API: your CV never leaves this Mac.

When you save a job, the kit is drafted in the background (see the end of this
file): a separate process takes the queued kits one at a time, so the
dashboard never waits for the model.
"""

import argparse
import fcntl
import os
import re
import subprocess
import sys
import threading
from datetime import date, datetime, timezone
from pathlib import Path

import httpx
from pydantic import BaseModel, Field

import db
import scoring

# The local model only. If scoring is set to Ollama with another model, use that one.
MODEL = scoring.MODEL if scoring.PROVIDER == "ollama" else scoring.DEFAULT_MODELS["ollama"]
HEADING = "Application kit"


class KitError(Exception):
    """Something went wrong drafting the kit. The message is safe to show."""


class ApplicationKit(BaseModel):
    cv_bullets: list[str] = Field(min_length=1, max_length=3,
                                  description="3 achievements from the CV to stress, one sentence of at most 30 words each")
    why_me: str = Field(description="3-4 sentences in the first person: why me, why this company")
    interview_topics: list[str] = Field(min_length=1, max_length=5,
                                        description="3-5 likely interview topics, a short phrase of at most 8 words each")


INSTRUCTIONS = """You help a candidate prepare one job application.

Use only facts from the candidate's profile below. Never invent experience, numbers or
employers. Be specific to this company and role; avoid generic phrases. Plain text, no markdown.

Write:
- cv_bullets: the 3 achievements or experiences from the CV the candidate should stress for this job.
  One sentence each, at most 30 words, starting with a verb.
- why_me: one paragraph of 3-4 sentences, written in the first person ("I"), on why the candidate
  fits this role and why this company.
- interview_topics: 3 to 5 topics the interviewers will likely ask about. A short phrase each,
  at most 8 words, not a question.

{language}

The candidate's profile:
{profile}
"""

IN_FRENCH = "The posting is in French: write every answer in French."
IN_ENGLISH = "Write every answer in English."


def call_model(system: str, user: str) -> ApplicationKit:
    """Ask the local model for the kit. Replaced by a fake one in tests."""
    body = {
        "model": MODEL,
        "stream": False,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "format": ApplicationKit.model_json_schema(),
        "options": {"temperature": 0.3, "num_ctx": 8192},
        "keep_alive": "5m",
    }
    if scoring._can_think(MODEL):
        body["think"] = False
    try:
        response = scoring._client.post(f"{scoring.OLLAMA_URL}/api/chat", json=body)
    except httpx.ConnectError:
        # Start Ollama's background server (never the app) and try once more.
        if not scoring.ensure_ollama_running():
            raise KitError("The local model isn't running and couldn't be started. Try again in a minute.")
        try:
            response = scoring._client.post(f"{scoring.OLLAMA_URL}/api/chat", json=body)
        except httpx.ConnectError:
            raise KitError("The local model isn't running and couldn't be started. Try again in a minute.")
    if response.status_code == 404:
        raise KitError(f"The model {MODEL} isn't downloaded yet. Ask for help installing it, then try again.")
    response.raise_for_status()
    return ApplicationKit.model_validate_json(response.json()["message"]["content"])


def _plain(text: str) -> str:
    return re.sub(r"\*\*|__", "", text).strip()


def kit_markdown(kit: ApplicationKit, french: bool, today: date | None = None) -> str:
    """The kit as notes text, under a dated heading."""
    today = today or date.today()
    titles = (("CV points à mettre en avant", "Pourquoi moi / pourquoi cette entreprise", "Sujets d'entretien probables")
              if french else ("CV bullets to stress", "Why me / why this company", "Likely interview topics"))
    lines = [f"## {HEADING} · {today:%d %b %Y}", "", f"**{titles[0]}**"]
    lines += [f"- {_plain(b)}" for b in kit.cv_bullets]
    lines += ["", f"**{titles[1]}**", _plain(kit.why_me), "", f"**{titles[2]}**"]
    lines += [f"- {_plain(t)}" for t in kit.interview_topics]
    return "\n".join(lines)


def prepare(job, keys) -> str:
    """Draft the kit for `job` (a row with title, company, description, language,
    notes...), append it to the notes of every posting in `keys`, and return it.
    Raises KitError with a message to show when it can't."""
    french = job.get("language") == "fr"
    try:
        profile = scoring.load_profile()
    except RuntimeError as e:
        raise KitError(str(e))
    system = INSTRUCTIONS.format(language=IN_FRENCH if french else IN_ENGLISH, profile=profile)
    try:
        kit = call_model(system, scoring.job_prompt(job))
    except KitError:
        raise
    except Exception:
        raise KitError("The local model couldn't draft the kit this time. Try again in a minute.")

    text = kit_markdown(kit, french)
    db.append_notes(keys, text)  # the notes as they are now: you may have edited them meanwhile
    return text


# ------------------------------------------- drafted in the background on Save

WORKER_TASK = "kit-worker"  # the worker's row in the tasks table
WORKER_START_SECONDS = 30  # a worker just launched may take this long to take the lock
NOT_ANSWERING = ("The AI on this Mac didn't answer, so the kit wasn't drafted. "
                 "Click Prepare application to try again.")
UNEXPECTED = "Something went wrong drafting the kit. Click Prepare application to try again."


def draft_in_background(keys) -> bool:
    """Queue a kit for a job you just saved (every posting in `keys`) and start the
    background worker if needed. A job never gets a second automatic kit.
    Returns True if a kit was queued."""
    if not db.queue_kit(keys):
        return False
    keep_drafting()
    return True


def kit_state(keys, notes=None) -> tuple[str, str | None] | None:
    """Where the job's kit is: ("drafting", None) while queued or under way, ("ready", None),
    ("failed", message to show), or None if it has none. A kit already in the job's
    `notes` (e.g. from the Prepare application button) counts as ready."""
    task = db.kit_of(keys)
    if task and task["finished_at"] is None:
        return "drafting", None
    if isinstance(notes, str) and f"## {HEADING} · " in notes:
        return "ready", None
    if task and task["error"]:
        return "failed", task["error"]
    return ("ready", None) if task else None


def _logs() -> Path:
    folder = db.DB_PATH.parent / "logs"
    folder.mkdir(exist_ok=True)
    return folder


def worker_running() -> bool:
    """A worker holds the lock while it drafts (the lock goes if the worker dies).
    One launched a moment ago counts too: it may not have the lock yet."""
    task = db.get_task(WORKER_TASK)
    if task and task["finished_at"] is None:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(task["started_at"])
        if age.total_seconds() < WORKER_START_SECONDS:
            return True
    with open(_logs() / "kits.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def keep_drafting() -> None:
    """Start the background worker if kits wait and no worker is running."""
    if db.kits_waiting() and not worker_running():
        db.start_task(WORKER_TASK, 0)
        _launch_worker()


def _launch_worker() -> None:
    """`python application_kit.py --worker`, in the background. Its output goes to logs/kits.log."""
    with open(_logs() / "kits.log", "a") as log:
        process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--worker"],
                                   cwd=Path(__file__).parent, stdout=log, stderr=subprocess.STDOUT,
                                   env={**os.environ, "JOB_TRACKER_DB": str(db.DB_PATH)},
                                   start_new_session=True)
    threading.Thread(target=process.wait, daemon=True).start()  # collect it when it ends


def drain(log=print) -> int:
    """Draft every waiting kit, oldest first, one at a time (the worker's job).
    Returns how many were drafted."""
    drafted = 0
    while (task := db.claim_next_kit(os.getpid())) is not None:
        drafted += _draft(task, log)
    return drafted


def _draft(task: dict, log) -> int:
    keys = task["job_keys"]
    job = db.job_with_company(keys[0])
    if job is None or job["status"] in ("new", "dismissed"):  # unsaved before its turn
        db.drop_kit(task["name"])  # so saving it again later queues it again
        log(f"{task['name']}: skipped, no longer saved")
        return 0
    try:
        if not scoring.ensure_ollama_running():  # starts Ollama's server if it isn't answering
            raise KitError(NOT_ANSWERING)
        prepare(job, keys)
    except KitError as e:
        db.finish_kit(task["name"], str(e))
        log(f"{task['name']}: {e}")
        return 0
    except Exception as e:  # never leave a kit "drafting" forever
        db.finish_kit(task["name"], UNEXPECTED)
        log(f"{task['name']}: {e!r}")
        return 0
    db.finish_kit(task["name"])
    log(f"{task['name']}: drafted")
    return 1


def work() -> None:
    """The background worker: wait until no other worker drafts, then draft every waiting kit."""
    try:
        while True:
            with open(_logs() / "kits.lock", "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)  # one worker at a time; a second one waits here
                db.requeue_unfinished_kits()  # left half-done by a worker that stopped (crash, Mac restarted)
                drain()
            if not db.kits_waiting():  # else one was queued just as this worker finished
                return
    finally:
        db.finish_task(WORKER_TASK)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Draft the application kits queued by the dashboard.")
    parser.add_argument("--worker", action="store_true", help="draft every queued kit, then stop")
    args = parser.parse_args()
    db.init_db()
    if args.worker:
        work()
