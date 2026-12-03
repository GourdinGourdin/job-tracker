"""Shared pieces of the dashboard: labels, data loading, small helpers, styles."""

from datetime import datetime, timezone

import re

import pandas as pd
import streamlit as st

import db
from locations import is_remote, short_label
from scoring import CONTRACT_TYPES, ROLE_FAMILIES, START_WINDOW, start_timing

PIPELINE_STATUSES = ["saved", "applied", "interview", "offer", "rejected"]
ALL_STATUSES = ["new"] + PIPELINE_STATUSES + ["dismissed"]
STATUS_LABELS = {"new": "New", "saved": "Saved", "applied": "Applied", "interview": "Interview",
                 "offer": "Offer", "rejected": "Rejected", "dismissed": "Dismissed"}
DISMISS_REASONS = ["Too technical", "Too sales-heavy", "Wrong sector", "Too senior",
                   "Boring company", "Wrong location", "Wrong contract", "Other"]
CATEGORIES = {"startup": "Startup", "scaleup": "Scale-up", "bigtech": "Big tech",
              "corporate": "Corporate", "fund": "Fund"}
WORK_MODES = {"onsite": "On-site", "hybrid": "Hybrid", "remote": "Remote"}


def has(value) -> bool:
    """True if a cell has real content. Empty cells come from pandas as NaN,
    which Python counts as 'true', so a plain `if value:` is not enough."""
    return value is not None and pd.notna(value) and value != ""


def days_since(iso_text) -> int | None:
    if not has(iso_text):
        return None
    return (datetime.now(timezone.utc) - datetime.fromisoformat(iso_text)).days


def ago(timestamp) -> str:
    """'today', '1 day ago', '3 days ago', '2 weeks ago', '2 months ago'."""
    if timestamp is None or pd.isna(timestamp):
        return ""
    days = (pd.Timestamp.now(tz="UTC") - timestamp).days
    if days < 1:
        return "today"
    if days < 14:
        return f"{days} day{'s' if days > 1 else ''} ago"
    if days < 60:
        return f"{days // 7} weeks ago"
    if days < 365:
        return f"{days // 30} month{'s' if days >= 60 else ''} ago"
    return "over a year ago"


def bump_data() -> None:
    """Call after changing a job, so the next load_jobs() reads the database again."""
    st.session_state.data_version = st.session_state.get("data_version", 0) + 1


def load_jobs(include_closed: bool) -> pd.DataFrame:
    """All jobs with display columns. Kept in memory for up to a minute (the
    background scoring adds scores meanwhile) or until you change a job."""
    return _load_jobs(include_closed, st.session_state.get("data_version", 0))


@st.cache_data(ttl=60, show_spinner=False)
def _load_jobs(include_closed: bool, version: int) -> pd.DataFrame:
    df = db.jobs_dataframe(include_closed)
    df["first_seen"] = pd.to_datetime(df["first_seen"], utc=True, format="ISO8601")
    df["posted_at"] = pd.to_datetime(df["posted_at"], utc=True, format="ISO8601", errors="coerce")
    df["date"] = df["posted_at"].fillna(df["first_seen"])  # best known date for "posted"
    df["place"] = [short_label(loc) for loc in df["location"]]
    df["work_mode"] = ["remote" if is_remote(loc, rem) else rem
                       for loc, rem in zip(df["location"], df["remote"])]
    df["category_label"] = df["category"].map(CATEGORIES)
    df["starred"] = df["starred"].astype(bool)
    df["fit_score"] = pd.to_numeric(df["fit_score"])
    df["role_label"] = df["role_family"].map(ROLE_FAMILIES)
    df["contract_label"] = df["contract_type"].map(CONTRACT_TYPES)
    df["start_timing"] = df["start_month"].map(start_timing)  # good / too_early / late / unknown
    return df


_first, _last = (pd.Timestamp(f"{month}-01") for month in START_WINDOW)
FITS_START_HELP = (f"Hides jobs that start before {_first:%B %Y} or after {_last:%B %Y}. "
                   "Jobs whose posting gives no start date stay.")


