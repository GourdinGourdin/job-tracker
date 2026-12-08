"""Revolut's own careers site, limited to Europe, the US, Canada and Australia.

The company's id is not used (Revolut has one site): "revolut.com".
https://www.revolut.com/careers/ is a Next.js page: every open position is in
the data written in the page (<script id="__NEXT_DATA__">), with its title,
team and locations ("Madrid" / office, "Poland - Remote" / remote). We keep
positions with at least one European location. Each position's page has its
description, downloaded later, only for jobs that pass the pre-filter.
"""

import re

from models import Job

from .base import get_text, html_to_text, in_target_area, next_data, pause

CAREERS = "https://www.revolut.com/careers"


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


def _remote(locations: list[dict]) -> str | None:
    kinds = {place.get("type") for place in locations}
    if kinds == {"remote"}:
        return "remote"
    if kinds == {"office"}:
        return "onsite"
    return None  # some offices, some remote: depends on the place


def _place(place: dict) -> str:
    name, country = place.get("name") or "", place.get("country") or ""
    return name if not country or country.lower() in name.lower() else f"{name}, {country}"


def parse_positions(page: str) -> list[Job]:
    positions = next_data(page).get("props", {}).get("pageProps", {}).get("positions") or []
    jobs = []
    for item in positions:
        locations = item.get("locations") or []
        if not any(in_target_area(place.get("country")) for place in locations):
            continue
        jobs.append(Job(
            ats_job_id=item["id"],
            title=item["text"],
            location=" / ".join(_place(place) for place in locations),
            remote=_remote(locations),
            department=item.get("team") or "",
            url=f"{CAREERS}/position/{_slug(item['text'])}-{item['id']}/",
            description=html_to_text(item.get("description")),
        ))
    return jobs


def fetch(_site: str = "revolut.com") -> list[Job]:
    return parse_positions(get_text(f"{CAREERS}/"))


def fetch_description(job_url: str) -> str:
    """Download one position's description, from its page."""
    pause()
    position = next_data(get_text(job_url)).get("props", {}).get("pageProps", {}).get("position") or {}
    return html_to_text(position.get("description"))
