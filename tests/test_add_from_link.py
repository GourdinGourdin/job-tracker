"""Adding a job yourself from a link (intake.py), with a fake page download
and a fake model: nothing touches the network or Ollama."""

import json

import pytest

import db
import intake
import scoring
from conftest import COMPANY, model_answer, posting

DESCRIPTION = ("You will help our clients deploy AI assistants in their teams. " * 12).strip()


def job_page(title="AI Deployment Analyst", company="Doctolib", description=DESCRIPTION, location="Paris"):
    """A public job page with JobPosting data, like most careers sites have."""
    posting_data = {"@context": "https://schema.org", "@type": "JobPosting", "title": title,
                    "hiringOrganization": {"@type": "Organization", "name": company},
                    "description": f"<p>{description}</p>",
                    "jobLocation": {"@type": "Place", "address": {"addressLocality": location, "addressCountry": "FR"}}}
    return (f"<html><head><title>{title} - {company}</title>"
            f'<script type="application/ld+json">{json.dumps(posting_data)}</script></head>'
            f"<body><nav>Menu</nav><h1>{title}</h1><p>{description}</p></body></html>")


@pytest.fixture
def add(tracker, monkeypatch):
    """add(url, ...) runs intake.add_job with fake pages (`add.pages[url] = html`
    or (status, final_url, html)) and a fake model. `add.fetched` lists the URLs read."""
    db.init_db()
    db.sync_companies([COMPANY])
    pages, fetched = {}, []

    def fake_fetch(url):
        fetched.append(url)
        page = pages.get(url, (404, url, "Not found"))
        return page if isinstance(page, tuple) else (200, url, page)

    monkeypatch.setattr(intake, "fetch_page", fake_fetch)
    monkeypatch.setattr(scoring, "call_model", lambda system, user, model=None: (model_answer(), 100))

    def run(url, **fields):
        return intake.add_job(url, **fields)

    run.pages, run.fetched = pages, fetched
    return run


def job_row(key):
    with db.connect() as conn:
        return dict(conn.execute(
            "SELECT j.*, c.name AS company FROM jobs j JOIN companies c ON c.id = j.company_id WHERE key = ?",
            (key,)).fetchone())


def job_count():
    with db.connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]


def test_a_public_page_becomes_a_scored_job(add):
    add.pages["https://careers.doctolib.fr/jobs/42"] = job_page()
    result = add("https://careers.doctolib.fr/jobs/42")
    assert result.needs is None and result.in_triage
    job = job_row(result.key)
    assert job["title"] == "AI Deployment Analyst"
    assert job["company"] == "Doctolib"
    assert job["location"] == "Paris, FR"
    assert job["description"].startswith("You will help our clients")
    assert job["fit_score"] == 80 and job["hidden_reason"] is None
    assert result.fit_score == 80


def test_a_page_without_job_data_uses_its_title_and_text(add):
    add.pages["https://example.org/jobs/strategy"] = (
        "<html><head><title>Strategy Associate | Example Co</title><script>var x = 1;</script></head>"
        f"<body><header>Home Careers</header><main><p>{DESCRIPTION}</p></main><footer>Cookies</footer></body></html>")
    job = job_row(add("https://example.org/jobs/strategy").key)
    assert (job["title"], job["company"]) == ("Strategy Associate", "Example Co")
    assert "var x" not in job["description"] and "Cookies" not in job["description"]


def test_linkedin_is_never_read_and_pasted_text_works(add):
    url = "https://www.linkedin.com/jobs/view/4012345678/?trk=public_jobs&refId=abc"
    asked = add(url)
    assert asked.needs == "description" and "paste" in asked.message
    assert add.fetched == [] and job_count() == 0

    result = add(url, description=DESCRIPTION, title="Solutions Engineer", company="Mistral AI Partner")
    job = job_row(result.key)
    assert (job["title"], job["company"]) == ("Solutions Engineer", "Mistral AI Partner")
    assert job["fit_score"] == 80 and result.in_triage
    assert add.fetched == []


def test_a_page_behind_a_login_asks_for_the_text(add):
    add.pages["https://jobs.example.net/123"] = (200, "https://jobs.example.net/login?next=123", "<p>Sign in</p>")
    assert add("https://jobs.example.net/123").needs == "description"
    add.pages["https://blocked.example.net/9"] = (403, "https://blocked.example.net/9", "Forbidden")
    assert add("https://blocked.example.net/9").needs == "description"
    assert job_count() == 0


def test_a_missing_title_must_be_typed(add):
    add.pages["https://example.org/9"] = f"<html><body><p>{DESCRIPTION}</p></body></html>"
    assert add("https://example.org/9").needs == "title"
    job = job_row(add("https://example.org/9", title="Bizops Analyst").key)
    assert (job["title"], job["company"]) == ("Bizops Analyst", "Imported")


