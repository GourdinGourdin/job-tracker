"""Small helpers every fetcher uses: download JSON, clean HTML, read dates."""

import html
from datetime import datetime, timezone
from html.parser import HTMLParser

import httpx

USER_AGENT = "job-tracker/0.1 (personal job search tool)"

_client = httpx.Client(timeout=30, headers={"User-Agent": USER_AGENT}, follow_redirects=True)


def get_json(url: str, params: dict | None = None):
    """Download a URL and return its JSON. Raises an error if the site answers with an error."""
    response = _client.get(url, params=params)
    response.raise_for_status()
    return response.json()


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
    """Accepts ISO text ('2026-07-10T17:15:03Z') or milliseconds since 1970 (Lever)."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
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
