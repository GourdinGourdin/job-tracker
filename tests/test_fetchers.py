"""The fetchers for Workday, Jibe, Teamtailor, Amazon, Microsoft and the HTML
sites (Phenom, Radancy, Avature, Deel, Revolut), run through
the whole daily update. Each site's answers are small saved samples in
tests/fixtures/ (trimmed from the real sites): nothing touches the network."""

import re
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

import prefilter
from fetchers import FETCHERS, amazon, avature, base, jibe, microsoft, phenom, radancy
from models import Company

FIXTURES = Path(__file__).parent / "fixtures"


def company(ats, ats_id, name="Big Co"):
    # "startup": these tests are about reading each site, not the big-company title rules
    return Company(id=ats, name=name, category="startup", ats=ats, ats_id=ats_id,
                   careers_url="https://example.com/careers")


@pytest.fixture(autouse=True)
def broad_rules(monkeypatch):
    """The sample pages hold engineering jobs across Europe: keep them, so these
    tests stay about reading each site (the rules are tested in test_daily_run.py)."""
    monkeypatch.setattr(prefilter, "target_area", lambda location: "home")
    monkeypatch.setattr(prefilter, "ENGINEERING", re.compile(r"(?!x)x"))


@pytest.fixture
def site(monkeypatch):
    """Answer the fetchers' requests with saved samples. Call it with a function
    that picks the sample file for each request. Returns the list of requests made."""
    monkeypatch.setattr(base, "RATE_LIMIT_WAITS", [0, 0])
    monkeypatch.setattr(base, "PAUSE_SECONDS", 0)
    requests: list[httpx.Request] = []

    def serve(pick):
        def handler(request):
            requests.append(request)
            answer = pick(request)
            if isinstance(answer, httpx.Response):
                return answer
            return httpx.Response(200, content=(FIXTURES / answer).read_bytes())

        monkeypatch.setattr(base, "_client", httpx.Client(transport=httpx.MockTransport(handler)))
        return requests

    return serve


def days_ago(job):
    posted = datetime.fromisoformat(job["posted_at"])
    return (datetime.now(timezone.utc) - posted).days


# ------------------------------------------------------------------ Workday

WORKDAY_FRANCE = "2fcb99c455831013ea52aa2df70e324e"
WORKDAY_GERMANY = "2fcb99c455831013ea52adc65f5d3254"


def workday_large_site(request):
    if request.method == "GET":
        return "workday_job_detail.json"
    body = json.loads(request.content)
    country = body["appliedFacets"].get("locationHierarchy1", [None])[0]
    pages = {None: "workday_large_first_page.json", WORKDAY_FRANCE: "workday_large_france.json",
             WORKDAY_GERMANY: "workday_large_germany.json"}
    if country in pages:
        return pages[country]
    return httpx.Response(200, json={"total": 0, "jobPostings": []})  # US student searches: nothing


def test_workday_large_site_is_read_one_european_country_at_a_time(daily_run, site):
    requests = site(workday_large_site)
    result = daily_run(None, feed=FETCHERS["workday"],
                       company=company("workday", "nvidia/wd5/NVIDIAExternalCareerSite", "NVIDIA"))

    searched = [json.loads(r.content) for r in requests if r.method == "POST"]
    # One look at the whole site, then every job in France and Germany (not India, Israel)...
    assert [s["appliedFacets"] for s in searched[:3]] == [
        {}, {"locationHierarchy1": [WORKDAY_FRANCE]}, {"locationHierarchy1": [WORKDAY_GERMANY]}]
    assert all(s["searchText"] == "" for s in searched[:3])
    # ...and in the US only the student searches.
    us = searched[3:]
    assert [s["searchText"] for s in us] == base.STUDENT_SEARCHES
    assert len({str(s["appliedFacets"]) for s in us}) == 1
    assert result.stats["jobs_seen"] == 3

    architect = result.job("Solutions Architect, AI Factories")
    assert architect["location"] == "France, Courbevoie"
    assert architect["ats_job_id"] == "JR2029001"
    assert architect["url"] == ("https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite"
                                "/job/France-Courbevoie/Solutions-Architect--AI-Factories_JR2029001")
    assert days_ago(architect) == 3  # "Posted 3 Days Ago"

    # "2 Locations" becomes the European countries the job was found in.
    intern = result.job("Deep Learning Intern - 2027")
    assert intern["location"] == "France / Germany (+ other locations)"
    assert days_ago(intern) == 0  # "Posted Today"

    # "Posted 30+ Days Ago" counts as over a month old.
    assert result.job("Developer Relations Manager")["filtered_reason"] == "posted over a month ago"


