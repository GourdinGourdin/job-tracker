"""Behaviour of the daily update: which jobs are kept or cut, how they are
scored and hidden, and the safety features (retries, backups).

Each language case below is a bug that was fixed by hand once; the test keeps
it fixed."""

import gzip
import sqlite3
import threading
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest

import db
import refilter
import run_daily
import scoring
from conftest import COMPANY, model_answer, posting


def kept(result, title):
    return result.job(title)["filtered_reason"] is None


# ------------------------------------------------------------- pre-filter

def test_recent_relevant_job_is_kept_and_scored(daily_run):
    result = daily_run([posting("AI Deployment Strategist")])
    job = result.job("AI Deployment Strategist")
    assert job["filtered_reason"] is None
    assert job["hidden_reason"] is None
    assert job["fit_score"] == 80  # 10 * (8*0.45 + 9*0.30 + 7*0.25) = 80.5, rounded to 80
    assert job["status"] == "new" and job["seen_at"] is None


def test_job_posted_over_a_month_ago_is_cut(daily_run):
    result = daily_run([posting("Solutions Engineer", days_old=45)])
    assert result.job("Solutions Engineer")["filtered_reason"] == "posted over a month ago"


def test_senior_titles_are_cut_but_chief_of_staff_is_not(daily_run):
    result = daily_run([posting("Senior Solutions Engineer"), posting("Chief of Staff")])
    assert not kept(result, "Senior Solutions Engineer")
    assert kept(result, "Chief of Staff")


def test_work_study_is_cut(daily_run):
    result = daily_run([posting("Alternance - Data Analyst")])
    assert not kept(result, "Alternance - Data Analyst")


def test_us_keeps_graduate_programmes_and_vie_is_kept_anywhere(daily_run):
    result = daily_run([
        posting("Solutions Engineer", location="New York, NY"),
        posting("VIE - Business Analyst", location="Singapore"),
        posting("Graduate Programme - Strategy", location="New York, NY"),
    ])
    assert (result.job("Solutions Engineer")["filtered_reason"]
            == "outside Paris and London: only graduate programmes and internships")
    assert kept(result, "VIE - Business Analyst")
    assert kept(result, "Graduate Programme - Strategy")


def test_us_jobs_are_kept_at_a_starred_company(daily_run):
    result = daily_run([
        posting("Solutions Engineer", location="New York, NY"),
        posting("Business Analyst", location="Singapore"),
    ], company=COMPANY.model_copy(update={"starred": True}))
    assert kept(result, "Solutions Engineer")
    assert result.job("Solutions Engineer")["fit_score"] is not None
    # Only the US gets the starred exception.
    assert result.job("Business Analyst")["filtered_reason"] == "outside the target countries"


def test_starring_a_company_restores_its_cut_us_jobs(daily_run):
    us_job = posting("Solutions Engineer", location="San Francisco, CA")
    result = daily_run([us_job])
    assert result.job("Solutions Engineer")["filtered_reason"] is not None

    db.update_company_flags(COMPANY.id, starred=True, active=True)
    assert refilter.refilter()["restored"] == 1
    assert kept(result, "Solutions Engineer")

    # The next run scores it.
    result = daily_run([us_job])
    assert result.job("Solutions Engineer")["fit_score"] is not None


# -------------------------------------------------------------- languages

@pytest.mark.parametrize("sentence", [
    "Fluent German is required for this role.",
    "You must speak German at C1 level.",
])
def test_required_other_language_is_cut(daily_run, sentence):
    result = daily_run([posting("Customer Success Manager", description=f"About you. {sentence}")])
    assert result.job("Customer Success Manager")["filtered_reason"] == "requires German"


@pytest.mark.parametrize("sentence", [
    "German is a plus.",
    "German is not strictly required.",
    "You need German work rights.",
    "Candidates must hold German security clearance.",
    "Fluent French or German is required.",
    "Fluent German or French required.",
])
def test_optional_or_non_language_german_is_kept(daily_run, sentence):
    result = daily_run([posting("Customer Success Manager", description=f"About you. {sentence}")])
    assert kept(result, "Customer Success Manager"), result.job("Customer Success Manager")["filtered_reason"]


def test_language_in_title_is_cut(daily_run):
    result = daily_run([posting("Account Manager - Dutch speaking")])
    assert result.job("Account Manager - Dutch speaking")["filtered_reason"] == "requires Dutch"


# ------------------------------------------------------ AI score and hiding

