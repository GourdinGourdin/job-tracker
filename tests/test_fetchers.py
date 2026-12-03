"""The fetchers for Workday, Jibe, Teamtailor, Amazon and Microsoft, run through
the whole daily update. Each site's answers are small saved samples in
tests/fixtures/ (trimmed from the real sites): nothing touches the network."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

import prefilter
from fetchers import FETCHERS, amazon, base, jibe, microsoft
from models import Company

FIXTURES = Path(__file__).parent / "fixtures"


def company(ats, ats_id, name="Big Co"):
    return Company(id=ats, name=name, category="bigtech", ats=ats, ats_id=ats_id,
                   careers_url="https://example.com/careers")


@pytest.fixture
def site(monkeypatch):
    """Answer the fetchers' requests with saved samples. Call it with a function
    that picks the sample file for each request. Returns the list of requests made."""
    monkeypatch.setattr(base, "RATE_LIMIT_WAITS", [0, 0])
    monkeypatch.setattr(microsoft, "SECONDS_BETWEEN_PAGES", 0)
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
    return {None: "workday_large_first_page.json", WORKDAY_FRANCE: "workday_large_france.json",
            WORKDAY_GERMANY: "workday_large_germany.json"}[country]


def test_workday_large_site_is_read_one_european_country_at_a_time(daily_run, site):
    requests = site(workday_large_site)
    result = daily_run(None, feed=FETCHERS["workday"],
                       company=company("workday", "nvidia/wd5/NVIDIAExternalCareerSite", "NVIDIA"))

    searched = [json.loads(r.content)["appliedFacets"] for r in requests if r.method == "POST"]
    # One look at the whole site, then France and Germany only (not the US, India, Israel).
    assert searched == [{}, {"locationHierarchy1": [WORKDAY_FRANCE]}, {"locationHierarchy1": [WORKDAY_GERMANY]}]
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

def test_amazon_asks_for_european_countries_only(daily_run, site):
    requests = site(lambda request: "amazon_search.json")
    result = daily_run(None, feed=FETCHERS["amazon"], company=company("amazon", "amazon.jobs", "Amazon"))

    assert len(requests) == 1  # 2 jobs: one page
    countries = requests[0].url.params.get_list("normalized_country_code[]")
    assert "FRA" in countries and "GBR" in countries and "USA" not in countries
    assert countries == amazon.EUROPE
    job = result.job("Solutions Architect, AWS Startups")
    assert job["location"] == "FR, Paris"
    assert job["url"] == "https://www.amazon.jobs/en/jobs/10610001/solutions-architect-aws-startups"
    assert job["posted_at"].startswith("2026-11-30")
    assert job["description"].startswith("Help French startups build on AWS.\nYou will work with founders.")


# ---------------------------------------------------------------- Microsoft

def test_microsoft_searches_each_country_and_retries_when_rate_limited(daily_run, site, monkeypatch):
    monkeypatch.setattr(microsoft, "EUROPE", ["France", "Germany"])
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
    assert searches == ["France", "Germany", "Germany"]  # Germany asked again after the 429
    assert result.stats["companies_ok"] == 1
    assert result.stats["jobs_seen"] == 2  # the job listed in both countries counts once

    architect = result.job("Cloud Solution Architect - AI Apps")
    assert architect["location"] == "France, Paris, Paris / Germany, Munich, Bavaria"
    assert architect["remote"] == "hybrid"
    assert architect["url"] == "https://apply.careers.microsoft.com/careers/job/1970393557099001"
    assert architect["posted_at"] == datetime.fromtimestamp(1795000000, tz=timezone.utc).isoformat()
    # The description is downloaded at scoring time, as for Workday.
    assert architect["description"].startswith("Overview\nHelp customers build AI apps on Azure.")


# -------------------------------------------------------------- posted dates

@pytest.mark.parametrize("text, days", [("Posted Today", 0), ("Posted Yesterday", 1),
                                        ("Posted 3 Days Ago", 3), ("Posted 30+ Days Ago", 31)])
def test_workday_posted_text_becomes_a_date(text, days):
    from fetchers.workday import posted_date

    today = datetime(2026, 12, 3, tzinfo=timezone.utc)
    assert posted_date(text, today) == today - timedelta(days=days)
