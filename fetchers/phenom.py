"""Phenom careers sites (e.g. Orange, BCG X), limited to Europe, the US, Canada and Australia.

The company's id is its careers site with its language folder, e.g.
"orange.jobs/gb/en". To keep only one part of a group, add a filter the
site offers: "careers.bcg.com/global/en?company=BCG X".

How it works (the same steps the careers page takes in a browser):
  1. GET https://<site>/search-results: the page holds the site's settings
     (language, page id) and the list of countries with open jobs.
  2. POST https://<site's host>/widgets: the job search, 100 jobs per page,
     asked only for the European countries.
The list has no full description: it is downloaded later from the job's
page, only for jobs that pass the pre-filter, when AI scoring needs it.
"""

import json
import re
from urllib.parse import parse_qs

from models import Job

from .base import get_text, in_target_area, json_ld_description, normalize_workplace, parse_date, pause, post_json

PAGE_SIZE = 100
MAX_PAGES = 50  # safety stop


def _site_settings(page: str) -> tuple[dict, dict]:
    """The site's settings (phApp) and the first search (phApp.ddo) written in the page."""
    settings = re.search(r"phApp = phApp \|\| (\{.*?\});", page)
    ddo = re.search(r"phApp\.ddo = (\{.*?\});\s*phApp\.", page, re.S)
    if not settings or not ddo:
        raise ValueError("this page no longer looks like a Phenom careers site")
    return json.loads(settings.group(1)), json.loads(ddo.group(1))


def _countries(first_search: dict) -> list[str]:
    """The countries the site lists jobs in, as it writes them ('FRANCE', 'Germany')."""
    for facet in first_search.get("data", {}).get("aggregations") or []:
        if facet.get("field") == "country":
            return list(facet.get("value") or {})
    return []


def _slug(title: str) -> str:
    return re.sub(r"[^\w]+", "-", title).strip("-")


def fetch(ats_id: str) -> list[Job]:
    site, _, query = ats_id.partition("?")
    filters = {key: values for key, values in parse_qs(query).items()}
    settings, ddo = _site_settings(get_text(f"https://{site}/search-results"))
    europe = [c for c in _countries(ddo.get("eagerLoadRefineSearch") or {}) if in_target_area(c)]
    if europe:
        filters["country"] = europe

    base_url = settings["baseUrl"]  # e.g. https://orange.jobs/gb/en/
    jobs: dict[str, Job] = {}
    for page in range(MAX_PAGES):
        pause()
        answer = post_json(settings["widgetApiEndpoint"], {
            "lang": settings["locale"], "country": settings["country"], "pageId": settings["pageId"],
            "deviceType": "desktop", "siteType": "external", "pageName": "search-results",
            "ddoKey": "refineSearch", "sortBy": "Most recent", "subsearch": "", "keywords": "",
            "from": page * PAGE_SIZE, "size": PAGE_SIZE, "jobs": True, "counts": False,
            "all_fields": list(filters), "selected_fields": filters,
            "clearAll": False, "jdsource": "facets", "isSliderEnable": False, "global": True, "locationData": {},
        })["refineSearch"]
        batch = (answer.get("data") or {}).get("jobs") or []
        for item in batch:
            job_id = str(item["jobId"])
            jobs.setdefault(job_id, Job(
                ats_job_id=job_id,
                title=item["title"],
                location=" / ".join(item.get("multi_location") or []) or item.get("location") or "",
                remote=normalize_workplace(item.get("workModel")),
                department=item.get("category") or "",
                employment_type=item.get("contractType") or item.get("jobType") or item.get("type") or "",
                url=f"{base_url}job/{job_id}/{_slug(item['title'])}",
                posted_at=parse_date(item.get("postedDate")) or parse_date(item.get("dateCreated")),
            ))
        if len(batch) < PAGE_SIZE or (page + 1) * PAGE_SIZE >= (answer.get("totalHits") or 0):
            break
    return list(jobs.values())


def fetch_description(job_url: str) -> str:
    """Download one job's description, from its public page."""
    pause()
    return json_ld_description(get_text(job_url))
