"""Jibe careers sites (e.g. AXA, Schneider Electric).

The company's id is its careers site, e.g. "careers.axa.com".
Public API: https://<site>/api/jobs?page=1&limit=100 (100 jobs per page at most).
The list has the full description, so there is nothing to download later.
"""

from models import Job

from .base import get_json, html_to_text, normalize_workplace, parse_date

PAGE_SIZE = 100
MAX_PAGES = 100  # safety stop


def _first(value) -> str:
    """Jibe gives most tags as a list of one text: ['Full-time'] -> 'Full-time'."""
    if isinstance(value, list):
        return str(value[0]) if value else ""
    return str(value or "")


def _workplace(item: dict) -> str | None:
    # Some companies put "Onsite" / "Hybrid" / "Remote" in a tag; which tag differs.
    for key in ("tags7", "tags6", "tags5"):
        tag = _first(item.get(key)).strip().lower()
        if tag in ("onsite", "on-site", "on site", "hybrid", "remote"):
            return normalize_workplace(tag)
    return None


def fetch(site: str) -> list[Job]:
    jobs = []
    seen = set()
    for page in range(1, MAX_PAGES + 1):
        data = get_json(f"https://{site}/api/jobs", params={"page": page, "limit": PAGE_SIZE})
        batch = data.get("jobs") or []
        for wrapper in batch:
            item = wrapper.get("data", wrapper)
            if item["slug"] in seen:
                continue
            seen.add(item["slug"])
            categories = [c.get("name", "").strip() for c in item.get("categories") or []]
            jobs.append(
                Job(
                    ats_job_id=str(item["slug"]),
                    title=item["title"],
                    location=item.get("full_location") or item.get("short_location") or item.get("country") or "",
                    remote=_workplace(item),
                    department=", ".join(c for c in categories if c),
                    employment_type=_first(item.get("tags1")) or item.get("employment_type") or "",
                    url=f"https://{site}/jobs/{item['slug']}?lang={item.get('language') or 'en-us'}",
                    description=html_to_text(item.get("description")),
                    posted_at=parse_date(item.get("posted_date")) or parse_date(item.get("create_date")),
                )
            )
        if len(batch) < PAGE_SIZE or page * PAGE_SIZE >= (data.get("totalCount") or 0):
            break
    return jobs
