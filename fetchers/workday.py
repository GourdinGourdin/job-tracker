"""Workday job sites (e.g. NVIDIA, Salesforce, Ardian).

The company's id is "<tenant>/<server>/<site>", read from its careers URL:
https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite -> "nvidia/wd5/NVIDIAExternalCareerSite"

Public API (the one the careers page itself uses):
  POST https://<tenant>.<server>.myworkdayjobs.com/wday/cxs/<tenant>/<site>/jobs
       gives 20 jobs per page, with title, location and "Posted 3 Days Ago".
  GET  .../wday/cxs/<tenant>/<site>/job/<...>  gives one job's description.

Big companies list thousands of jobs, so on a large site we only ask for the
jobs in European countries, one country at a time (that also tells us the
country of jobs listed as "2 Locations"). Small sites are read in full.
Like Workable, the list has no description: it is downloaded later, only
for jobs that pass the pre-filter, when AI scoring needs it.
"""

import re
from datetime import datetime, time, timedelta, timezone

from locations import parse_location
from models import Job

from .base import ABROAD_COUNTRIES, STUDENT_SEARCHES, get_json, html_to_text, post_json

PAGE_SIZE = 20  # the most Workday gives per page
# Above this many jobs, only European countries are fetched.
LARGE_SITE = 300
# Safety stop, in case a site keeps answering with new pages.
MAX_PAGES_PER_SEARCH = 100


def _search_url(ats_id: str) -> tuple[str, str]:
    tenant, server, site = ats_id.split("/")
    host = f"https://{tenant}.{server}.myworkdayjobs.com"
    return f"{host}/wday/cxs/{tenant}/{site}/jobs", f"{host}/{site}"


def posted_date(text: str | None, today: datetime | None = None) -> datetime | None:
    """'Posted Today' / 'Posted Yesterday' / 'Posted 3 Days Ago' / 'Posted 30+ Days Ago' -> a date."""
    if not text:
        return None
    today = today or datetime.combine(datetime.now(timezone.utc).date(), time(), tzinfo=timezone.utc)
    text = text.lower()
    if "today" in text:
        return today
    if "yesterday" in text:
        return today - timedelta(days=1)
    days = re.search(r"(\d+)\+?\s*days?", text)
    if not days:
        return None
    # "30+ Days Ago" means more than 30: count it as 31, so it counts as over a month old.
    return today - timedelta(days=int(days.group(1)) + ("+" in text))


def _page(url: str, facets: dict, page: int, words: str = "") -> dict:
    return post_json(url, {"appliedFacets": facets, "limit": PAGE_SIZE,
                           "offset": page * PAGE_SIZE, "searchText": words})


def _search(url: str, facets: dict, first: dict | None = None, words: str = "") -> list[dict]:
    """Every job matching these filters (and search words), page by page."""
    first = first or _page(url, facets, 0, words)
    total = first.get("total") or 0  # Workday only gives the total on the first page
    postings = list(first.get("jobPostings") or [])
    for page in range(1, MAX_PAGES_PER_SEARCH):
        if len(postings) >= total:
            break
        batch = _page(url, facets, page, words).get("jobPostings") or []
        if not batch:
            break
        postings += batch
    return postings


def _all_facets(facets: list[dict]):
    """Workday nests facets (Locations > Country...): yield every one of them."""
    for facet in facets:
        values = facet.get("values") or []
        if values and "facetParameter" in values[0]:
            yield from _all_facets(values)
        elif "facetParameter" in facet:
            yield facet


def european_countries(facets: list[dict]) -> tuple[str, list[dict], list[dict]] | None:
    """Find the 'country' filter (its name differs between companies), its European
    values, and its US / Canada / Australia values. None if the site has no country filter."""
    for facet in _all_facets(facets):
        values = facet.get("values") or []
        countries = [v for v in values if _is_country(v.get("descriptor"))]
        if len(values) >= 3 and len(countries) >= 0.8 * len(values):
            europe = [v for v in countries
                      if any(p.continent == "EU" for p in parse_location(v["descriptor"]))]
            abroad = [v for v in countries
                      if any(p.country in ABROAD_COUNTRIES for p in parse_location(v["descriptor"]))]
            return facet["facetParameter"], europe, abroad
    return None


def _is_country(name: str | None) -> bool:
    places = parse_location(name)
    return len(places) == 1 and places[0].city is None and places[0].country is not None


def _job_id(posting: dict) -> str:
    # The path ends with the job's reference: ".../Software-Engineer_JR2024865" -> "JR2024865".
    return posting["externalPath"].rsplit("_", 1)[-1]


def fetch(ats_id: str) -> list[Job]:
    url, public_url = _search_url(ats_id)
    first = _page(url, {}, 0)
    countries_of: dict[str, list[str]] = {}

    europe = european_countries(first.get("facets") or [])
    if (first.get("total") or 0) > LARGE_SITE and europe:
        parameter, countries, abroad = europe
        by_id: dict[str, dict] = {}
        # Europe: every job. US / Canada / Australia: student searches only.
        searches = [(country, "") for country in countries]
        searches += [(country, words) for country in abroad for words in STUDENT_SEARCHES]
        for country, words in searches:
            for posting in _search(url, {parameter: [country["id"]]}, words=words):
                by_id.setdefault(_job_id(posting), posting)
                if country["descriptor"] not in countries_of.get(_job_id(posting), []):
                    countries_of.setdefault(_job_id(posting), []).append(country["descriptor"])
        postings = list(by_id.values())
    else:
        postings = _search(url, {}, first)

    jobs = []
    for posting in postings:
        job_id = _job_id(posting)
        location = posting.get("locationsText") or ""
        if re.fullmatch(r"\d+ Locations", location) and job_id in countries_of:
            # "3 Locations": name the European countries we found it in.
            location = " / ".join(countries_of[job_id]) + " (+ other locations)"
        jobs.append(
            Job(
                ats_job_id=job_id,
                title=posting["title"],
                location=location,
                url=public_url + posting["externalPath"],
                posted_at=posted_date(posting.get("postedOn")),
            )
        )
    return jobs


def fetch_description(job_url: str) -> str:
    """Download one job's description, from its public page address."""
    match = re.match(r"(https://([^.]+)\.[^/]+)/([^/]+)(/job/.+)", job_url)
    if not match:
        return ""
    host, tenant, site, path = match.groups()
    data = get_json(f"{host}/wday/cxs/{tenant}/{site}{path}")
    return html_to_text((data.get("jobPostingInfo") or {}).get("jobDescription"))
