"""Small helpers every fetcher uses: download JSON, clean HTML, read dates."""

import html
import time
from datetime import datetime, timezone
from html.parser import HTMLParser

import httpx

USER_AGENT = "job-tracker/0.1 (personal job search tool)"

_client = httpx.Client(timeout=30, headers={"User-Agent": USER_AGENT}, follow_redirects=True)


# Some sites (Microsoft) answer "429 Too Many Requests" when asked too fast.
# We then wait and ask again, up to len(RATE_LIMIT_WAITS) more times (seconds).
RATE_LIMIT_WAITS = [10, 30, 60]


def _request(method: str, url: str, **kwargs) -> httpx.Response:
    response = _client.request(method, url, **kwargs)
    for wait in RATE_LIMIT_WAITS:
        if response.status_code != 429:
            break
        time.sleep(wait)
        response = _client.request(method, url, **kwargs)
    response.raise_for_status()
    return response


def get_json(url: str, params: dict | None = None):
    """Download a URL and return its JSON. Raises an error if the site answers with an error."""
    return _request("GET", url, params=params).json()


def post_json(url: str, body: dict):
    """Send a JSON question to a URL (Workday's search) and return the JSON answer."""
    return _request("POST", url, json=body, headers={"Accept": "application/json"}).json()


def get_text(url: str) -> str:
    """Download a URL as text (RSS feeds)."""
    return _request("GET", url).text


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