def test_workday_description_is_downloaded_only_for_jobs_that_pass_the_filter(daily_run, site):
    requests = site(workday_large_site)
    result = daily_run(None, feed=FETCHERS["workday"],
                       company=company("workday", "nvidia/wd5/NVIDIAExternalCareerSite", "NVIDIA"))

    details = [str(r.url) for r in requests if r.method == "GET"]
    assert len(details) == 2  # the two kept jobs, not the 30+ days old one
    assert ("https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite"
            "/job/France-Courbevoie/Deep-Learning-Intern---2027_JR2030001") in details
    intern = result.job("Deep Learning Intern - 2027")
    assert intern["description"].startswith("What you'll be doing:\n- Train and deploy deep learning models.")
    assert intern["fit_score"] is not None
    assert result.job("Developer Relations Manager")["description"] == ""


def test_workday_small_site_is_read_in_full_page_by_page(daily_run, site):
    def pick(request):
        return "workday_small_page1.json" if json.loads(request.content)["offset"] == 0 else "workday_small_page2.json"

    requests = site(pick)
    result = daily_run(None, feed=FETCHERS["workday"],
                       company=company("workday", "ardian/wd103/ArdianCareers", "Ardian"))

    searches = [json.loads(r.content) for r in requests if r.method == "POST"]
    assert [s["offset"] for s in searches] == [0, 20]
    assert all(s["appliedFacets"] == {} for s in searches)  # 21 jobs: no need to filter by country
    assert result.stats["jobs_seen"] == 21
    assert result.job("Legal-Structuration Stage - Juillet 2027 I Paris (H/F)")["location"] == "Paris"
    assert result.job("Investor Relations Analyst")["filtered_reason"] == "posted over a month ago"


# --------------------------------------------------------------------- Jibe

def test_jibe_reads_every_page_with_descriptions(daily_run, site, monkeypatch):
    monkeypatch.setattr(jibe, "PAGE_SIZE", 3)  # the samples have 3 jobs, then 1
    requests = site(lambda request: f"jibe_page{request.url.params['page']}.json")
    result = daily_run(None, feed=FETCHERS["jibe"], company=company("jibe", "careers.axa.com", "AXA"))

    assert [r.url.params["page"] for r in requests] == ["1", "2"]
    assert result.stats["jobs_seen"] == 4
    intern = result.job("Data Scientist Intern (F/H)")
    assert intern["location"] == "Nanterre, France"
    assert intern["url"] == "https://careers.axa.com/jobs/40001?lang=fr-fr"
    assert intern["posted_at"].startswith("2026-12-01T09:00")
    assert intern["description"]
    graduate = result.job("Graduate Programme - Digital Energy")
    assert graduate["posted_at"].startswith("2026-12-01")  # written as "December 1, 2026"
    assert graduate["remote"] == "hybrid"
    assert graduate["description"] == "Join our graduate programme in Rueil."


# --------------------------------------------------------------- Teamtailor

def test_teamtailor_rss_feed(daily_run, site):
    requests = site(lambda request: "teamtailor_jobs.rss")
    result = daily_run(None, feed=FETCHERS["teamtailor"],
                       company=company("teamtailor", "career.spendesk.com", "Spendesk"))

    assert str(requests[0].url) == "https://career.spendesk.com/jobs.rss"
    job = result.job("Account Executive Iberia")
    assert job["ats_job_id"] == "7168043"
    assert job["location"] == "Barcelona, Spain"
    assert job["remote"] == "hybrid"
    assert job["department"] == "Commercial · Sales Southern Europe"
    assert job["description"] == "Sell Spendesk to finance teams in Spain and Portugal."
    assert job["posted_at"].startswith("2026-02-04T09:32:04")
    assert result.job("Account Executive DACH")["remote"] == "onsite"


