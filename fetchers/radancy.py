"""Radancy (TalentBrew) careers sites (e.g. L'Oréal, Vinci), limited to Europe, the US, Canada and Australia.

The company's id is its careers site with its language folder, e.g.
"careers.loreal.com/en".

Public search (the one the careers page itself uses):
  GET https://<site>/search-jobs/results?...  answers JSON holding two pieces
  of HTML: the filters (with the list of countries) and one page of results
  (up to 100 jobs: title, location, link).
We read the country filter once, then ask only for the European countries.
The list has no description or date: the description is downloaded later
from the job's page, only for jobs that pass the pre-filter.
"""

import html
import re

from models import Job

from .base import get_json, get_text, in_target_area, json_ld_description, pause

PAGE_SIZE = 100
MAX_PAGES = 100  # safety stop
COUNTRY_FILTER = "2"  # Radancy's filter type for countries

SEARCH = {"ActiveFacetID": 0, "Distance": 50, "RadiusUnitType": 0, "ShowRadius": "False",
          "IsPagination": "False", "FacetType": 0, "SearchResultsModuleName": "Search Results",
          "SortCriteria": 0, "SortDirection": 0, "SearchType": 5}


def _clean(raw: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", raw)).split())


def european_countries(filters_html: str) -> list[str]:
    """The ids of the European countries in the site's country filter."""
    found = re.findall(r'data-facet-type="' + COUNTRY_FILTER + r'" data-id="(\d+)"[^>]*data-display="([^"]*)"',
                       filters_html)
    return [country_id for country_id, name in found if in_target_area(html.unescape(name))]


def parse_results(results_html: str, site: str) -> list[Job]:
    """The jobs in one page of results."""
    host = "https://" + site.split("/")[0]
    jobs = []
    for link in re.finditer(r'<a\b([^>]*\bdata-job-id="(\d+)"[^>]*)>(.*?)</a>', results_html, re.S):
        attributes, job_id, inside = link.groups()
        href = re.search(r'href="([^"]+)"', attributes)
        title = re.search(r'class="[^"]*job-?title[^"]*"[^>]*>(.*?)</', inside, re.S)
        location = re.search(r'class="[^"]*job-location[^"]*"[^>]*>(.*?)</', inside, re.S)
        category = re.search(r'class="[^"]*job-categor[^"]*"[^>]*>(.*?)</', inside, re.S)
        if not href or not title:
            continue
        jobs.append(Job(
            ats_job_id=job_id,
            title=_clean(title.group(1)),
            location=_clean(location.group(1)) if location else "",
            department=_clean(category.group(1)).title() if category else "",
            url=host + html.unescape(href.group(1)),
        ))
    return jobs


def fetch(site: str) -> list[Job]:
    url = f"https://{site}/search-jobs/results"
    filters = get_json(url, params={**SEARCH, "CurrentPage": 1, "RecordsPerPage": 1,
                                    "SearchFiltersModuleName": "Search Filters"})["filters"]
    params = dict(SEARCH, RecordsPerPage=PAGE_SIZE)
    for n, country_id in enumerate(european_countries(filters)):
        params[f"FacetFilters[{n}].ID"] = country_id
        params[f"FacetFilters[{n}].FacetType"] = COUNTRY_FILTER
        params[f"FacetFilters[{n}].IsApplied"] = "true"

    jobs: dict[str, Job] = {}
    for page in range(1, MAX_PAGES + 1):
        pause()
        results = get_json(url, params={**params, "CurrentPage": page})["results"]
        batch = parse_results(results, site)
        for job in batch:
            jobs.setdefault(job.ats_job_id, job)
        pages = re.search(r'data-total-pages="(\d+)"', results)
        if not batch or page >= int(pages.group(1) if pages else 1):
            break
    return list(jobs.values())


def fetch_description(job_url: str) -> str:
    """Download one job's description, from its public page."""
    pause()
    return json_ld_description(get_text(job_url))
