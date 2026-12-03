"""Add a job yourself, from a link (Triage → "Add a job").

You paste a job link, and optionally its description. Then:
  1. the page is read, only now that you asked, and only if it is public.
     LinkedIn and JobTeaser are never read (they need a login and forbid it):
     you paste the description instead. Nothing ever logs in anywhere.
  2. the title and company come from the page (its JobPosting data, its
     og: tags or its <title>), unless you typed them.
  3. the job goes under a company you already watch when the link is on its
     website or its job system, or else under a company named after the page's
     company ("Imported" when no name is known). Those are never fetched.
  4. the usual pre-filter rules apply, then the job is scored straight away.

An added job's id is "link:" + a fingerprint of its link, so adding the same
link twice gives one job, and the daily update never closes it for being
missing from a company's feed (see db.save_fetched_jobs).
"""

import hashlib
import json
import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

import db
import scoring
from fetchers.base import USER_AGENT, html_to_text, parse_date
from models import Company, Job
from prefilter import filter_reason

LINK_PREFIX = "link:"  # db.save_fetched_jobs never closes jobs whose id starts with this
# Below this many characters, the page text is a login wall or a page drawn by
# JavaScript, not a job posting.
MIN_DESCRIPTION_CHARS = 400
MAX_DESCRIPTION_CHARS = 20000

# Sites that need a login or forbid automated reading: never fetched.
NO_FETCH_SITES = ("linkedin.com", "jobteaser.com")
# Job boards and job systems: a link there says nothing about the company's
# website, so it never sets a company's domain (logo) nor matches one.
JOB_BOARDS = NO_FETCH_SITES + (
    "welcometothejungle.com", "indeed.com", "indeed.fr", "glassdoor.com", "glassdoor.fr", "hellowork.com",
    "apec.fr", "ashbyhq.com", "lever.co", "greenhouse.io", "workable.com", "myworkdayjobs.com",
    "smartrecruiters.com", "teamtailor.com", "recruitee.com", "personio.de", "personio.com",
    "jobvite.com", "icims.com", "taleo.net", "successfactors.com", "join.com", "breezy.hr",
)
# Job system links that carry the company's id first in the path, e.g.
# jobs.ashbyhq.com/<id>/..., jobs.lever.co/<id>/..., apply.workable.com/<id>/...
ATS_HOSTS = ("jobs.ashbyhq.com", "jobs.lever.co", "jobs.eu.lever.co", "boards.greenhouse.io",
             "job-boards.greenhouse.io", "job-boards.eu.greenhouse.io", "apply.workable.com")
LOGIN_WORDS = re.compile(r"login|signin|sign-in|sign_in|authwall|checkpoint|connexion", re.IGNORECASE)
TRACKING_PARAMS = re.compile(r"^(utm_.*|trk.*|ref|refid|src|source|gh_src|lever-source.*|fbclid|gclid)$", re.IGNORECASE)

STATUS_WORDS = {"saved": "saved", "applied": "applied to", "dismissed": "dismissed"}

IMPORTED = Company(id="imported", name="Imported", category="imported", ats="imported",
                   careers_url="https://example.com")


@dataclass
class Page:
    """What a job page says about itself."""
    title: str = ""
    company: str = ""
    description: str = ""
    location: str = ""
    employment_type: str = ""
    posted_at: str | None = None


@dataclass
class AddResult:
    """`needs` is set when nothing was saved: "description" or "title".
    Otherwise `key` is the job, `message` says what happened, and `in_triage`
    whether it is waiting in Triage (scored, and kept by every rule)."""
    message: str
    needs: str | None = None
    key: str | None = None
    fit_score: int | None = None
    in_triage: bool = False


# ------------------------------------------------------------------- links

def clean_url(url: str) -> str:
    """The same link written two ways gives the same text: no tracking
    parameters, no #fragment, no trailing slash, lower-case host."""
    parts = urlsplit(url.strip())
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not TRACKING_PARAMS.match(k)]
    host = parts.netloc.lower()
    if _site(host, ("linkedin.com",)):
        query = [(k, v) for k, v in query if k == "currentJobId"]  # the rest is search context
    return urlunsplit((parts.scheme.lower() or "https", host, parts.path.rstrip("/") or "/", urlencode(query), ""))


def link_id(url: str) -> str:
    return LINK_PREFIX + hashlib.sha1(clean_url(url).encode()).hexdigest()[:16]


def _host(url: str) -> str:
    host = urlsplit(url).hostname or ""
    return host.lower().removeprefix("www.")


def _site(host: str, sites) -> bool:
    """Is `host` one of `sites`, or a part of one (careers.mistral.ai is mistral.ai)?"""
    host = host.split(":")[0].removeprefix("www.")
    return any(host == s or host.endswith("." + s) for s in sites)


