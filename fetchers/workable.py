"""Workable job boards (e.g. Hugging Face, Giskard).

Public API: https://apply.workable.com/api/v1/widget/accounts/<company>
This list has no job descriptions. We fetch them later, only for jobs
that pass the pre-filter, when AI scoring needs them (milestone 3).
"""

from models import Job

from .base import get_json, html_to_text, parse_date


def fetch_description(account: str, shortcode: str) -> str:
    """Download one job's full text (description, requirements, benefits)."""
    data = get_json(f"https://apply.workable.com/api/v2/accounts/{account}/jobs/{shortcode}")
    parts = (data.get("description"), data.get("requirements"), data.get("benefits"))
    return "\n\n".join(html_to_text(p) for p in parts if p)


def fetch(account: str) -> list[Job]:
    data = get_json(f"https://apply.workable.com/api/v1/widget/accounts/{account}")
    jobs = []
    for item in data.get("jobs", []):
        places = item.get("locations") or [item]
        location = " / ".join(
            ", ".join(x for x in (p.get("city"), p.get("country")) if x) for p in places
        )
        jobs.append(
            Job(
                ats_job_id=item["shortcode"],
                title=item["title"],
                location=location,
                remote="remote" if item.get("telecommuting") else None,
                department=item.get("department") or "",
                employment_type=item.get("employment_type") or "",
                url=item["url"],
                posted_at=parse_date(item.get("published_on") or item.get("created_at")),
            )
        )
    return jobs
