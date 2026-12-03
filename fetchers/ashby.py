"""Ashby job boards (e.g. Mistral AI, OpenAI, Alan, Qonto).

Public API: https://api.ashbyhq.com/posting-api/job-board/<company>
"""

from models import Job

from .base import get_json, html_to_text, normalize_workplace, parse_date


def fetch(board: str) -> list[Job]:
    data = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{board}")
    jobs = []
    for item in data.get("jobs", []):
        if not item.get("isListed", True):
            continue  # unlisted = hidden by the company, skip it
        locations = [item.get("location", "")]
        locations += [loc.get("location", "") for loc in item.get("secondaryLocations", [])]
        remote = normalize_workplace(item.get("workplaceType"))
        if remote is None and item.get("isRemote"):
            remote = "remote"

        jobs.append(
            Job(
                ats_job_id=item["id"],
                title=item["title"],
                location=" / ".join(loc for loc in locations if loc),
                remote=remote,
                department=" · ".join(x for x in (item.get("department"), item.get("team")) if x),
                employment_type=item.get("employmentType") or "",
                url=item["jobUrl"],
                description=item.get("descriptionPlain") or html_to_text(item.get("descriptionHtml")),
                posted_at=parse_date(item.get("publishedAt")),
            )
        )
    return jobs
