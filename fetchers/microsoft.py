"""Microsoft's job search (an Eightfold site), limited to Europe.

The company's id is its Eightfold domain: "microsoft.com".
Public API: https://apply.careers.microsoft.com/api/pcsx/search
  - 10 jobs per page at most, one country per search;
  - it answers "429 Too Many Requests" when asked too fast, so we pause
    between pages (and base.py waits and retries on a 429).
Like Workable, the list has no description: it is downloaded later, only
for jobs that pass the pre-filter, when AI scoring needs it.
"""

import time
from datetime import datetime, timezone

from models import Job

from .base import STUDENT_SEARCHES, get_json, html_to_text, normalize_workplace

API = "https://apply.careers.microsoft.com/api/pcsx"
PAGE_SIZE = 10  # the most the site gives per page
MAX_PAGES_PER_COUNTRY = 60  # safety stop
SECONDS_BETWEEN_PAGES = 2
# Country names as the site writes them.
EUROPE = ["France", "United Kingdom", "Ireland", "Germany", "Netherlands", "Belgium", "Luxembourg",
          "Switzerland", "Spain", "Italy", "Portugal", "Austria", "Sweden", "Denmark", "Norway",
          "Finland", "Poland", "Czech Republic", "Romania", "Greece"]
# The US, Canada and Australia: searched with student words only.
ABROAD = ["United States", "Canada", "Australia"]


def _pause() -> None:
    time.sleep(SECONDS_BETWEEN_PAGES)


def fetch(domain: str) -> list[Job]:
    by_id: dict[str, Job] = {}
    searches = [(country, "") for country in EUROPE]
    searches += [(country, words) for country in ABROAD for words in STUDENT_SEARCHES]
    for country, words in searches:
        for page in range(MAX_PAGES_PER_COUNTRY):
            _pause()
            data = get_json(f"{API}/search", params={"domain": domain, "query": words, "location": country,
                                                    "start": page * PAGE_SIZE, "num": PAGE_SIZE})["data"]
            batch = data.get("positions") or []
            for item in batch:
                posted = item.get("postedTs") or item.get("creationTs")
                by_id.setdefault(str(item["id"]), Job(
                    ats_job_id=str(item["id"]),
                    title=item["name"],
                    location=" / ".join(item.get("locations") or []),
                    remote=normalize_workplace(item.get("workLocationOption")),
                    department=item.get("department") or "",
                    url=f"https://apply.careers.microsoft.com/careers/job/{item['id']}",
                    posted_at=datetime.fromtimestamp(posted, tz=timezone.utc) if posted else None,
                ))
            if len(batch) < PAGE_SIZE or (page + 1) * PAGE_SIZE >= (data.get("count") or 0):
                break
    return list(by_id.values())


def fetch_description(domain: str, position_id: str) -> str:
    """Download one job's description."""
    _pause()
    data = get_json(f"{API}/position_details",
                    params={"position_id": position_id, "domain": domain, "hl": "en"})["data"]
    return html_to_text(data.get("jobDescription"))
