"""Teamtailor career sites (e.g. PayFit, Spendesk).

The company's id is its careers site, e.g. "careers.payfit.com".
Public feed: https://<site>/jobs.rss (every open job, with its description).
"""

import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

from models import Job

from .base import get_text, html_to_text

TT = "{https://teamtailor.com/locations}"  # Teamtailor's own tags in the feed
REMOTE_STATUS = {"none": "onsite", "hybrid": "hybrid", "fully": "remote", "temporary": "remote"}


def _text(element, tag: str) -> str:
    found = element.find(tag)
    return (found.text or "").strip() if found is not None and found.text else ""


def _date(text: str):
    try:
        return parsedate_to_datetime(text) if text else None
    except (TypeError, ValueError):
        return None


def fetch(site: str) -> list[Job]:
    root = ET.fromstring(get_text(f"https://{site}/jobs.rss"))
    jobs = []
    for item in root.iter("item"):
        link = _text(item, "link")
        # ".../jobs/7168043-account-executive-iberia" -> "7168043"
        number = re.search(r"/jobs/(\d+)", link)
        places = []
        for place in item.iter(f"{TT}location"):
            parts = [_text(place, f"{TT}city"), _text(place, f"{TT}country")]
            places.append(", ".join(p for p in parts if p) or _text(place, f"{TT}name"))
        department = [_text(item, f"{TT}department"), _text(item, f"{TT}role")]
        jobs.append(
            Job(
                ats_job_id=number.group(1) if number else _text(item, "guid"),
                title=_text(item, "title"),
                location=" / ".join(p for p in places if p),
                remote=REMOTE_STATUS.get(_text(item, "remoteStatus").lower()),
                department=" · ".join(d for d in department if d),
                url=link,
                description=html_to_text(_text(item, "description")),
                posted_at=_date(_text(item, "pubDate")),
            )
        )
    return jobs
