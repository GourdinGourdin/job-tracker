"""Small helpers every fetcher uses: download JSON, clean HTML, read dates."""

import html
import json
import re
import threading
import time
from datetime import datetime, timezone
from html.parser import HTMLParser

import httpx

from locations import parse_location

USER_AGENT = "job-tracker/0.1 (personal job search tool)"

_client = httpx.Client(timeout=30, headers={"User-Agent": USER_AGENT}, follow_redirects=True)


# Some sites (Microsoft, Workable) answer "429 Too Many Requests" when asked too fast.
# We then wait and ask again, up to len(RATE_LIMIT_WAITS) more times (seconds).
RATE_LIMIT_WAITS = [10, 30, 60]

# Many companies are read at the same time, but each site gets at most this many
# requests at once (several companies can share one site, e.g. Greenhouse).
SITE_LIMIT = 4
SITE_LIMITS = {
    "apply.workable.com": 1,  # answers 429 as soon as a second board is asked
}
_site_slots: dict[str, threading.Semaphore] = {}
_site_slots_lock = threading.Lock()


def _slots(url: str) -> threading.Semaphore:
    host = httpx.URL(url).host
    with _site_slots_lock:
        if host not in _site_slots:
            _site_slots[host] = threading.Semaphore(SITE_LIMITS.get(host, SITE_LIMIT))
        return _site_slots[host]


MAX_RETRY_AFTER = 120  # seconds: a site asking for longer is tried again at the next round


def retry_after(response: httpx.Response, default: float) -> float:
    """The wait a 429 asks for ("Retry-After: 20"), else our own; never more than MAX_RETRY_AFTER."""
    try:
        asked = float(response.headers.get("Retry-After", ""))
    except ValueError:
        return default
    return min(max(asked, default), MAX_RETRY_AFTER)


def _request(method: str, url: str, **kwargs) -> httpx.Response:
    # The slot is kept while waiting after a 429: the site is asked less until it recovers.
    with _slots(url):
        response = _client.request(method, url, **kwargs)
        for wait in RATE_LIMIT_WAITS:
            if response.status_code != 429:
                break
            time.sleep(retry_after(response, wait))
            response = _client.request(method, url, **kwargs)
    response.raise_for_status()
    return response


def get_json(url: str, params: dict | None = None):
    """Download a URL and return its JSON. Raises an error if the site answers with an error."""
    return _request("GET", url, params=params).json()


def post_json(url: str, body: dict):
    """Send a JSON question to a URL (Workday's search) and return the JSON answer."""
    return _request("POST", url, json=body, headers={"Accept": "application/json"}).json()


def get_text(url: str, params=None) -> str:
    """Download a URL as text (RSS feeds, HTML pages)."""
    return _request("GET", url, params=params).text


# Sites read page by page as HTML get a short pause between requests, to stay polite.
PAUSE_SECONDS = 1


def pause() -> None:
    time.sleep(PAUSE_SECONDS)


def in_europe(place: str | None) -> bool:
    """True if this place name ('France', 'Paris, France', 'MOLDOVA') is in Europe."""
    return any(p.continent == "EU" for p in parse_location(place))


# Outside Europe, only these countries are read (decision 2026-12-08), and only their
# entry programmes count (see prefilter.target_area).
ABROAD_COUNTRIES = {"US", "CA", "AU"}
# On huge sites (Amazon, Microsoft, Workday), these countries are searched with these
# words only, instead of reading thousands of jobs.
STUDENT_SEARCHES = ["intern", "graduate", "new grad", "university", "early career"]


def in_target_area(place: str | None) -> bool:
    """Europe, or the United States, Canada or Australia."""
    return any(p.continent == "EU" or p.country in ABROAD_COUNTRIES for p in parse_location(place))


def is_abroad_country(place: str | None) -> bool:
    return any(p.country in ABROAD_COUNTRIES for p in parse_location(place))


def json_ld_description(page: str) -> str:
    """The description of a job page's 'JobPosting' block: the standard
    (schema.org) summary many careers sites add for search engines."""
    for block in re.findall(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', page, re.S):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                return html_to_text(item.get("description"))
    return ""


def next_data(page: str) -> dict:
    """The data a Next.js site puts in its page (<script id="__NEXT_DATA__">)."""
    found = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    return json.loads(found.group(1)) if found else {}


class _TextExtractor(HTMLParser):
    """Turns HTML into readable plain text, keeping line breaks between blocks."""

    BLOCK_TAGS = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr"}

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self.BLOCK_TAGS:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_data(self, data):
        self.parts.append(data)


def html_to_text(raw: str | None) -> str:
    if not raw:
        return ""
    parser = _TextExtractor()
    parser.feed(html.unescape(raw))
    lines = [" ".join(line.split()) for line in "".join(parser.parts).splitlines()]
    lines = [line for line in lines if line]
    # <li><p>text</p></li> gives "-" on one line and the text on the next: join them.
    out = []
    for line in lines:
        if out and out[-1] == "-":
            out[-1] = "- " + line
        else:
            out.append(line)
    return "\n".join(out)


def parse_date(value) -> datetime | None:
    """Accepts ISO text ('2026-07-10T17:15:03Z'), milliseconds since 1970 (Lever)
    or a written date ('December 3, 2026': Amazon, Schneider Electric)."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        pass
    try:
        written = datetime.strptime(" ".join(str(value).split()), "%B %d, %Y")
        return written.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def normalize_workplace(value: str | None) -> str | None:
    """Map each site's wording ('OnSite', 'on-site', 'hybrid'...) to onsite/hybrid/remote."""
    if not value:
        return None
    v = value.lower().replace("-", "").replace("_", "").replace(" ", "")
    if "remote" in v:
        return "remote"
    if "hybrid" in v:
        return "hybrid"
    if "onsite" in v or "office" in v:
        return "onsite"
    return None