# ------------------------------------------------------------------- Amazon

def test_amazon_reads_europe_and_only_student_searches_in_the_us_canada_australia(daily_run, site):
    requests = site(lambda request: "amazon_search.json")
    result = daily_run(None, feed=FETCHERS["amazon"], company=company("amazon", "amazon.jobs", "Amazon"))

    assert len(requests) == 1 + len(base.STUDENT_SEARCHES)  # 2 jobs: one page per search
    countries = requests[0].url.params.get_list("normalized_country_code[]")
    assert countries == amazon.EUROPE and "base_query" not in requests[0].url.params
    for request, words in zip(requests[1:], base.STUDENT_SEARCHES):
        assert request.url.params.get_list("normalized_country_code[]") == ["USA", "CAN", "AUS"]
        assert request.url.params["base_query"] == words
    assert result.stats["jobs_seen"] == 2  # the same jobs found again count once
    job = result.job("Solutions Architect, AWS Startups")
    assert job["location"] == "FR, Paris"
    assert job["url"] == "https://www.amazon.jobs/en/jobs/10610001/solutions-architect-aws-startups"
    assert job["posted_at"].startswith("2026-11-30")
    assert job["description"].startswith("Help French startups build on AWS.\nYou will work with founders.")


# ------------------------------------------------------------------ Workable

class Concurrency:
    """Counts how many requests a fake site is answering at the same time."""

    def __init__(self):
        self.now, self.most, self.lock = 0, 0, threading.Lock()

    def __enter__(self):
        with self.lock:
            self.now += 1
            self.most = max(self.most, self.now)
            return self.now

    def __exit__(self, *exc):
        with self.lock:
            self.now -= 1


def test_workable_boards_are_asked_one_at_a_time(daily_run, site):
    """Workable answers "429 Too Many Requests" when a second board is asked while
    one is still loading (Hugging Face, Giskard and Exotec failed that way)."""
    workable = Concurrency()

    def pick(request):
        with workable as busy:
            if busy > 1:
                return httpx.Response(429, text="Too Many Requests")
            time.sleep(0.05)
            account = request.url.path.rsplit("/", 1)[-1]
            return httpx.Response(200, json={"jobs": [{
                "shortcode": f"{account}-1", "title": f"Strategy Intern {account}", "city": "Paris",
                "country": "France", "url": f"https://apply.workable.com/{account}/j/1/",
                "published_on": datetime.now(timezone.utc).date().isoformat()}]})

    site(pick)
    boards = [company("workable", account, name).model_copy(update={"id": account})
              for account, name in [("huggingface", "Hugging Face"), ("giskard", "Giskard"), ("exotec", "Exotec")]]
    result = daily_run(None, feed=FETCHERS["workable"], companies=boards)

    assert result.stats["companies_ok"] == 3
    assert workable.most == 1


# ---------------------------------------------------------------- Microsoft

def test_microsoft_searches_each_country_and_retries_when_rate_limited(daily_run, site, monkeypatch):
    monkeypatch.setattr(microsoft, "EUROPE", ["France", "Germany"])
    monkeypatch.setattr(microsoft, "ABROAD", [])  # student searches: tested with Amazon and Workday
    monkeypatch.setattr(prefilter, "MAX_AGE_DAYS", 100_000)  # the sample's dates are fixed
    rate_limited = []

    def pick(request):
        if request.url.path.endswith("/position_details"):
            return "microsoft_job_detail.json"
        country = request.url.params["location"]
        if country == "Germany" and not rate_limited:
            rate_limited.append(True)
            return httpx.Response(429, text="Please try again later")
        return f"microsoft_{country.lower()}.json"

    requests = site(pick)
    result = daily_run(None, feed=FETCHERS["microsoft"],
                       company=company("microsoft", "microsoft.com", "Microsoft"))

    searches = [r.url.params["location"] for r in requests if r.url.path.endswith("/search")]
    assert sorted(searches) == ["France", "Germany", "Germany"]  # Germany asked again after the 429
    assert result.stats["companies_ok"] == 1
    assert result.stats["jobs_seen"] == 2  # the job listed in both countries counts once

    architect = result.job("Cloud Solution Architect - AI Apps")
    assert architect["location"] == "France, Paris, Paris / Germany, Munich, Bavaria"
    assert architect["remote"] == "hybrid"
    assert architect["url"] == "https://apply.careers.microsoft.com/careers/job/1970393557099001"
    assert architect["posted_at"] == datetime.fromtimestamp(1795000000, tz=timezone.utc).isoformat()
    # The description is downloaded at scoring time, as for Workday.
    assert architect["description"].startswith("Overview\nHelp customers build AI apps on Azure.")


