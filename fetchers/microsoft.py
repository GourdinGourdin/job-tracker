"""Microsoft's job search (an Eightfold site), limited to Europe.

The company's id is its Eightfold domain: "microsoft.com".
Public API: https://apply.careers.microsoft.com/api/pcsx/search
  - 10 jobs per page at most, one country per search;
  - it answers "429 Too Many Requests" when asked too fast: we read 4
    countries at a time, and base.py waits and retries on a 429 (a test of
    130 requests, 4 at a time, on 2026-12-08: 126 answered, 4 got a 429).
Like Workable, the list has no description: it is downloaded later, only
for jobs that pass the pre-filter, when AI scoring needs it.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from models import Job

from .base import STUDENT_SEARCHES, get_json, html_to_text, normalize_workplace

API = "https://apply.careers.microsoft.com/api/pcsx"
PAGE_SIZE = 10  # the most the site gives per page
MAX_PAGES_PER_COUNTRY = 60  # safety stop
SEARCHES_AT_ONCE = 4  # countries read at the same time
# Country names as the site writes them.
EUROPE = ["France", "United Kingdom", "Ireland", "Germany", "Netherlands", "Belgium", "Luxembourg",
          "Switzerland", "Spain", "Italy", "Portugal", "Austria", "Sweden", "Denmark", "Norway",
          "Finland", "Poland", "Czech Republic", "Romania", "Greece"]
# The US, Canada and Australia: searched with student words only.
ABROAD = ["United States", "Canada", "Australia"]


def _search(domain: str, country: str, words: str) -> list[Job]:
    """Every page of one search (one country, optional words)."""
    jobs = []
    for page in range(MAX_PAGES_PER_COUNTRY):
        data = get_json(f"{API}/search", params={"domain": domain, "query": words, "location": country,
                                                "start": page * PAGE_SIZE, "num": PAGE_SIZE})["data"]
        batch = data.get("positions") or []
        for item in batch:
            posted = item.get("postedTs") or item.get("creationTs")
            jobs.append(Job(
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
    return jobs


def fetch(domain: str) -> list[Job]:
    searches = [(country, "") for country in EUROPE]
    searches += [(country, words) for country in ABROAD for words in STUDENT_SEARCHES]
    with ThreadPoolExecutor(max_workers=SEARCHES_AT_ONCE) as pool:
        results = list(pool.map(lambda search: _search(domain, *search), searches))
    by_id: dict[str, Job] = {}
    for jobs in results:  # in the searches' order: a job listed in two countries keeps the first
        for job in jobs:
            by_id.setdefault(job.ats_job_id, job)
    return list(by_id.values())


def fetch_description(domain: str, position_id: str) -> str:
    """Download one job's description."""
    data = get_json(f"{API}/position_details",
                    params={"position_id": position_id, "domain": domain, "hl": "en"})["data"]
    return html_to_text(data.get("jobDescription"))