def test_experience_rules_cap_and_hide(daily_run):
    result = daily_run(
        [posting("Strategy Associate"), posting("Strategy Manager"), posting("Ops Analyst")],
        answers={
            "Strategy Associate": model_answer(years_required=2),
            "Strategy Manager": model_answer(years_required=3),
            "Ops Analyst": model_answer(is_tech_ai_data_role=False),
        },
    )
    assert result.job("Strategy Associate")["fit_score"] <= 65
    assert result.job("Strategy Associate")["hidden_reason"] is None
    assert result.job("Strategy Manager")["fit_score"] <= 40
    assert result.job("Strategy Manager")["hidden_reason"] == "asks for 3+ years of experience"
    assert result.job("Ops Analyst")["hidden_reason"] == "not a tech, AI or data role"


def test_cut_jobs_are_not_sent_to_the_model(daily_run):
    result = daily_run([posting("Head of Sales")])
    assert result.job("Head of Sales")["fit_score"] is None


# ---------------------------------------------------- description cleanup

def test_bullets_written_as_list_paragraphs_stay_on_one_line(daily_run):
    html = "<p>What you will do:</p><ul><li><p>Deploy AI with clients</p></li><li><p>Run workshops</p></li></ul>"
    result = daily_run([posting("AI Consultant", html=html)])
    description = result.job("AI Consultant")["description"]
    assert "- Deploy AI with clients" in description
    assert "- Run workshops" in description
    assert "\n-\n" not in description


# ------------------------------------------------- title keyword filter

def test_title_keywords_keep_only_matching_jobs_out_of_a_huge_feed(daily_run):
    vinci = COMPANY.model_copy(update={"title_keywords": ["IA", "data", "stratégie", "business analyst"]})
    result = daily_run([
        posting("Ingénieur IA F/H"),
        posting("Data Analyst Intern"),
        posting("Stage STRATEGIE groupe"),          # no accent, other case: still a match
        posting("Junior Business Analyst"),
        posting("Mécanicien poids lourds"),         # "IA" inside a word is not a match
        posting("Conducteur de travaux"),
        posting("Business Developer"),              # only part of "business analyst"
    ], company=vinci)

    with db.connect() as conn:
        titles = {row["title"] for row in conn.execute("SELECT title FROM jobs")}
    assert titles == {"Ingénieur IA F/H", "Data Analyst Intern", "Stage STRATEGIE groupe", "Junior Business Analyst"}
    assert result.stats["jobs_seen"] == 7


def test_jobs_without_a_posting_date_close_once_they_leave_the_feed(daily_run):
    # Radancy (Vinci, L'Oréal) gives no dates, so "over a month old" never applies:
    # the job must still close when the feed stops listing it.
    dateless = posting("Data Analyst").model_copy(update={"posted_at": None})
    stays = posting("Ingénieur IA").model_copy(update={"posted_at": None})
    daily_run([dateless, stays])

    first = daily_run([stays])  # missing once: could be a glitch, still open
    assert result_closed(first, "Data Analyst") == 0
    second = daily_run([stays])
    assert result_closed(second, "Data Analyst") == 1
    assert second.stats["jobs_closed"] == 1
    assert result_closed(second, "Ingénieur IA") == 0


def test_a_job_that_no_longer_matches_the_title_keywords_closes(daily_run):
    daily_run([posting("Data Analyst"), posting("Conducteur de travaux")])
    vinci = COMPANY.model_copy(update={"title_keywords": ["data"]})
    for _ in range(2):
        result = daily_run([posting("Data Analyst"), posting("Conducteur de travaux")], company=vinci)
    assert result_closed(result, "Conducteur de travaux") == 1
    assert result_closed(result, "Data Analyst") == 0


def result_closed(result, title):
    return result.job(title)["closed"]


def test_without_title_keywords_every_job_is_saved(daily_run):
    result = daily_run([posting("Conducteur de travaux"), posting("Data Analyst")])
    assert result.stats["jobs_new"] == 2


# ------------------------------------------------------ safety features

