"""Application kit: the local model drafts help for one application.

For a saved or applied job, it writes three things from your profile (CV +
brief) and the posting:
  - 3 CV bullets to stress
  - a short "why me / why this company" paragraph
  - 3-5 likely interview topics

The result is added to the job's notes under a dated heading.

It always runs on the local model (Ollama), even when scoring uses a hosted
API: your CV never leaves this Mac.
"""

import re
from datetime import date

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
        raise KitError("The local model isn't running. Open the Ollama app, then try again.")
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
    notes = job.get("notes")
    notes = str(notes).rstrip() if isinstance(notes, str) and notes.strip() else ""
    db.update_application(keys, {"notes": f"{notes}\n\n{text}" if notes else text})
    return text
