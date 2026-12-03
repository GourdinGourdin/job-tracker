"""Greenhouse job boards (e.g. Anthropic, Databricks, Dataiku).

Public API: https://boards-api.greenhouse.io/v1/boards/<company>/jobs
"""

from models import Job

from .base import get_json, html_to_text, parse_date


def fetch(board: str) -> list[Job]:
    data = get_json(
        f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs",
        params={"content": "true"},  # include the full description
    )
    jobs = []
    for item in data.get("jobs", []):
        jobs.append(
            Job(
                ats_job_id=str(item["id"]),
                title=item["title"],
                location=(item.get("location") or {}).get("name", ""),
                department=", ".join(d["name"] for d in item.get("departments", [])),
                url=item["absolute_url"],
                description=html_to_text(item.get("content")),
                posted_at=parse_date(item.get("first_published") or item.get("updated_at")),
            )
        )
    return jobs