def fits_start(jobs: pd.DataFrame) -> pd.Series:
    """The "Fits my start date" filter: keeps jobs starting in the window and
    jobs whose posting gives no start date (most of them)."""
    return jobs["start_timing"].isin(["good", "unknown"])


# Extra styles for the job cards, tuned for the light cream theme
# (.streamlit/config.toml). Accent = terracotta #B5562B.
CSS = """
<style>
/* Header: title on the left, counters on the right; wraps on narrow windows. */
.app-header {display:flex; flex-wrap:wrap; justify-content:space-between; align-items:flex-end;
             gap:.75rem 1.5rem; margin:-1.5rem 0 .25rem;}
.app-title {font-size:1.6rem; font-weight:700; line-height:1.2;}
.app-sub {opacity:.6; font-size:.82rem; margin-top:.2rem;}
.stats {display:flex; flex-wrap:wrap; gap:.5rem;}
.stat {border:1px solid #E3D9C6; background:#FFFCF6; border-radius:.6rem; padding:.35rem .75rem;
       display:flex; align-items:baseline; gap:.4rem; white-space:nowrap;}
.stat b {font-size:1.15rem;}
.stat span {opacity:.65; font-size:.8rem;}
.stat.accent {border-color:rgba(181,86,43,.45); background:rgba(181,86,43,.09); color:#8F4120;}

/* Company logo: favicon or a coloured initial. */
.logo {width:20px; height:20px; border-radius:5px; vertical-align:middle; background:#fff; box-shadow:0 0 0 1px rgba(60,40,20,.08); object-fit:contain;}
.logo.initial {display:inline-flex; align-items:center; justify-content:center; color:#fff;
               font-size:.7rem; font-weight:700;}

.logo.big {width:40px; height:40px; border-radius:9px; font-size:1.1rem; flex:none;}

/* ---- Split view: job list (left) ---- */
[class*="st-key-list_"] {gap:2px !important; padding-right:4px;}
[class*="st-key-row_"] {position:relative; gap:0 !important;}
/* Streamlit pulls markdown up by 1rem; without this the rows overlap. */
[class*="st-key-row_"] [data-testid="stMarkdownContainer"],
[data-testid="stMarkdownContainer"]:has(> .dhead, > .dfit, > .jdesc, > .pcard, > .app-header, > .empty)
    {margin-bottom:0 !important;}
/* The invisible button stretched over the whole row catches the click. */
[class*="st-key-rowbtn_"] {position:absolute !important; inset:0; z-index:2; width:100% !important; height:100% !important;}
[class*="st-key-rowbtn_"] *, [class*="st-key-rowbtn_"] button
    {width:100% !important; height:100% !important; min-height:0; opacity:0; cursor:pointer;}
.jrow {display:flex; align-items:center; gap:.6rem; padding:.45rem .6rem; border-radius:.5rem;
       border:1px solid transparent; transition:background .12s;}
[class*="st-key-row_"]:hover .jrow {background:rgba(120,90,50,.06);}
.jrow.sel {background:#FFFCF6 !important; border-color:rgba(181,86,43,.45); box-shadow:0 1px 3px rgba(60,40,20,.08);}
.jrow.gone {opacity:.35;} .jrow.gone .rtitle {text-decoration:line-through;}
.rmain {min-width:0; flex:1;}
.rtitle {font-size:.86rem; font-weight:550; line-height:1.25; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;}
.rsub {font-size:.74rem; opacity:.6; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;}
.rtag {margin-left:.35rem; padding:0 .3rem; border-radius:.3rem; font-size:.68rem;
       background:rgba(181,86,43,.12); color:#8F4120; opacity:1;}
.rscore {flex:none; min-width:1.9rem; text-align:center; font-size:.78rem; font-weight:700;
         padding:.15rem .3rem; border-radius:.4rem;}
.rscore.big {min-width:2.8rem; font-size:1.15rem; padding:.45rem .4rem; border-radius:.6rem;}
.rscore.high {background:#DCEFD9; color:#2F6B2A;}
.rscore.mid  {background:#F8E6C4; color:#8A5A10;}
.rscore.low  {background:#ECE6DA; color:#7A7064;}
.rscore.none {background:transparent; color:#A39A8C;}
.rside {flex:none; display:flex; flex-direction:column; align-items:flex-end; gap:.15rem;}
.rage {font-size:.68rem; opacity:.5; white-space:nowrap;}
.pager-text {font-size:.78rem; opacity:.6; white-space:nowrap;}
[class*="st-key-pager_"] button {min-height:1.9rem; padding:0 .45rem;}

/* ---- Split view: detail pane (right) ---- */
.dhead {display:flex; gap:.8rem; align-items:flex-start;}
.dcompany {font-size:.8rem; opacity:.65; font-weight:500;}
.dtitle {font-size:1.25rem; font-weight:650; line-height:1.3; margin:.05rem 0 .2rem;}
.dtitle a {color:inherit; text-decoration:none;} .dtitle a:hover {text-decoration:underline;}
.dmeta {font-size:.8rem; opacity:.6;}
.dfit {display:flex; gap:.75rem; align-items:flex-start; margin-top:.9rem; padding:.7rem .8rem;
       border-radius:.6rem; background:#FFFCF6; border:1px solid #EAE1D0;}
.dfit.muted {font-size:.82rem; opacity:.6;}
.dreason {font-size:.86rem; line-height:1.45;}
.chips {margin-top:.4rem; display:flex; flex-wrap:wrap; gap:.3rem;}
.chip {font-size:.72rem; padding:.05rem .45rem; border-radius:.35rem;
       background:rgba(181,86,43,.1); color:#8F4120;}
.chip.ok {background:#E2F0DE; color:#2F6B2A;}
.chip.warn {background:#F8E9CC; color:#8A5A10;}
.parts {flex-basis:100%; font-size:.72rem; opacity:.5; margin-top:.1rem;}
.dwarn {margin-top:.5rem; font-size:.78rem; color:#9A6212;}
.jdesc {font-size:.86rem; line-height:1.6; opacity:.88; margin-top:.6rem; padding-top:.9rem;
        border-top:1px solid #EAE1D0; overflow-wrap:anywhere; max-width:46rem;}
.jdesc p {margin:0 0 .75rem;}
.jdesc h5 {font-size:.9rem; font-weight:650; margin:1.2rem 0 .4rem; padding:0; opacity:1;}
.jdesc ul {margin:0 0 .85rem; padding-left:1.2rem;}
.jdesc li {margin:0 0 .3rem;}
.jdesc.empty {opacity:.5; font-style:italic;}

/* ---- Triage bar and empty state ---- */
.empty {padding:1.2rem 0 .6rem; opacity:.85;}
.empty-big {font-size:1.3rem; font-weight:650; margin-bottom:.2rem;}

/* ---- Pipeline board ---- */
.pcol-head {font-size:.78rem; font-weight:650; text-transform:uppercase; letter-spacing:.06em;
            opacity:.7; margin:.2rem 0 .4rem;}
.pcol-head span {opacity:.6; margin-left:.3rem;}
[class*="st-key-pcard_"] {padding:.6rem .7rem !important; gap:.35rem !important;}
[class*="st-key-pcard_"] button {min-height:1.8rem; padding:0 .5rem; font-size:.78rem;}
.pc-head {display:flex; align-items:center; gap:.45rem;}
.pc-company {font-size:.78rem; opacity:.7; flex:1; font-weight:500;}
.pc-title {font-size:.88rem; font-weight:600; line-height:1.3; margin-top:.25rem;}
.pc-title a {color:inherit; text-decoration:none;} .pc-title a:hover {text-decoration:underline;}
.pc-meta {font-size:.72rem; opacity:.5; margin-top:.15rem;}
.pc-next {font-size:.76rem; margin-top:.3rem; color:#8F4120;}
.pc-next.overdue {color:#C0392B; font-weight:600;}
.pcard.sel .pc-title {color:#8F4120;}
/* Cards (pipeline, bordered containers) sit on a slightly lighter paper. */
[data-testid="stVerticalBlockBorderWrapper"]:has(> div > [class*="st-key-pcard_"]),
[class*="st-key-pcard_"], [class*="st-key-pane_"] {background:#FFFCF6;}
.app-title {color:#2B2620; letter-spacing:-.01em;}
</style>
"""