def test_microsoft_reads_a_few_countries_at_a_time_without_pausing(daily_run, site, monkeypatch):
    """Microsoft used to pause 2 seconds before every page, one country after the
    other: about 6 minutes. It now reads 4 countries at a time and only waits
    when the site answers 429 (tested above)."""
    monkeypatch.setattr(microsoft, "EUROPE", ["France", "Germany", "Spain", "Italy", "Ireland", "Belgium"])
    monkeypatch.setattr(microsoft, "ABROAD", [])
    monkeypatch.setattr(prefilter, "MAX_AGE_DAYS", 100_000)
    searches = Concurrency()

    def pick(request):
        if request.url.path.endswith("/position_details"):
            return "microsoft_job_detail.json"
        with searches:
            time.sleep(0.05)
        country = request.url.params["location"]
        if country in ("France", "Germany"):
            return f"microsoft_{country.lower()}.json"
        return httpx.Response(200, json={"status": 200, "data": {"positions": [], "count": 0}})

    site(pick)
    started = time.monotonic()
    result = daily_run(None, feed=FETCHERS["microsoft"], company=company("microsoft", "microsoft.com", "Microsoft"))

    assert result.stats["jobs_seen"] == 2
    assert 1 < searches.most <= 4
    assert time.monotonic() - started < 2  # with a 2-second pause per page: over 12 seconds


# ------------------------------------------------------------------- Phenom

def test_phenom_asks_for_european_countries_and_the_chosen_company(daily_run, site, monkeypatch):
    monkeypatch.setattr(phenom, "PAGE_SIZE", 2)  # the samples have 2 jobs, then 1
    monkeypatch.setattr(prefilter, "MAX_AGE_DAYS", 100_000)  # the sample's dates are fixed

    def pick(request):
        if request.url.path.endswith("/search-results"):
            return "phenom_search_page.html"
        if request.url.path.startswith("/global/en/job/"):
            return "phenom_job.html"
        return f"phenom_widgets_page{json.loads(request.content)['from'] // 2 + 1}.json"

    requests = site(pick)
    result = daily_run(None, feed=FETCHERS["phenom"],
                       company=company("phenom", "careers.bcg.com/global/en?company=BCG X", "BCG X"))

    assert str(requests[0].url) == "https://careers.bcg.com/global/en/search-results"
    searches = [json.loads(r.content) for r in requests if r.method == "POST"]
    assert [s["from"] for s in searches] == [0, 2]
    # Only the European countries (and the US, Canada, Australia) listed on the page, and only BCG X.
    assert searches[0]["selected_fields"] == {"company": ["BCG X"], "country": ["France", "Germany", "United States"]}
    assert searches[0]["lang"] == "en_global" and searches[0]["pageId"] == "page15"
    assert result.stats["jobs_seen"] == 3

    intern = result.job("Forward Deployed AI Scientist, Internship, France - BCG X")
    assert intern["location"] == "Paris, France"
    assert intern["employment_type"] == "Internship"
    assert intern["url"] == ("https://careers.bcg.com/global/en/job/59330/"
                             "Forward-Deployed-AI-Scientist-Internship-France-BCG-X")
    assert intern["posted_at"].startswith("2026-12-01")
    # The description comes from the job's page, at scoring time.
    assert intern["description"] == "Who We Are\n- Build AI solutions with clients."
    lead = result.job("Lead Forward Deployed AI Engineer - BCG X")
    assert lead["location"] == "Paris, France / Berlin, Germany"
    assert lead["remote"] == "hybrid"


