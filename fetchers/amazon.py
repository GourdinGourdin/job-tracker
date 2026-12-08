"""Amazon's own job search (amazon.jobs), limited to Europe.

The company's id is not used (Amazon has one site): "amazon.jobs".
Public API: https://www.amazon.jobs/en/search.json (100 jobs per page at most).
Amazon lists over 10,000 jobs worldwide, so we only ask for European
countries (about 3,000 jobs, 30 pages). The list has the full description.
"""

from models import Job

from .base import STUDENT_SEARCHES, get_json, html_to_text, parse_date

SEARCH_URL = "https://www.amazon.jobs/en/search.json"
PAGE_SIZE = 100
MAX_PAGES = 60  # safety stop
# Amazon's country codes (3 letters) for Europe.
EUROPE = ["FRA", "GBR", "DEU", "IRL", "ESP", "ITA", "LUX", "NLD", "BEL", "CHE", "AUT", "POL", "CZE",
          "SVK", "ROU", "BGR", "HUN", "GRC", "PRT", "SWE", "DNK", "NOR", "FIN", "EST", "LVA", "LTU"]
# The US, Canada and Australia: searched with student words only (~500 jobs, not 10,000+).
ABROAD = ["USA", "CAN", "AUS"]


def fetch(_site: str = "amazon.jobs") -> list[Job]:
    jobs = []
    seen = set()
    searches = [(EUROPE, None)] + [(ABROAD, words) for words in STUDENT_SEARCHES]
    for countries, words in searches:
        _search(countries, words, jobs, seen)
    return jobs


def _search(countries: list[str], words: str | None, jobs: list[Job], seen: set) -> None:
    for page in range(MAX_PAGES):
        params = [("result_limit", PAGE_SIZE), ("offset", page * PAGE_SIZE)]
        params += [("normalized_country_code[]", code) for code in countries]
        if words:
            params.append(("base_query", words))
        data = get_json(SEARCH_URL, params=params)
        batch = data.get("jobs") or []
        for item in batch:
            job_id = str(item.get("id_icims") or item["id"])
            if job_id in seen:
                continue
            seen.add(job_id)
            parts = [item.get("description"), item.get("basic_qualifications"), item.get("preferred_qualifications")]
            jobs.append(
                Job(
                    ats_job_id=job_id,
                    title=item["title"],
                    location=item.get("location") or item.get("normalized_location") or "",
                    department=item.get("job_category") or "",
                    employment_type=item.get("job_schedule_type") or "",
                    url="https://www.amazon.jobs" + item["job_path"],
                    description="\n\n".join(html_to_text(p) for p in parts if p),
                    posted_at=parse_date(item.get("posted_date")),
                )
            )
        if len(batch) < PAGE_SIZE or (page + 1) * PAGE_SIZE >= (data.get("hits") or 0):
            break