def inject_css() -> None:
    st.markdown(CSS, unsafe_allow_html=True)


def search_jobs(df: pd.DataFrame, query: str) -> pd.DataFrame:
    """Keep jobs that contain every word of the query (title, company, place or
    description). Words match from their start, so "AI" finds "AI" and "AI-driven"
    but not "maintain"."""
    words = [w for w in re.split(r"[\s,]+", (query or "").strip()) if w]
    if not words or df.empty:
        return df
    text = (df["title"].fillna("") + " " + df["company"].fillna("") + " " + df["place"].fillna("")
            + " " + df["description"].fillna(""))
    keep = pd.Series(True, index=df.index)
    for w in words:
        keep &= text.str.contains(r"(?<!\w)" + re.escape(w), case=False, regex=True)
    return df[keep]


# Jobs scoring below this wait on a "lower scores" shelf in Triage. It is only a
# view filter: nothing is marked as seen, and a toggle shows them.
SHELF_SCORE = 55


def below_shelf(df: pd.DataFrame) -> pd.Series:
    """Scored below SHELF_SCORE (unscored jobs are never on the shelf)."""
    return df["fit_score"].notna() & (df["fit_score"] < SHELF_SCORE)


def triage_queue(df: pd.DataFrame, include_low: bool = False) -> pd.DataFrame:
    """Jobs waiting in Triage: open, not removed by the rules, not yet saved/applied/dismissed.
    Without `include_low`, jobs on the low-score shelf are left out.
    Best score first; jobs the AI hasn't scored yet come last."""
    queue = df[(df["closed"] == 0) & df["filtered_reason"].isna() & df["hidden_reason"].isna()
               & (df["status"] == "new") & df["seen_at"].isna()]
    if not include_low:
        queue = queue[~below_shelf(queue)]
    return queue.sort_values(["fit_score", "date"], ascending=[False, False], na_position="last")