# ------------------------------------------------------------------ Radancy

def test_radancy_reads_the_country_filter_then_european_jobs_page_by_page(daily_run, site):
    def pick(request):
        if "SearchFiltersModuleName" in request.url.params:
            return "radancy_filters.json"
        if "/job/" in request.url.path:
            return httpx.Response(200, text='<script type="application/ld+json">{"@type": "JobPosting", '
                                            '"description": "Analyse sales data."}</script>')
        return f"radancy_page{request.url.params['CurrentPage']}.json"

    requests = site(pick)
    result = daily_run(None, feed=FETCHERS["radancy"], company=company("radancy", "jobs.vinci.com/en", "Vinci"))

    searches = [r.url.params for r in requests if r.url.path == "/en/search-jobs/results"]
    assert len(searches) == 3  # the filters, then pages 1 and 2
    countries = [v for k, v in searches[1].multi_items() if k.endswith("].ID")]
    assert countries == ["3017382", "2921044", "6252001"]  # France, Germany and the US, not Japan
    assert searches[1]["RecordsPerPage"] == str(radancy.PAGE_SIZE)
    assert [s["CurrentPage"] for s in searches[1:]] == ["1", "2"]
    assert result.stats["jobs_seen"] == 3

    intern = result.job("Data Analyst Intern (H/F)")
    assert intern["ats_job_id"] == "47186299520"
    assert intern["location"] == "Paris, Île-de-France Region, France"
    assert intern["department"] == "Digital / It"
    assert intern["url"] == "https://jobs.vinci.com/en/job/paris/data-analyst-intern/1440/47186299520"
    assert intern["description"] == "Analyse sales data."
    assert result.job("AI Product Owner")["location"] == "Clichy, Île-de-France Region, France"


def test_radancy_with_title_keywords_saves_only_matching_jobs(daily_run, site):
    def pick(request):
        if "SearchFiltersModuleName" in request.url.params:
            return "radancy_filters.json"
        if "/job/" in request.url.path:
            return httpx.Response(200, text="<html></html>")
        return f"radancy_page{request.url.params['CurrentPage']}.json"

    site(pick)
    vinci = company("radancy", "jobs.vinci.com/en", "Vinci").model_copy(update={"title_keywords": ["data", "IA"]})
    result = daily_run(None, feed=FETCHERS["radancy"], company=vinci)

    assert result.stats["jobs_seen"] == 3
    assert result.stats["jobs_new"] == 1
    assert result.job("Data Analyst Intern (H/F)")["closed"] == 0
    with pytest.raises(AssertionError):
        result.job("Projektleiter (w/m/d)")  # a construction job: never saved


# ------------------------------------------------------------------ Avature

def test_avature_keeps_european_jobs_and_stops_at_old_ones(daily_run, site, monkeypatch):
    monkeypatch.setattr(prefilter, "MAX_AGE_DAYS", 100_000)  # the sample's dates are fixed
    # Jobs from November 2026 count as recent; the 2023 job on page 2 ends the reading.
    days = (datetime.now(timezone.utc) - datetime(2026, 11, 1, tzinfo=timezone.utc)).days
    monkeypatch.setattr(avature, "MAX_AGE_DAYS", days + 30)

    def pick(request):
        if "/JobDetail/" in request.url.path:
            return "avature_job.html"
        return "avature_page1.html" if request.url.params["jobOffset"] == "0" else "avature_page2.html"

    requests = site(pick)
    result = daily_run(None, feed=FETCHERS["avature"],
                       company=company("avature", "jobs.totalenergies.com/en_US/careers", "TotalEnergies"))

    offsets = [r.url.params["jobOffset"] for r in requests if r.url.path.endswith("/SearchJobs")]
    assert offsets == ["0", "20"]  # page 2 holds only old jobs: no page 3
    assert result.stats["jobs_seen"] == 2  # France and Hungary; not Malaysia, not the 2023 job

    intern = result.job("STAGE - Data Scientist H/F")
    assert intern["ats_job_id"] == "86950"
    assert intern["location"] == "France"
    assert intern["employment_type"] == "Internship"
    assert intern["posted_at"].startswith("2026-12-02")
    assert intern["description"] == ("Country: France\nCity: PALAISEAU\n"
                                     "Activities\nBuild forecasting models for flexible assets.")
    # A link without the title in it still gives the job's number.
    assert result.job("Deputy Chief Accountant")["ats_job_id"] == "86372"


