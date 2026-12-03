"""Deel job boards (e.g. Zama).

The company's id is its name on Deel: "zama" for https://jobs.deel.com/zama.

There is no public feed: the board's page carries its job list inside the
data the page's script reads (Next.js "flight" data, written as
self.__next_f.push([1, "..."]) pieces). We join those pieces and read each
job object from them. The description is downloaded later from the job's
page, only for jobs that pass the pre-filter.
"""

import json
import re

from models import Job

from .base import get_text, json_ld_description, normalize_workplace, parse_date, pause

BOARD = "https://jobs.deel.com"


def _page_data(page: str) -> str:
    pieces = re.findall(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', page)
    return "".join(json.loads(f'"{piece}"') for piece in pieces)


def _names(items: list | None, key: str) -> list[str]:
    return [(item.get(key) or {}).get("name") or "" for item in items or []]


def parse_board(page: str, board: str) -> list[Job]:
    data = _page_data(page)
    decoder = json.JSONDecoder()
    jobs: dict[str, Job] = {}
    for start in re.finditer(r'\{"id":"[0-9a-f-]{36}","jobId":', data):
        item, _ = decoder.raw_decode(data, start.start())
        if "title" not in item:  # a job's tag, which also has an id and a jobId
            continue
        details = item.get("job") or {}
        teams = _names(details.get("jobTeams"), "team") or _names(details.get("jobDepartments"), "department")
        jobs.setdefault(item["id"], Job(
            ats_job_id=item["id"],
            title=item["title"],
            location=" / ".join(n for n in _names(details.get("jobLocations"), "location") if n),
            remote=normalize_workplace(details.get("workArrangementEnum")),
            department=", ".join(t for t in teams if t),
            employment_type=", ".join(n for n in _names(details.get("jobEmploymentTypes"), "employmentType") if n),
            url=f"{BOARD}/{board}/job-details/{item['id']}/overview",
            posted_at=parse_date(item.get("createdAt")),
        ))
    return list(jobs.values())


def fetch(board: str) -> list[Job]:
    return parse_board(get_text(f"{BOARD}/{board}"), board)


def fetch_description(job_url: str) -> str:
    """Download one job's description, from its public page."""
    pause()
    return json_ld_description(get_text(job_url))