# -------------------------------------------------------------- the page

def fetch_page(url: str) -> tuple[int, str, str]:
    """Download one page, without logging in. Returns (HTTP status, final URL
    after redirects, HTML). Tests replace this."""
    with httpx.Client(timeout=20, follow_redirects=True,
                      headers={"User-Agent": USER_AGENT, "Accept-Language": "en,fr;q=0.8"}) as client:
        response = client.get(url)
        return response.status_code, str(response.url), response.text


def _json_ld_postings(raw: str):
    for block in re.findall(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', raw, re.S | re.I):
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        stack = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, dict):
                kind = item.get("@type")
                if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
                    yield item
                stack.extend(v for v in item.values() if isinstance(v, (list, dict)))


def _meta(raw: str, name: str) -> str:
    for tag in re.findall(r"<meta\b[^>]*>", raw, re.I):
        if re.search(rf'(property|name|itemprop)\s*=\s*["\']{re.escape(name)}["\']', tag, re.I):
            found = re.search(r'content\s*=\s*"([^"]*)"|content\s*=\s*\'([^\']*)\'', tag, re.I)
            if found:
                return html_to_text(found.group(1) or found.group(2) or "").strip()
    return ""


def _place(posting: dict) -> str:
    places = posting.get("jobLocation") or []
    places = places if isinstance(places, list) else [places]
    labels = []
    for place in places:
        address = place.get("address") if isinstance(place, dict) else None
        if isinstance(address, dict):
            country = address.get("addressCountry")
            country = country.get("name") if isinstance(country, dict) else country
            label = ", ".join(str(p) for p in (address.get("addressLocality"), country) if p)
            if label and label not in labels:
                labels.append(label)
    if not labels and posting.get("jobLocationType") == "TELECOMMUTE":
        return "Remote"
    return "; ".join(labels)


def _body_text(raw: str) -> str:
    """The visible text of the page, without scripts, styles, menus and footers."""
    raw = re.sub(r"<(script|style|noscript|svg|head|nav|header|footer|template)\b.*?</\1\s*>", " ", raw,
                 flags=re.S | re.I)
    raw = re.sub(r"<!--.*?-->", " ", raw, flags=re.S)
    return html_to_text(raw)


def _split_title(title: str, company: str) -> tuple[str, str]:
    """'Data Analyst - Doctolib', 'Data Analyst | Doctolib', 'Data Analyst at Doctolib'
    -> ('Data Analyst', 'Doctolib'). The company named by the page wins."""
    if company:
        for sep in (" - ", " | ", " – ", " — ", " at ", " chez "):
            if title.lower().endswith((sep + company).lower()):
                return title[: -len(sep + company)].strip(), company
        return title, company
    found = re.match(r"^(.{3,}?)\s+(?:[-|–—]|at|chez)\s+([^-|–—]{2,60})$", title)
    return (found.group(1).strip(), found.group(2).strip()) if found else (title, "")


def read_page(raw: str) -> Page:
    """Title, company and description of a job page, from its JobPosting data
    (JSON-LD) when there is some, else from its og: tags, <title> and text."""
    page = Page()
    for posting in _json_ld_postings(raw):
        org = posting.get("hiringOrganization")
        page.title = html_to_text(str(posting.get("title") or "")).strip()
        page.company = (org.get("name") if isinstance(org, dict) else org) or ""
        page.description = html_to_text(str(posting.get("description") or ""))
        page.location = _place(posting)
        kind = posting.get("employmentType")
        page.employment_type = ", ".join(kind) if isinstance(kind, list) else str(kind or "")
        posted = parse_date(posting.get("datePosted"))
        page.posted_at = posted.isoformat() if posted else None
        break
    if not page.title:
        title_tag = re.search(r"<title[^>]*>(.*?)</title>", raw, re.S | re.I)
        title = _meta(raw, "og:title") or (html_to_text(title_tag.group(1)).strip() if title_tag else "")
        page.title, page.company = _split_title(" ".join(title.split()), page.company or _meta(raw, "og:site_name"))
    if not page.location:  # schema.org microdata: <meta itemprop="addressLocality" content="Lyon">
        page.location = ", ".join(p for p in (_meta(raw, "addressLocality"), _meta(raw, "addressCountry")) if p)
    if len(page.description) < MIN_DESCRIPTION_CHARS:
        page.description = max(page.description, _body_text(raw), key=len)
    return page


# ------------------------------------------------------------ the company

def find_company(url: str, name: str) -> dict | None:
    """A company you already have that this link belongs to: by the job
    system id in the link, by its website, then by its name."""
    host = _host(url)
    path = [p for p in urlsplit(url).path.split("/") if p]
    companies = [dict(c) for c in db.all_companies()]
    if host in ATS_HOSTS and path:
        for c in companies:
            if (c["ats_id"] or "").lower() == path[0].lower():
                return c
    if not _site(host, JOB_BOARDS):
        for c in companies:
            if c["domain"] and _site(host, (c["domain"].lower().removeprefix("www."),)):
                return c
    for c in companies:
        if name and c["name"].strip().lower() == name.strip().lower():
            return c
    return None