def test_a_known_domain_goes_under_its_company(add):
    add.pages["https://careers.acme.example/jobs/7"] = job_page(company="ACME Group SAS")
    job = job_row(add("https://careers.acme.example/jobs/7").key)
    assert job["company_id"] == COMPANY.id and job["company"] == "Acme AI"


def test_a_job_system_link_goes_under_its_company(add):
    url = "https://jobs.ashbyhq.com/acme/0f3c-uuid"
    add.pages[url] = job_page(company="Acme")
    assert job_row(add(url).key)["company_id"] == COMPANY.id


def test_the_same_link_twice_gives_one_job(add):
    add.pages["https://careers.doctolib.fr/jobs/42"] = job_page()
    first = add("https://careers.doctolib.fr/jobs/42")
    second = add("https://careers.doctolib.fr/jobs/42/?utm_source=newsletter#apply")
    assert second.key == first.key and "already" in second.message
    assert job_count() == 1 and len(add.fetched) == 1


def test_the_rules_still_apply(add):
    add.pages["https://careers.doctolib.fr/jobs/1"] = job_page(title="Senior Director of Strategy")
    result = add("https://careers.doctolib.fr/jobs/1")
    job = job_row(result.key)
    assert job["filtered_reason"] == "senior title" and job["fit_score"] is None
    assert not result.in_triage and "removed" in result.message


def test_scoring_failure_still_saves_the_job(add, monkeypatch):
    def ollama_closed(system, user, model=None):
        raise scoring.SetupError("Ollama is not running.")

    monkeypatch.setattr(scoring, "call_model", ollama_closed)
    add.pages["https://careers.doctolib.fr/jobs/42"] = job_page()
    result = add("https://careers.doctolib.fr/jobs/42")
    assert result.key and "next update" in result.message
    assert job_row(result.key)["fit_score"] is None


def test_the_daily_run_never_closes_added_jobs(add, daily_run):
    add.pages["https://careers.acme.example/jobs/7"] = job_page(title="AI Deployment Analyst")
    add.pages["https://careers.doctolib.fr/jobs/42"] = job_page(title="Product Ops Analyst")
    under_acme = add("https://careers.acme.example/jobs/7").key
    imported = add("https://careers.doctolib.fr/jobs/42").key

    for _ in range(3):  # Acme's feed never lists the added job
        daily_run([posting("Chief of Staff")])
    for key in (under_acme, imported):
        job = job_row(key)
        assert job["closed"] == 0 and job["missed_runs"] == 0


def test_the_dashboard_adds_and_selects_the_job(add, daily_run):
    from streamlit.testing.v1 import AppTest
    import streamlit as st
    from test_dashboard import APP, triage_titles

    daily_run([posting("Chief of Staff")])
    add.pages["https://careers.doctolib.fr/jobs/42"] = job_page()
    st.cache_data.clear()
    app = AppTest.from_file(APP, default_timeout=30)
    app.run()
    app.text_input(key="add_url_toolbar").input("https://careers.doctolib.fr/jobs/42")
    app.button(key="add_go_toolbar").click().run()
    assert not app.exception, app.exception
    assert "AI Deployment Analyst" in triage_titles(app)
    assert any("Added AI Deployment Analyst · Doctolib, fit 80" in s.value for s in app.success)
    pane = next(m.value for m in app.markdown if 'class="dtitle"' in m.value)
    assert "AI Deployment Analyst" in pane  # selected


def test_the_dashboard_asks_for_the_text_of_a_linkedin_job(add, daily_run):
    from streamlit.testing.v1 import AppTest
    from test_dashboard import APP

    daily_run([posting("Chief of Staff")])
    app = AppTest.from_file(APP, default_timeout=30)
    app.run()
    app.text_input(key="add_url_toolbar").input("https://www.linkedin.com/jobs/view/4012345678/")
    app.button(key="add_go_toolbar").click().run()
    assert not app.exception, app.exception
    assert any("paste it in the description box" in w.value for w in app.warning)
    assert job_count() == 1


def test_a_page_with_microdata_gives_its_place(add):
    add.pages["https://example.org/jobs/lyon"] = (
        '<html><head><title>Consultant Intern - Example Co</title></head><body>'
        '<meta itemprop="addressLocality" content="Lyon"><meta itemprop="addressCountry" content="France">'
        f"<p>{DESCRIPTION}</p></body></html>")
    assert job_row(add("https://example.org/jobs/lyon").key)["location"] == "Lyon, France"