def header_counts(df: pd.DataFrame) -> list[tuple[int, str]]:
    """The header pills. Only jobs that are open and passed every rule count."""
    visible = df[(df["closed"] == 0) & df["filtered_reason"].isna() & df["hidden_reason"].isna()]
    return [
        (len(triage_queue(df)), "to triage"),
        (int(((visible["fit_score"] >= 70) & (visible["status"] != "dismissed")).sum()), "strong (70+)"),
        (int((visible["status"] == "saved").sum()), "saved"),
        (int(df["status"].isin(["applied", "interview", "offer"]).sum()), "applied"),
        (int(df["status"].isin(["interview", "offer"]).sum()), "interviews"),
    ]


def logo_url(domain) -> str | None:
    """Company logo from Google's favicon service (only the public domain is sent)."""
    return f"https://www.google.com/s2/favicons?domain={domain}&sz=64" if has(domain) else None


def logo_html(domain, name: str, big: bool = False) -> str:
    """The logo, or a coloured initial when the company has no domain."""
    size = " big" if big else ""
    url = logo_url(domain)
    if url:
        return f'<img class="logo{size}" src="{url}" alt="">'
    hue = sum(map(ord, name)) % 360
    return f'<span class="logo initial{size}" style="background:hsl({hue} 35% 48%)">{name[:1].upper()}</span>'


def score_level(score) -> str:
    if score is None or pd.isna(score):
        return "none"
    return "high" if score >= 75 else "mid" if score >= 55 else "low"


def score_badge(score) -> str:
    if score is None or pd.isna(score):
        return '<div class="score none">new</div>'
    s = int(score)
    level = "high" if s >= 75 else "mid" if s >= 55 else "low"
    return f'<div class="score {level}">{s}</div>'
