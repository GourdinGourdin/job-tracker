"""The weekly review (issue #22): what needs your attention this week.

Every Sunday the daily run shows a Mac notification with the counts
(run_daily.notify_weekly_review), and the dashboard shows the same items as a
card with links (ui_weekly.py). Building the review only reads the database:
nothing is marked as seen and no status changes.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

import pandas as pd

import db
from ui_common import job_group, merge_groups, snoozed
from ui_companies import companies_to_check

STRONG_SCORE = 70        # same bar as the header's "strong (70+)"
WEEK_DAYS = 7
SAVED_WAIT_DAYS = 5      # a saved job not applied for this many days is listed


@dataclass
class Item:
    title: str
    company: str
    url: str
    detail: str


@dataclass
class Review:
    strong: list[Item] = field(default_factory=list)      # new strong jobs this week
    saved: list[Item] = field(default_factory=list)       # saved, not applied for SAVED_WAIT_DAYS+ days
    overdue: list[Item] = field(default_factory=list)     # next step or follow-up date passed
    companies: pd.DataFrame = field(default_factory=pd.DataFrame)  # companies to check by hand

    def is_empty(self) -> bool:
        return not (self.strong or self.saved or self.overdue or len(self.companies))


def _jobs() -> pd.DataFrame:
    """Every job (closed ones too), one row per job even when posted in several cities."""
    df = db.jobs_dataframe(include_closed=True)
    df["fit_score"] = pd.to_numeric(df["fit_score"])
    df["first_seen"] = pd.to_datetime(df["first_seen"], utc=True, format="ISO8601")
    df["date"] = df["first_seen"]
    df["place"] = df["location"]
    df["group"] = [job_group(company, title) for company, title in zip(df["company_id"], df["title"])]
    return df


# Stages where a next step or a follow-up still matters.
ACTIVE = ["saved", "applied", "interview", "offer"]


def _overdue_items(jobs: pd.DataFrame, today: date) -> list[Item]:
    items = []
    for _, j in jobs[jobs["status"].isin(ACTIVE)].iterrows():
        late = []
        step_date = pd.to_datetime(j["next_step_date"], errors="coerce")
        if pd.notna(step_date) and step_date.date() < today:
            step = j["next_step"] if isinstance(j["next_step"], str) and j["next_step"] else "Next step"
            late.append((step_date, f"{step} was due {step_date:%d %b}"))
        follow = pd.to_datetime(j["follow_up_date"], errors="coerce")
        if pd.notna(follow) and follow.date() < today:
            late.append((follow, f"follow-up was due {follow:%d %b}"))
        if late:
            late.sort(key=lambda pair: pair[0])
            items.append((late[0][0], Item(j["title"], j["company"], j["url"], " · ".join(t for _, t in late))))
    return [item for _, item in sorted(items, key=lambda pair: pair[0])]  # most overdue first


def build(jobs: pd.DataFrame | None = None, companies: pd.DataFrame | None = None,
          now: datetime | None = None) -> Review:
    """`jobs` is every job, closed ones too (the dashboard passes the list it has
    already loaded); `companies` is db.companies_dataframe(). Both are read from
    the database when not given."""
    now = now or datetime.now(timezone.utc)
    today = now.astimezone().date()
    jobs = _jobs() if jobs is None else jobs
    companies = db.companies_dataframe() if companies is None else companies
    open_kept = jobs[(jobs["closed"] == 0) & jobs["filtered_reason"].isna() & jobs["hidden_reason"].isna()]
    # A job put off with "Later" waits like it does in Triage (same clock), then comes back.
    strong = merge_groups(open_kept[(open_kept["fit_score"] >= STRONG_SCORE)
                                    & (open_kept["status"] != "dismissed") & ~snoozed(open_kept)
                                    & (open_kept["first_seen"] >= now - timedelta(days=WEEK_DAYS))])
    strong = strong.sort_values("fit_score", ascending=False)

    since = pd.to_datetime(jobs["status_updated_at"], utc=True, format="ISO8601", errors="coerce")
    saved = jobs.assign(days=(now - since).dt.days)
    saved = merge_groups(saved[(saved["status"] == "saved") & (saved["closed"] == 0)
                               & (saved["days"] >= SAVED_WAIT_DAYS)])
    saved = saved.sort_values("days", ascending=False)

    pipeline = merge_groups(jobs[jobs["status"].isin(ACTIVE)])
    return Review(
        strong=[Item(j["title"], j["company"], j["url"], f"fit {int(j['fit_score'])}") for _, j in strong.iterrows()],
        saved=[Item(j["title"], j["company"], j["url"], f"saved {int(j['days'])} days ago") for _, j in saved.iterrows()],
        overdue=_overdue_items(pipeline, today),
        companies=companies_to_check(companies),
    )


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def total(review: Review) -> int:
    return len(review.strong) + len(review.saved) + len(review.overdue) + len(review.companies)


def summary(review: Review) -> str:
    """'2 strong new jobs this week, 1 saved job not applied...' or '' when nothing needs attention."""
    parts = []
    if review.strong:
        parts.append(_plural(len(review.strong), "strong new job", "strong new jobs") + " this week")
    if review.saved:
        parts.append(_plural(len(review.saved), "saved job", "saved jobs") + f" not applied for {SAVED_WAIT_DAYS}+ days")
    if review.overdue:
        parts.append(_plural(len(review.overdue), "overdue next step or follow-up", "overdue next steps or follow-ups"))
    if len(review.companies):
        parts.append(_plural(len(review.companies), "company", "companies") + " to check by hand")
    return ", ".join(parts)