def company_for(url: str, name: str) -> dict:
    """The company to file the job under, created if it is new."""
    found = find_company(url, name)
    if found:
        return found
    if not name:
        db.add_company(IMPORTED)
        return IMPORTED.model_dump()
    host = _host(url)
    company = Company(
        id="imported-" + (re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "company"),
        name=name, category="imported", ats="imported",  # not a job system: never fetched
        careers_url=f"{urlsplit(url).scheme}://{urlsplit(url).netloc}",
        domain=None if _site(host, JOB_BOARDS) else host,
    )
    db.add_company(company)
    return company.model_dump()


# -------------------------------------------------------------- add a job

def add_job(url: str, description: str = "", title: str = "", company: str = "", log=lambda m: None) -> AddResult:
    """Read (if allowed), save, pre-filter and score one job. See the module docstring."""
    url = url.strip()
    if not re.match(r"^https?://[^/\s]+\.[^/\s]+", url):
        return AddResult("Paste the full link to the job, starting with https://", needs="link")
    db.init_db()

    existing = db.job_by_link(link_id(url), clean_url(url))
    if existing:
        key = existing["key"]
        if existing["fit_score"] is None and existing["filtered_reason"] is None:
            return _score(key, f"{existing['title']} was already in your tracker", log)
        return _result(key, f"{existing['title']} was already in your tracker")

    pasted = (description or "").strip()
    page, problem = Page(), None
    if _site(_host(url), NO_FETCH_SITES):
        problem = "This site needs a login, so the tool doesn't read it."
    else:
        log("Reading the page…")
        try:
            status, final_url, raw = fetch_page(url)
        except httpx.HTTPError as error:
            problem = f"The page could not be read ({error.__class__.__name__})."
        else:
            if status >= 400:
                problem = f"The site refused to show the page (error {status})."
            elif LOGIN_WORDS.search(urlsplit(final_url).path + "?" + urlsplit(final_url).query):
                problem = "The page asks for a login."
            else:
                page = read_page(raw)
                if len(page.description) < MIN_DESCRIPTION_CHARS:
                    problem = "The page has almost no text (it may need a login)."

    text = pasted or ("" if problem else page.description)
    if len(text) < 100 and not pasted:
        return AddResult(f"{problem or 'The page has almost no text.'} Copy the job description from the page "
                         "and paste it in the description box, then add it again.", needs="description")
    title = " ".join((title or page.title).split())
    company_name = " ".join((company or page.company).split())
    if not title:
        return AddResult("The page doesn't say the job title. Type it in the title box, then add it again.",
                         needs="title")

    owner = company_for(url, company_name)
    job = Job(ats_job_id=link_id(url), title=title, location=page.location, url=url,
              employment_type=page.employment_type, description=text[:MAX_DESCRIPTION_CHARS],
              posted_at=page.posted_at)
    reason = filter_reason(job.title, job.location, job.description, job.posted_at, starred=bool(owner["starred"]))
    key = db.save_added_job(owner["id"], job, reason)
    where = f"{title} · {owner['name']}"
    if reason:
        return _result(key, f"Added {where}, but the rules removed it: {reason}. "
                            "Find it in Explore with “Show jobs removed by the pre-filter”.")
    return _score(key, f"Added {where}", log)


def _score(key: str, done: str, log) -> AddResult:
    log("Scoring it with the AI…")
    try:
        scoring.score_job(key)
    except Exception as error:  # Ollama closed, no profile yet...: the job is saved anyway
        return _result(key, f"{done}. It could not be scored now ({error}); "
                            "it will be scored at the next update.")
    return _result(key, done)


def _result(key: str, done: str) -> AddResult:
    job = db.job_by_key(key)
    score = job["fit_score"]
    if job["hidden_reason"]:
        return AddResult(f"{done}, scored {score}, but hidden by the AI rules: {job['hidden_reason']}. "
                         "Find it in Explore with “Show jobs hidden by the AI rules”.", key=key, fit_score=score)
    in_triage = job["status"] == "new" and job["filtered_reason"] is None and not job["closed"]
    note = f", fit {score}" if score is not None else ""
    if job["filtered_reason"]:
        note += f", but the rules removed it: {job['filtered_reason']}"
    elif job["closed"]:
        note += ", but it is closed"
    elif not in_triage:
        note += f" (already {STATUS_WORDS.get(job['status'], job['status'])}, see Pipeline)"
    return AddResult(done + note + ".", key=key, fit_score=score, in_triage=in_triage)
