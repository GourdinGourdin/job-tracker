"""Avature careers sites (e.g. TotalEnergies), limited to Europe, the US, Canada and Australia.

The company's id is its careers portal, e.g. "jobs.totalenergies.com/en_US/careers"
(TotalEnergies' Avature site, totalenergies.avature.net, sends you there).

There is no JSON: we read the search page's HTML, 20 jobs per page (the most
it gives), newest first. Each job shows its title, date, country and type of
contract. The site lists 1,000+ jobs worldwide, so we stop once jobs are older
than MAX_AGE_DAYS (the tracker hides jobs over a month old anyway) and keep
only jobs in European countries.
The description is downloaded later from the job's page, only for jobs that
pass the pre-filter.
"""

import html
import re
from datetime import datetime, timedelta, timezone

from models import Job

from .base import get_text, html_to_text, in_target_area, pause

PAGE_SIZE = 20  # the most the site gives per page
MAX_PAGES = 60  # safety stop
MAX_AGE_DAYS = 60  # stop reading once jobs are older than this


def _clean(raw: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", raw)).split())


def _date(text: str) -> datetime | None:
    try:  # written "03-12-2026" (day-month-year)
        return datetime.strptime(text.strip(), "%d-%m-%Y").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def parse_page(page: str) -> list[tuple[Job, str]]:
    """The jobs on one search page, each with its country."""
    found = []
    for block in re.split(r'<div class="article article--result"', page)[1:]:
        link = re.search(r'<a[^>]*href="([^"]*/JobDetail/(?:[^"]*/)?(\d+))"[^>]*>(.*?)</a>', block, re.S)
        if not link:
            continue
        fields = {name: _clean(value) for name, value in
                  re.findall(r'class="list-item list-item-(\w+)">(.*?)</li>', block, re.S)}
        found.append((Job(
            ats_job_id=link.group(2),
            title=_clean(link.group(3)),
            location=fields.get("jobCountry", ""),
            employment_type=fields.get("employmentType", ""),
            department=fields.get("jobEmployerCompany", ""),
            url=html.unescape(link.group(1)),
            posted_at=_date(fields.get("jobCreationDate", "")),
        ), fields.get("jobCountry", "")))
    return found


def fetch(portal: str) -> list[Job]:
    oldest = datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS)
    jobs: dict[str, Job] = {}
    for page in range(MAX_PAGES):
        pause()
        batch = parse_page(get_text(f"https://{portal}/SearchJobs",
                                    params={"jobRecordsPerPage": PAGE_SIZE, "jobOffset": page * PAGE_SIZE}))
        for job, country in batch:
            recent = job.posted_at is None or job.posted_at >= oldest
            if recent and in_target_area(country):
                jobs.setdefault(job.ats_job_id, job)
        dates = [job.posted_at for job, _ in batch if job.posted_at]
        if not batch or (dates and max(dates) < oldest):
            break
    return list(jobs.values())


def fetch_description(job_url: str) -> str:
    """Download one job's description: the labelled fields of its page
    (country, city, domain, description, profile...)."""
    pause()
    page = get_text(job_url)
    lines = []
    for field in re.findall(r'<dl class="article__content__view__field[^"]*">(.*?)</dl>', page, re.S):
        label = re.search(r"<dt[^>]*>(.*?)</dt>", field, re.S)
        value = html_to_text(re.sub(r"<dt[^>]*>.*?</dt>", "", field, flags=re.S))
        if value:
            lines.append(f"{_clean(label.group(1))}: {value}" if label else value)
    return "\n".join(lines)