def test_a_company_that_fails_once_is_retried(daily_run):
    calls = {"n": 0}

    def flaky_feed(ats_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionResetError("Connection reset by peer")
        return [posting("Solutions Engineer")]

    result = daily_run([], feed=flaky_feed)
    assert result.stats["companies_ok"] == 1
    assert result.stats["companies_failed"] == 0
    assert kept(result, "Solutions Engineer")


def test_a_company_that_keeps_failing_keeps_its_jobs_open(daily_run):
    daily_run([posting("Solutions Engineer")])

    def broken_feed(ats_id):
        raise TimeoutError("The read operation timed out")

    for _ in range(3):
        result = daily_run([], feed=broken_feed)
    assert result.stats["companies_failed"] == 1
    assert result.job("Solutions Engineer")["closed"] == 0


def test_a_failed_site_is_retried_without_waiting_for_the_slowest_one(daily_run):
    """Microsoft takes minutes to read. A site that failed used to wait for the
    slowest site to finish before its retry; now each site retries on its own."""
    quick_retried = threading.Event()
    asked = []

    def feed(ats_id):
        asked.append(ats_id)
        if ats_id == "quick":
            if asked.count("quick") == 1:
                raise ConnectionResetError("Connection reset by peer")
            quick_retried.set()
            return [posting("Strategy Intern")]
        if not quick_retried.wait(timeout=5):  # the slow site is still loading meanwhile
            raise TimeoutError("the quick site was not retried while this one was loading")
        return [posting("Solutions Engineer")]

    slow = COMPANY.model_copy(update={"id": "slow", "name": "Slow Co", "ats_id": "slow"})
    quick = COMPANY.model_copy(update={"id": "quick", "name": "Quick Co", "ats_id": "quick"})
    result = daily_run([], feed=feed, companies=[slow, quick])

    assert result.stats["companies_ok"] == 2
    assert asked.count("slow") == 1


def test_the_update_waits_for_the_network_then_reads_every_site_at_once(daily_run, monkeypatch):
    """At 07:30 the Mac is often just waking up: no network for a few minutes. Every
    site used to fail and wait for its 30 s, 2, 5 and 10-minute retries, even once the
    network was back. Now the update waits for the network, then starts."""
    checks = []
    monkeypatch.setattr(run_daily, "network_up", lambda: checks.append(1) or len(checks) >= 3)
    monkeypatch.setattr(run_daily, "NETWORK_CHECK_SECONDS", 0)
    asked = []

    def feed(ats_id):
        asked.append(ats_id)
        if len(checks) < 3:
            raise OSError("[Errno 8] nodename nor servname provided, or not known")
        return [posting("Strategy Intern")]

    result = daily_run([], feed=feed)
    assert result.stats["companies_ok"] == 1
    assert asked == ["acme"]  # read once, when the network was back


def test_without_network_the_update_still_tries_every_site_in_the_end(daily_run, monkeypatch):
    monkeypatch.setattr(run_daily, "network_up", lambda: False)
    monkeypatch.setattr(run_daily, "NETWORK_CHECK_SECONDS", 0)
    monkeypatch.setattr(run_daily, "NETWORK_WAIT_MINUTES", 0)
    result = daily_run([posting("Strategy Intern")])  # this fake site answers anyway
    assert result.stats["companies_ok"] == 1


def test_only_the_last_try_counts_as_a_failure(daily_run, monkeypatch):
    monkeypatch.setattr(run_daily, "RETRY_WAITS", [0, 0, 0])

    def broken_feed(ats_id):
        raise TimeoutError("The read operation timed out")

    result = daily_run([], feed=broken_feed)
    assert result.stats["companies_failed"] == 1
    health = db.company_health().set_index("id")
    assert health.loc[COMPANY.id, "fail_streak"] == 1
    assert db.last_finished_run()["failed_companies"] == ["Acme AI"]


def test_each_run_makes_a_readable_backup_and_keeps_14(daily_run, tracker):
    backups = tracker / "backups"
    backups.mkdir()
    for day in range(1, 16):  # 15 old backups
        (backups / f"tracker-2026-11-{day:02d}.db.gz").write_bytes(b"old")

    daily_run([posting("Solutions Engineer")])  # the first run backs up an empty database
    daily_run([posting("Solutions Engineer")])  # the second one backs up the job

    files = sorted(backups.glob("tracker-*.db.gz"))
    assert len(files) == 14
    newest = files[-1]
    restored = tracker / "restored.db"
    restored.write_bytes(gzip.decompress(newest.read_bytes()))
    with sqlite3.connect(restored) as conn:
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1


# ------------------------------------------------- notification (issue #8)

def test_a_job_scored_80_shows_a_shortlist_notification_with_title_company_and_score(daily_run):
    result = daily_run([posting("AI Deployment Strategist")])  # scores 80
    assert result.notifications == [(
        "Shortlist: 1 new job scored 80+",
        "AI Deployment Strategist · Acme AI · 80\nOpen http://localhost:8501",
    )]


def test_the_notification_lists_the_3_best_new_jobs(daily_run):
    result = daily_run(
        [posting("Strategy Intern"), posting("AI Deployment Strategist"), posting("Solutions Engineer"),
         posting("Product Analyst"), posting("Business Analyst")],
        answers={
            "Strategy Intern": model_answer(role_match=8, level_match=8, profile_match=8),           # 80
            "AI Deployment Strategist": model_answer(role_match=9, level_match=9, profile_match=9),  # 90
            "Solutions Engineer": model_answer(role_match=9, level_match=8, profile_match=9),        # 87
            "Product Analyst": model_answer(role_match=8, level_match=9, profile_match=8),           # 83
            "Business Analyst": model_answer(role_match=8, level_match=7, profile_match=8),          # 77
        },
    )
    assert result.notifications == [(
        "Shortlist: 4 new jobs scored 80+",
        "AI Deployment Strategist · Acme AI · 90\n"
        "Solutions Engineer · Acme AI · 87\n"
        "Product Analyst · Acme AI · 83\n"
        "Open http://localhost:8501",
    )]


def test_no_notification_without_a_new_job_scored_80_plus(daily_run):
    result = daily_run(
        [posting("Good Fit Role"), posting("Decent Fit Role"), posting("People Partner"),
         posting("Senior Solutions Engineer")],
        answers={
            "Good Fit Role": model_answer(role_match=8, level_match=7, profile_match=8),    # 77: under 80
            "Decent Fit Role": model_answer(role_match=6, level_match=7, profile_match=5),  # 62
            "People Partner": model_answer(is_tech_ai_data_role=False),                     # strong but hidden
        },                                                                                  # Senior: cut by the rules
    )
    assert result.notifications == []


def test_a_job_already_notified_is_not_notified_again(daily_run):
    daily_run([posting("AI Deployment Strategist")])
    with db.connect() as conn:  # the next run is a day later (timestamps count whole seconds)
        conn.execute("UPDATE jobs SET scored_at = '2000-01-01T00:00:00+00:00'")
    assert daily_run([posting("AI Deployment Strategist")]).notifications == []


# ---------------------------------------------------- deadline reminders

def deadline_reminders(result):
    return [(title, message) for title, message in result.notifications if "deadline" in title]


def save_jobs_with_deadlines(daily_run, deadlines, status="saved"):
    """First run: the model finds these deadlines. Then you save the jobs."""
    postings = [posting(title) for title in deadlines]
    answers = {title: model_answer(apply_by=day) for title, day in deadlines.items()}
    first = daily_run(postings, answers)
    for title in deadlines:
        db.set_status(first.job(title)["key"], status)
    return postings, answers


def test_a_saved_job_gets_one_reminder_3_days_before_its_deadline(daily_run):
    # Today is Wednesday 9 December 2026 in tests.
    postings, answers = save_jobs_with_deadlines(daily_run, {"Graduate Programme - Strategy": "2026-12-12"})

    assert deadline_reminders(daily_run(postings, answers)) == [(
        "Shortlist: deadline in 3 days",
        "Graduate Programme - Strategy · Acme AI · apply by Sat 12 Dec\nOpen http://localhost:8501",
    )]
    assert deadline_reminders(daily_run(postings, answers)) == []  # never twice


def test_no_reminder_before_the_last_3_days_after_the_deadline_or_once_applied(daily_run, monkeypatch):
    postings, answers = save_jobs_with_deadlines(
        daily_run, {"In Four Days": "2026-12-13", "Deadline Passed": "2026-12-08"})
    applied = posting("Already Applied")
    unsaved = posting("Not Saved")
    first = daily_run(postings + [applied, unsaved],
                      {**answers, applied.title: model_answer(apply_by="2026-12-10"),
                       unsaved.title: model_answer(apply_by="2026-12-10")})
    db.set_status(first.job("Already Applied")["key"], "applied")
    assert deadline_reminders(daily_run(postings, answers)) == []

    # The Mac was off on Thursday, 3 days before: the reminder comes on Friday.
    monkeypatch.setattr(run_daily, "today", lambda: date(2026, 12, 11))
    assert deadline_reminders(daily_run(postings, answers)) == [(
        "Shortlist: deadline in 2 days",
        "In Four Days · Acme AI · apply by Sun 13 Dec\nOpen http://localhost:8501",
    )]


def test_deadlines_due_together_share_one_reminder_soonest_first(daily_run):
    postings, answers = save_jobs_with_deadlines(
        daily_run, {"Strategy Intern": "2026-12-12", "Graduate Programme - Strategy": "2026-12-09"})

    assert deadline_reminders(daily_run(postings, answers)) == [(
        "Shortlist: 2 deadlines in the next 3 days",
        "Graduate Programme - Strategy · Acme AI · apply by Wed 9 Dec\n"
        "Strategy Intern · Acme AI · apply by Sat 12 Dec\n"
        "Open http://localhost:8501",
    )]


# ---------------------------------------------- catch-up after sleep (issue #9)

def record_run(hours_ago, companies_ok=1, finished=True):
    db.init_db()
    at = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat(timespec="seconds")
    with db.connect() as conn:
        conn.execute("INSERT INTO runs (started_at, finished_at, companies_ok) VALUES (?, ?, ?)",
                     (at, at if finished else None, companies_ok))


@pytest.fixture
def catch_up(daily_run):
    """Run `run_daily.py --catch-up`; True if it ran the update."""
    daily_run([])  # sets up the fake feeds; this first run is then pushed into the past
    with db.connect() as conn:
        conn.execute("DELETE FROM runs")
    return lambda: run_daily.main(["--catch-up"], log=lambda message: None) is not None


def test_catch_up_skips_when_the_last_update_is_recent(catch_up):
    record_run(hours_ago=3)
    assert not catch_up()


def test_catch_up_runs_when_the_last_update_is_over_20_hours_old(catch_up):
    record_run(hours_ago=26)
    assert catch_up()
    assert not catch_up()  # and only once


def test_catch_up_ignores_a_run_where_every_company_failed(catch_up):
    record_run(hours_ago=26)
    record_run(hours_ago=2, companies_ok=0)
    assert catch_up()


def test_catch_up_waits_while_an_update_is_running(catch_up):
    record_run(hours_ago=26)
    record_run(hours_ago=0.5, finished=False)
    assert not catch_up()


# ------------------------------------------------------ start date and deadline

def test_start_date_timing_and_penalty(daily_run):
    result = daily_run(
        [posting("Starts January"), posting("Starts July"), posting("No Start Date"), posting("Starts ASAP")],
        answers={
            "Starts January": model_answer(start_month="2027-01"),
            "Starts July": model_answer(start_month="2027-07"),
            "No Start Date": model_answer(start_month="unknown"),
            "Starts ASAP": model_answer(start_month="ASAP"),
        },
    )
    assert result.job("Starts July")["fit_score"] == 80      # inside June-September 2027: no change
    assert result.job("No Start Date")["fit_score"] == 80    # unknown: neutral
    assert result.job("Starts January")["fit_score"] == 70   # too early: 10 points lower
    assert result.job("Starts ASAP")["fit_score"] == 70      # ASAP counts as too early
    assert result.job("Starts January")["start_month"] == "2027-01"
    assert result.job("Starts ASAP")["start_month"] == "asap"
    for title in ("Starts January", "Starts ASAP"):
        assert result.job(title)["hidden_reason"] is None    # never hidden for starting early


@pytest.mark.parametrize("answer, expected", [
    ("2027-01", "too_early"), ("2027-05", "too_early"), ("asap", "too_early"),
    ("2027-06", "good"), ("2027-09", "good"), ("2027-10", "late"), ("unknown", "unknown"),
])
def test_start_timing_window(answer, expected):
    assert scoring.start_timing(model_answer(start_month=answer).start_month) == expected


@pytest.mark.parametrize("raw, stored", [("2027-07-01", "2027-07"), ("", "unknown"), ("July 2027", "unknown"),
                                         ("2027-13", "unknown"), ("Immediately", "asap")])
def test_odd_model_start_answers_are_cleaned(raw, stored):
    assert model_answer(start_month=raw).start_month == stored


def test_application_deadline_is_stored(daily_run):
    result = daily_run(
        [posting("Graduate Programme - Strategy"), posting("Solutions Engineer")],
        answers={"Graduate Programme - Strategy": model_answer(apply_by="2027-01-15"),
                 "Solutions Engineer": model_answer(apply_by="not stated")},
    )
    assert result.job("Graduate Programme - Strategy")["apply_by"] == "2027-01-15"
    assert result.job("Solutions Engineer")["apply_by"] is None


def test_each_run_keeps_a_daily_log_and_deletes_daily_logs_over_30_days_old(daily_run, tracker):
    logs = tracker / "logs"
    logs.mkdir()
    today = datetime.now().date()
    old = logs / f"daily-{today - timedelta(days=31):%Y-%m-%d}.log"
    recent = logs / f"daily-{today - timedelta(days=29):%Y-%m-%d}.log"
    others = [logs / "daily.log", logs / "dashboard.log", logs / "scoring-full.log", logs / "daily-notes.txt"]
    for path in [old, recent, *others]:
        path.write_text("x")

    daily_run([posting("AI Deployment Strategist")])

    assert not old.exists()
    assert recent.exists()
    assert all(path.exists() for path in others)  # only dated daily logs are ever deleted
    todays = (logs / f"daily-{today:%Y-%m-%d}.log").read_text()
    assert "Fetch done" in todays


# ------------------------------------------------------ scoring errors

def page_gone(job):
    request = httpx.Request("GET", job["url"])
    raise httpx.HTTPStatusError("Client error '404 Not Found'", request=request,
                                response=httpx.Response(404, request=request))


def test_a_job_whose_page_is_gone_is_closed_and_never_tried_again(daily_run, monkeypatch):
    """Sites like Vinci list a job, then its page answers 404 when scoring downloads
    the description. It used to fail again at every run."""
    tried = []

    def description(job):
        tried.append(job["title"])
        return page_gone(job) if job["title"].startswith("Gone") else "Join our team."

    monkeypatch.setattr(scoring, "DESCRIPTIONS", {COMPANY.ats: description})
    # Newest posting first: the five gone pages are tried before the good job.
    jobs = [posting("Strategy Intern", description="")] + [posting(f"Gone Role {n}", description="") for n in range(5)]
    result = daily_run(jobs)

    assert result.job("Gone Role 0")["closed"] == 1
    assert result.job("Gone Role 0")["fit_score"] is None
    assert result.job("Strategy Intern")["fit_score"] is not None  # 5 gone pages don't stop scoring
    daily_run(jobs)  # the feed still lists them
    assert tried.count("Gone Role 0") == 1


def test_a_network_blip_while_scoring_is_retried_at_once(daily_run, monkeypatch):
    """On Dec 8 a DNS blip on Vinci's site made 5 jobs fail in a row and scoring stopped
    for the day. Now scoring waits for the network and retries the same job."""
    tried = []

    def description(job):
        tried.append(job["title"])
        if len(tried) == 1:
            raise httpx.ConnectError("[Errno 8] nodename nor servname provided, or not known")
        return "Join our team."

    monkeypatch.setattr(scoring, "DESCRIPTIONS", {COMPANY.ats: description})
    result = daily_run([posting("Strategy Intern", description="")])
    assert result.job("Strategy Intern")["fit_score"] is not None
    assert tried == ["Strategy Intern", "Strategy Intern"]


def test_with_no_internet_scoring_stops_and_tries_again_next_run(daily_run, monkeypatch):
    internet = {"up": False}
    monkeypatch.setattr(scoring, "network_up", lambda url: internet["up"])
    monkeypatch.setattr(scoring, "NETWORK_WAIT_SECONDS", 0)

    def description(job):
        if not internet["up"]:
            raise httpx.ConnectError("[Errno 8] nodename nor servname provided, or not known")
        return "Join our team."

    monkeypatch.setattr(scoring, "DESCRIPTIONS", {COMPANY.ats: description})
    jobs = [posting(f"Strategy Intern {n}", description="") for n in range(3)]
    first = daily_run(jobs)
    assert all(first.job(f"Strategy Intern {n}")["fit_score"] is None for n in range(3))
    assert all(first.job(f"Strategy Intern {n}")["closed"] == 0 for n in range(3))
    internet["up"] = True
    second = daily_run(jobs)
    assert all(second.job(f"Strategy Intern {n}")["fit_score"] is not None for n in range(3))


def test_scoring_restarts_ollama_when_it_stops_midway(daily_run, monkeypatch):
    """The Ollama app can quit during a long update (e.g. a 2-hour fetch with
    retries). Scoring opens it again and carries on, instead of scoring nothing."""
    restarts = []
    monkeypatch.setattr(scoring, "ensure_ollama_running", lambda: restarts.append(1) or True)
    real = {"down_once": True}

    def flaky_model(system, user, model=None):
        if real["down_once"]:
            real["down_once"] = False
            raise scoring.OllamaDown("Ollama is not running.")
        return model_answer(), 100

    def run_with_flaky_model(postings):
        from conftest import COMPANY
        monkeypatch.setattr(run_daily, "FETCHERS", {COMPANY.ats: lambda ats_id: postings})
        monkeypatch.setattr(scoring, "call_model", flaky_model)
        return run_daily.run(log=lambda message: None)

    run_with_flaky_model([posting("AI Deployment Strategist"), posting("Solutions Engineer")])
    with db.connect() as conn:
        unscored = conn.execute("SELECT COUNT(*) FROM jobs WHERE fit_score IS NULL").fetchone()[0]
    assert unscored == 0
    assert len(restarts) >= 2  # once before scoring, once after it dropped


BIG_CORPORATE = COMPANY.model_copy(update={"id": "bigco", "name": "BigCo", "category": "corporate"})
BIG_TECH = COMPANY.model_copy(update={"id": "bigtech", "name": "BigTech", "category": "bigtech"})


def test_big_companies_only_send_tech_ai_data_titles_to_scoring(daily_run):
    """Big companies list thousands of unrelated jobs (insurance agents, sales reps,
    factory work). Only titles that look tech, AI, data, strategy or product are scored;
    the rest stay in the database with a reason. Startups keep every title."""
    jobs = [posting("Conseiller Commercial Assurance"), posting("Data Analyst Intern"),
            posting("Stage - Transformation Digitale"), posting("Stage - Stratégie"),
            posting("Technicien de Maintenance"), posting("VIE - Finance Controller")]
    result = daily_run(jobs, company=BIG_CORPORATE)
    kept = {t for t in [j.title for j in jobs] if result.job(t)["filtered_reason"] is None}
    assert kept == {"Data Analyst Intern", "Stage - Transformation Digitale", "Stage - Stratégie"}
    assert "tech, AI or data" in result.job("Technicien de Maintenance")["filtered_reason"]
    assert result.job("Conseiller Commercial Assurance")["fit_score"] is None  # never scored


def test_big_tech_keeps_only_entry_level_non_engineering_roles(daily_run):
    jobs = [posting("Solutions Consultant Intern"), posting("Customer Success Graduate Program"),
            posting("Customer Success Manager"), posting("Software Engineer Intern"),
            posting("Warehouse Associate"), posting("Data Center Engineering Technician")]
    result = daily_run(jobs, company=BIG_TECH)
    kept = {j.title for j in jobs if result.job(j.title)["filtered_reason"] is None}
    assert kept == {"Solutions Consultant Intern", "Customer Success Graduate Program"}
    assert result.job("Customer Success Manager")["filtered_reason"] == "not an internship, VIE or junior role (big company)"
    assert result.job("Software Engineer Intern")["filtered_reason"] == "engineering role"


def test_engineering_roles_are_cut_but_customer_facing_ones_stay(daily_run):
    jobs = [posting("Backend Engineer"), posting("ML Research Scientist"), posting("Développeur Python"),
            posting("Solutions Engineer"), posting("Forward Deployed Engineer"), posting("AI Deployment Strategist")]
    result = daily_run(jobs)
    kept = {j.title for j in jobs if result.job(j.title)["filtered_reason"] is None}
    assert kept == {"Solutions Engineer", "Forward Deployed Engineer", "AI Deployment Strategist"}


def test_jobs_asking_for_3_plus_years_never_reach_scoring(daily_run):
    jobs = [posting("Ops Associate", description="You have 4+ years of experience in operations."),
            posting("Strategy Associate", description="Minimum 3 ans d'expérience en conseil."),
            posting("Business Analyst", description="1-2 years of experience, internships count."),
            posting("Founders Associate", description="We were founded 10 years ago.")]
    result = daily_run(jobs)
    assert result.job("Ops Associate")["filtered_reason"] == "asks for 4+ years of experience"
    assert result.job("Ops Associate")["fit_score"] is None
    assert result.job("Strategy Associate")["filtered_reason"] == "asks for 3+ years of experience"
    assert result.job("Business Analyst")["filtered_reason"] is None
    assert result.job("Founders Associate")["filtered_reason"] is None


def test_startups_keep_every_title(daily_run):
    result = daily_run([posting("Account Executive")])
    assert result.job("Account Executive")["filtered_reason"] is None


def test_only_paris_region_and_london_jobs_are_kept(daily_run):
    """Decisions 2026-12-08: work in Paris (Île-de-France) or London only, not elsewhere
    in France. Vague places ("France", "Remote", "EMEA", "United Kingdom" alone) are kept;
    VIE jobs abroad too."""
    jobs = [posting("Paris Role", location="Paris, France"), posting("Lyon Role", location="Lyon, France"),
            posting("Nanterre Role", location="Nanterre, France"), posting("La Defense Role", location="La Défense"),
            posting("Toulouse Role", location="Toulouse, France"), posting("France Role", location="France"),
            posting("London Role", location="London, United Kingdom"),
            posting("Munich Role", location="Munich, Germany"), posting("Zurich Role", location="Zurich, Switzerland"),
            posting("Manchester Role", location="Manchester, United Kingdom"),
            posting("Remote Role", location="Remote - EMEA"), posting("Paris or Berlin Role", location="Paris; Berlin"),
            posting("Lyon or Paris Role", location="Lyon; Paris"),
            posting("VIE Business Analyst", location="Madrid, Spain")]
    result = daily_run(jobs)
    kept = {j.title for j in jobs if result.job(j.title)["filtered_reason"] is None}
    assert kept == {"Paris Role", "Nanterre Role", "La Defense Role", "France Role", "London Role", "Remote Role",
                    "Paris or Berlin Role", "Lyon or Paris Role", "VIE Business Analyst"}
    assert result.job("Lyon Role")["filtered_reason"] == "outside the target countries"
    assert result.job("Munich Role")["filtered_reason"] == "outside the target countries"


def test_experience_is_checked_when_the_description_arrives_just_before_scoring(daily_run, monkeypatch):
    """Some sites only give the description when a job is about to be scored."""
    monkeypatch.setattr(scoring, "DESCRIPTIONS", {COMPANY.ats: lambda job: "You have 5+ years of experience."})
    result = daily_run([posting("Growth Associate", description="")])
    job = result.job("Growth Associate")
    assert job["filtered_reason"] == "asks for 5+ years of experience"
    assert job["fit_score"] is None


def test_big_company_internships_need_a_tech_ai_data_or_strategy_topic(daily_run):
    jobs = [posting("Stage - Chargé de communication"), posting("Stagiaire - Achats"),
            posting("Stage - Stratégie IA"), posting("VIE - Data Analyst")]
    result = daily_run(jobs, company=BIG_CORPORATE)
    kept = {j.title for j in jobs if result.job(j.title)["filtered_reason"] is None}
    assert kept == {"Stage - Stratégie IA", "VIE - Data Analyst"}


def test_jobs_of_a_company_you_stopped_following_leave_triage(daily_run):
    result = daily_run([posting("Strategy Intern")])
    assert result.job("Strategy Intern")["filtered_reason"] is None
    db.update_company_flags(COMPANY.id, starred=False, active=False)
    refilter.refilter()
    assert result.job("Strategy Intern")["filtered_reason"] == "company not followed"


def test_switzerland_us_canada_australia_keep_only_graduate_programmes_and_internships(daily_run):
    """Decision 2026-12-08: also Switzerland, the US, Canada and Australia, but there only
    entry programmes (graduate, new grad, internships, VIE, junior). Paris and London as before."""
    jobs = [posting("Business Operations Associate", location="San Francisco, CA"),
            posting("New Grad Program - Strategy", location="New York, NY"),
            posting("Graduate Programme 2027 - Business", location="Sydney, Australia"),
            posting("Strategy Intern", location="Toronto, Canada"),
            posting("Junior Product Analyst", location="Zurich, Switzerland"),
            posting("Product Operations Lead Associate", location="Zurich, Switzerland"),
            posting("Graduate Programme - Tokyo", location="Tokyo, Japan"),
            posting("Business Operations Associate - Paris", location="Paris, France")]
    result = daily_run(jobs)
    kept = {j.title for j in jobs if result.job(j.title)["filtered_reason"] is None}
    assert kept == {"New Grad Program - Strategy", "Graduate Programme 2027 - Business", "Strategy Intern",
                    "Junior Product Analyst", "Business Operations Associate - Paris"}
    assert (result.job("Business Operations Associate")["filtered_reason"]
            == "outside Paris and London: only graduate programmes and internships")
    assert result.job("Graduate Programme - Tokyo")["filtered_reason"] == "outside the target countries"