# --------------------------------------------------------------------- Deel

def test_deel_reads_the_jobs_written_in_the_board_page(daily_run, site, monkeypatch):
    monkeypatch.setattr(prefilter, "MAX_AGE_DAYS", 100_000)  # the sample's dates are fixed

    def pick(request):
        if "/job-details/" in request.url.path:
            return httpx.Response(200, text='<script type="application/ld+json">{"@type": "JobPosting", '
                                            '"description": "About Zama. Work on FHE."}</script>')
        return "deel_board.html"

    requests = site(pick)
    result = daily_run(None, feed=FETCHERS["deel"], company=company("deel", "zama", "Zama"))

    assert str(requests[0].url) == "https://jobs.deel.com/zama"
    assert result.stats["jobs_seen"] == 2  # the job's tag (it also has an id and jobId) is not a job
    intern = result.job("Applied Cryptography Intern")
    assert intern["location"] == "Paris, France"
    assert intern["remote"] == "hybrid"
    assert intern["department"] == "Research"
    assert intern["url"] == "https://jobs.deel.com/zama/job-details/01d1bb2a-7105-4c1f-82fb-ba6b8950223b/overview"
    assert intern["posted_at"].startswith("2026-11-20")
    assert intern["description"] == "About Zama. Work on FHE."
    siem = result.job("SIEM Detection Engineer (Remote)")
    assert siem["employment_type"] == "Contract, Full-time"
    assert siem["department"] == "Security"


# ------------------------------------------------------------------ Revolut

def test_revolut_keeps_positions_with_a_european_location(daily_run, site):
    requests = site(lambda request: "revolut_careers.html" if request.url.path == "/careers/"
                    else "revolut_position.html")
    result = daily_run(None, feed=FETCHERS["revolut"], company=company("revolut", "revolut.com", "Revolut"))

    assert str(requests[0].url) == "https://www.revolut.com/careers/"
    assert result.stats["jobs_seen"] == 2  # not the Brazil-only position
    android = result.job("Software Engineer (Android)")
    assert android["location"] == "Madrid, Spain / Poland - Remote / Dubai, United Arab Emirates"
    assert android["remote"] is None  # offices and remote: depends on the place
    assert android["department"] == "Engineering"
    assert android["url"] == ("https://www.revolut.com/careers/position/"
                              "software-engineer-android-8d4b9dfa-d4b4-46a1-8e7e-f9a6d526271d/")
    analyst = result.job("Data Analyst (Credit)")
    assert analyst["remote"] == "onsite"
    assert analyst["description"] == "About Revolut\nBuild credit models."


# -------------------------------------------------------------- posted dates

@pytest.mark.parametrize("text, days", [("Posted Today", 0), ("Posted Yesterday", 1),
                                        ("Posted 3 Days Ago", 3), ("Posted 30+ Days Ago", 31)])
def test_workday_posted_text_becomes_a_date(text, days):
    from fetchers.workday import posted_date

    today = datetime(2026, 12, 3, tzinfo=timezone.utc)
    assert posted_date(text, today) == today - timedelta(days=days)


def test_a_429_waits_as_long_as_the_site_asks_within_limits():
    from fetchers.base import retry_after
    asks = lambda value: httpx.Response(429, headers={"Retry-After": value} if value else {})
    assert retry_after(asks("45"), 10) == 45
    assert retry_after(asks("2"), 10) == 10       # never shorter than our own wait
    assert retry_after(asks("3600"), 10) == 120   # never longer than 2 minutes
    assert retry_after(asks(None), 30) == 30
    assert retry_after(asks("Wed, 21 Oct 2026 07:28:00 GMT"), 30) == 30
