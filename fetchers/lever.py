"""Lever job boards (e.g. Pigment, Palantir, Malt).

Public API: https://api.lever.co/v0/postings/<company>?mode=json
Some European companies use the EU server: api.eu.lever.co
"""

from models import Job

from .base import get_json, html_to_text, normalize_workplace, parse_date


def fetch(site: str, eu: bool = False) -> list[Job]:
    host = "api.eu.lever.co" if eu else "api.lever.co"
    postings = get_json(f"https://{host}/v0/postings/{site}", params={"mode": "json"})
    jobs = []
    for p in postings:
        categories = p.get("categories") or {}
        locations = categories.get("allLocations") or [categories.get("location", "")]

        # Lever splits the description into an intro, titled lists, and a closing part.
        parts = [p.get("descriptionPlain", "")]
        for section in p.get("lists", []):
            parts.append(section.get("text", ""))
            parts.append(html_to_text(section.get("content")))
        parts.append(p.get("additionalPlain", ""))

        jobs.append(
            Job(
                ats_job_id=p["id"],
                title=p["text"],
                location=" / ".join(loc for loc in locations if loc),
                remote=normalize_workplace(p.get("workplaceType")),
                department=categories.get("team") or categories.get("department") or "",
                employment_type=categories.get("commitment") or "",
                url=p["hostedUrl"],
                description="\n".join(part for part in parts if part).strip(),
                posted_at=parse_date(p.get("createdAt")),
            )
        )
    return jobs
