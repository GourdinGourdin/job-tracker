"""Shared pieces of the dashboard: labels, data loading, small helpers, styles."""

from datetime import datetime, timezone

import re

import pandas as pd
import streamlit as st

import db
from locations import (CITY_INDEX, COUNTRY_BY_NAME, LOCATION_AREAS, REGION_BY_NAME, is_remote, norm,
                       parse_location, short_label)
from prefilter import target_area
from scoring import CONTRACT_TYPES, ROLE_FAMILIES, START_WINDOW, start_timing

PIPELINE_STATUSES = ["saved", "applied", "interview", "offer", "rejected"]
ALL_STATUSES = ["new"] + PIPELINE_STATUSES + ["dismissed"]
STATUS_LABELS = {"new": "New", "saved": "Saved", "applied": "Applied", "interview": "Interview",
                 "offer": "Offer", "rejected": "Rejected", "dismissed": "Dismissed"}
DISMISS_REASONS = ["Too technical", "Too sales-heavy", "Wrong sector", "Too senior",
                   "Boring company", "Wrong location", "Wrong contract", "Too late to apply", "Other"]
CATEGORIES = {"startup": "Startup", "scaleup": "Scale-up", "bigtech": "Big tech",
              "corporate": "Corporate", "fund": "Fund", "imported": "Added from a link"}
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


def triage_summary() -> tuple[pd.DataFrame, list[tuple[int, str]]]:
    """The Triage queue (low scores included) and the header pills. Grouping every
    job takes ~0.3 s, so it is done once per data change, not on every click."""
    return _triage_summary(st.session_state.get("data_version", 0))


@st.cache_data(ttl=60, show_spinner=False)
def _triage_summary(version: int) -> tuple[pd.DataFrame, list[tuple[int, str]]]:
    df = _load_jobs(True, version)
    return triage_queue(df, include_low=True), header_counts(df)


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
    df["group"] = [job_group(company, title) for company, title in zip(df["company_id"], df["title"])]
    return df


# ------------------------------------------------- same job in several cities

# Gender markers: (m/f), (H/F), (x/f/m), M/W/D...
_GENDER = re.compile(r"\(?\b[mfhxwd](?:\s*/\s*[mfhxwd]){1,3}\b\)?", re.IGNORECASE)
# "Engineer - Paris" -> ("Engineer", "Paris"). A hyphen inside a word ("Full-stack") doesn't split.
_LAST_PART = re.compile(r"^(.*\S)\s*(?:\s[-–]\s?|[-–]\s|[|,/])\s*([^|,/–]+?)$")
_PLACE_WORDS = {"remote", "hybrid", "hq", "office", "based", "in"}
# City names that are also ordinary words in job titles.
_NOT_PLACES = {"enterprise", "mobile", "reading", "bath", "victoria", "apac"}


def _is_place(segment: str) -> bool:
    """'Paris', 'London, UK', 'Remote - France', '🇫🇷' -> True; 'Product', 'Dutch speaking' -> False."""
    words = [w for w in norm(segment).split() if w not in _PLACE_WORDS]
    if not words:
        return True  # only "Remote", a flag emoji...
    text = " ".join(words)
    if text in _NOT_PLACES:
        return False
    big_city = any(c["population"] >= 100_000 for c in CITY_INDEX.get(text, []))
    return big_city or text in COUNTRY_BY_NAME or text in REGION_BY_NAME or text in LOCATION_AREAS


def normalise_title(title: str) -> str:
    """'Security Engineer - Paris' and 'Security Engineer (London)' -> 'security engineer'.
    Drops gender markers, place suffixes and parentheses, accents and punctuation."""
    text = _GENDER.sub(" ", title or "")
    text = re.sub(r"\(([^()]*)\)", lambda m: " " if _is_place(m.group(1)) else f" {m.group(1)} ", text)
    # Peel place names off the end: "Engineer - Paris, France" -> "Engineer".
    while (m := _LAST_PART.match(text.strip())) and _is_place(m.group(2)):
        text = m.group(1)
    return norm(text) or norm(title)


def job_group(company_id: str, title: str) -> str:
    """Postings with the same group are the same job in different places."""
    return f"{company_id}|{normalise_title(title)}"


def _group_place(locations) -> str:
    """'Paris, France +2': the first posting's place, plus how many other places."""
    labels = []
    for loc in locations:
        labels += [p.label() for p in parse_location(loc)] or ([loc] if has(loc) else [])
    labels = list(dict.fromkeys(labels))
    if not labels:
        return "—"
    return labels[0] + (f" +{len(labels) - 1}" if len(labels) > 1 else "")


def merge_groups(df: pd.DataFrame) -> pd.DataFrame:
    """One row per job: postings of the same job in several cities become their
    best-scored posting, with `place` like 'Paris, France +2'. Postings with
    different statuses stay apart. Adds `group_keys`, `group_urls` and
    `group_locations` (every posting, best first) and `group_size`."""
    if df.empty:
        return df.assign(group_keys=[], group_urls=[], group_locations=[], group_size=[])
    lists = ["group_keys", "group_urls", "group_locations"]
    ordered = df.sort_values(["fit_score", "date"], ascending=[False, False], na_position="last")
    if "group_keys" not in ordered:  # not merged yet: each row is its own posting
        ordered = ordered.assign(group_keys=[(k,) for k in ordered["key"]],
                                 group_urls=[(u,) for u in ordered["url"]],
                                 group_locations=[(loc,) for loc in ordered["location"]])
    by = ["group", "status"]
    members = ordered.groupby(by, sort=False)[lists].agg(lambda col: sum(col, ()))
    out = ordered.drop(columns=lists).drop_duplicates(by).join(members, on=by)
    out["group_size"] = out["group_keys"].map(len)
    multi = out["group_size"] > 1
    out.loc[multi, "place"] = out.loc[multi, "group_locations"].map(_group_place)
    return out.loc[df.index[df.index.isin(out.index)]]  # keep the incoming order


_first, _last = (pd.Timestamp(f"{month}-01") for month in START_WINDOW)
FITS_START_HELP = (f"Hides jobs that start before {_first:%B %Y} or after {_last:%B %Y}. "
                   "Jobs whose posting gives no start date stay.")


def fits_start(jobs: pd.DataFrame) -> pd.Series:
    """The "Fits my start date" filter: keeps jobs starting in the window and
    jobs whose posting gives no start date (most of them)."""
    return jobs["start_timing"].isin(["good", "unknown"])


# Extra styles for the job cards. Every colour is a variable (--name), set per
# theme in THEMES below, so the cream and dark themes share one stylesheet.
CSS = """
<style>
/* Header: title on the left, counters on the right; wraps on narrow windows. */
.app-header {display:flex; flex-wrap:wrap; justify-content:space-between; align-items:flex-end;
             gap:.75rem 1.5rem; margin:-1.5rem 0 .25rem;}
.app-title {font-size:1.6rem; font-weight:700; line-height:1.2;}
.app-sub {opacity:.6; font-size:.82rem; margin-top:.2rem;}
.stats {display:flex; flex-wrap:wrap; gap:.5rem;}
.stat {border:1px solid var(--line); background:var(--paper-card); border-radius:.6rem; padding:.35rem .75rem;
       display:flex; align-items:baseline; gap:.4rem; white-space:nowrap;}
.stat b {font-size:1.15rem;}
.stat span {opacity:.65; font-size:.8rem;}
.stat.accent {border-color:rgba(var(--accent-rgb),.45); background:rgba(var(--accent-rgb),.09); color:var(--accent-text);}

/* Company logo: favicon or a coloured initial. */
.logo {width:20px; height:20px; border-radius:5px; vertical-align:middle; background:#fff; box-shadow:0 0 0 1px var(--shadow); object-fit:contain;}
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
[class*="st-key-row_"]:hover .jrow {background:var(--hover);}
.jrow.sel {background:var(--paper-card) !important; border-color:rgba(var(--accent-rgb),.45); box-shadow:0 1px 3px var(--shadow);}
.jrow.gone {opacity:.35;} .jrow.gone .rtitle {text-decoration:line-through;}
.rmain {min-width:0; flex:1;}
.rtitle {font-size:.86rem; font-weight:550; line-height:1.25; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;}
.rsub {font-size:.74rem; opacity:.6; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;}
.rtag {margin-left:.35rem; padding:0 .3rem; border-radius:.3rem; font-size:.68rem;
       background:rgba(var(--accent-rgb),.12); color:var(--accent-text); opacity:1;}
.rscore {flex:none; min-width:1.9rem; text-align:center; font-size:.78rem; font-weight:700;
         padding:.15rem .3rem; border-radius:.4rem;}
.rscore.big {min-width:2.8rem; font-size:1.15rem; padding:.45rem .4rem; border-radius:.6rem;}
.rscore.high {background:var(--high-bg); color:var(--high-fg);}
.rscore.mid  {background:var(--mid-bg); color:var(--mid-fg);}
.rscore.low  {background:var(--low-bg); color:var(--low-fg);}
.rscore.none {background:transparent; color:var(--none-fg);}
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
       border-radius:.6rem; background:var(--paper-card); border:1px solid var(--line-soft);}
.dfit.muted {font-size:.82rem; opacity:.6;}
.dreason {font-size:.86rem; line-height:1.45;}
.chips {margin-top:.4rem; display:flex; flex-wrap:wrap; gap:.3rem;}
.chip {font-size:.72rem; padding:.05rem .45rem; border-radius:.35rem;
       background:rgba(var(--accent-rgb),.1); color:var(--accent-text);}
.chip.ok {background:var(--high-bg); color:var(--high-fg);}
.chip.warn {background:var(--mid-bg); color:var(--mid-fg);}
.parts {flex-basis:100%; font-size:.72rem; opacity:.5; margin-top:.1rem;}
.dwarn {margin-top:.5rem; font-size:.78rem; color:var(--warn-text);}
.dlocs {margin-top:.6rem; font-size:.8rem;}
.dlocs ul {margin:.2rem 0 0; padding-left:1.1rem; columns:2; column-gap:1.5rem;}
.dlocs li {margin:0 0 .15rem;}
.dlocs a {color:var(--accent-text);}
.jdesc {font-size:.86rem; line-height:1.6; opacity:.88; margin-top:.6rem; padding-top:.9rem;
        border-top:1px solid var(--line-soft); overflow-wrap:anywhere; max-width:46rem;}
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
.pc-next {font-size:.76rem; margin-top:.3rem; color:var(--accent-text);}
.pc-next.overdue {color:var(--overdue); font-weight:600;}
.pc-contact {font-size:.74rem; opacity:.75; margin-top:.25rem;}
/* To apply: saved jobs not applied to yet, above the board. */
.st-key-to_apply {background:var(--paper-card); border:1px solid var(--line-soft); border-radius:.6rem;
                  padding:.25rem .5rem; margin-bottom:.6rem;}
[class*="st-key-row_ta_"] {flex:1 1 0; min-width:0;}
[class*="st-key-ta_applied_"] button {min-height:1.8rem; padding:0 .55rem; font-size:.78rem;}
.ta-due {font-size:.7rem; white-space:nowrap; opacity:.7;}
.ta-due.soon {color:var(--overdue); opacity:1; font-weight:600;}
.ta-due.passed {opacity:.45;}
.ta-kit {display:inline-block; min-width:6.2rem; text-align:center; font-size:.72rem; white-space:nowrap;
         padding:.1rem .45rem; border-radius:.35rem; background:rgba(var(--accent-rgb),.1); color:var(--accent-text);}
.ta-kit.none {background:none;}
.ta-kit.ready {background:var(--high-bg); color:var(--high-fg);}
.ta-kit.failed {background:var(--low-bg); color:var(--low-fg);}
.kit-state.failed {font-size:.82rem; color:var(--warn-text);}
.funnel {display:flex; flex-wrap:wrap; align-items:baseline; gap:.3rem .5rem; font-size:.82rem; margin:.1rem 0 .6rem;}
.funnel b {font-size:1rem;} .funnel .fstage span {opacity:.65; margin-left:.25rem;}
.funnel .frate {font-size:.72rem; opacity:.55;}
.funnel-table {font-size:.8rem; width:100%;} .funnel-table td, .funnel-table th {padding:.15rem .5rem; text-align:right;}
.funnel-table td:first-child, .funnel-table th:first-child {text-align:left;}
.pcard.sel .pc-title {color:var(--accent-text);}
/* Cards (pipeline, bordered containers) sit on a slightly lighter paper. */
[data-testid="stVerticalBlockBorderWrapper"]:has(> div > [class*="st-key-pcard_"]),
[class*="st-key-pcard_"], [class*="st-key-pane_"] {background:var(--paper-card);}
.app-title {color:var(--title); letter-spacing:-.01em;}
.alert-count {color:var(--alert);}
.undo-text {font-size:.85rem; opacity:.8;}
</style>
"""


THEMES = {
    # Cream is .streamlit/config.toml's look; dark is the same paper, at night.
    "Cream": {
        "streamlit": {"base": "light", "primaryColor": "#B5562B", "backgroundColor": "#FAF6EE",
                      "secondaryBackgroundColor": "#F1EADB", "textColor": "#2B2620", "borderColor": "#E3D9C6"},
        "css": {"paper-card": "#FFFCF6", "line": "#E3D9C6", "line-soft": "#EAE1D0", "accent-rgb": "181,86,43",
                "accent-text": "#8F4120", "shadow": "rgba(60,40,20,.08)", "hover": "rgba(120,90,50,.06)",
                "high-bg": "#DCEFD9", "high-fg": "#2F6B2A", "mid-bg": "#F8E6C4", "mid-fg": "#8A5A10",
                "low-bg": "#ECE6DA", "low-fg": "#7A7064", "none-fg": "#A39A8C", "warn-text": "#9A6212",
                "overdue": "#C0392B", "title": "#2B2620", "alert": "#A8461B"},
    },
    "Dark": {
        "streamlit": {"base": "dark", "primaryColor": "#D9743F", "backgroundColor": "#1E1B17",
                      "secondaryBackgroundColor": "#2A2621", "textColor": "#EDE6DA", "borderColor": "#3D372F"},
        "css": {"paper-card": "#26221D", "line": "#3D372F", "line-soft": "#35302A", "accent-rgb": "217,116,63",
                "accent-text": "#F0A57A", "shadow": "rgba(0,0,0,.35)", "hover": "rgba(255,240,220,.05)",
                "high-bg": "#24402A", "high-fg": "#A6DCA0", "mid-bg": "#4A3A1C", "mid-fg": "#F2C979",
                "low-bg": "#3A352E", "low-fg": "#BDB4A6", "none-fg": "#8A8174", "warn-text": "#F2C979",
                "overdue": "#FF8A7A", "title": "#EDE6DA", "alert": "#F0A57A"},
    },
}
DEFAULT_THEME = "Cream"
THEME_SETTING = "theme"


def current_theme() -> str:
    name = db.get_setting(THEME_SETTING, DEFAULT_THEME)
    return name if name in THEMES else DEFAULT_THEME


def set_theme(name: str) -> None:
    if name in THEMES:
        db.set_setting(THEME_SETTING, name)


def apply_theme() -> None:
    """Give Streamlit's own widgets the chosen theme's colours. config.toml only
    sets the starting (cream) theme, so the choice saved in the database is applied
    here. Streamlit sends the theme to the browser at the start of each run, so after
    a change the page runs once more to show it."""
    from streamlit import config
    wanted = THEMES[current_theme()]["streamlit"]
    changed = False
    for option, value in wanted.items():
        if config.get_option(f"theme.{option}") != value:
            config.set_option(f"theme.{option}", value)
            changed = True
    if changed and not st.session_state.get("_theme_rerun"):
        st.session_state._theme_rerun = True  # at most one extra run, whatever happens
        st.rerun()
    st.session_state._theme_rerun = False


def inject_css() -> None:
    colours = ";".join(f"--{name}:{value}" for name, value in THEMES[current_theme()]["css"].items())
    st.markdown(CSS.replace("<style>", f"<style>\n:root {{{colours}}}", 1), unsafe_allow_html=True)


def search_jobs(df: pd.DataFrame, query: str) -> pd.DataFrame:
    """Keep jobs that contain every word of the query (title, company, place or
    description). Words match from their start, so "AI" finds "AI" and "AI-driven"
    but not "maintain"."""
    words = [w for w in re.split(r"[\s,]+", (query or "").strip()) if w]
    if not words or df.empty:
        return df
    places = df["place"].fillna("")
    if "group_locations" in df:  # a merged job is found by any of its cities
        places = places + " " + df["group_locations"].map(lambda locs: " ".join(str(x) for x in locs if has(x)))
    text = (df["title"].fillna("") + " " + df["company"].fillna("") + " " + places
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


# "Later" keeps a job out of Triage for this many days; then it comes back by itself.
SNOOZE_DAYS = 7


def _now() -> pd.Timestamp:
    return pd.Timestamp.now(tz="UTC")  # tests replace it to make days pass


def snooze_end() -> str:
    """When a job put off with "Later" now comes back (UTC, as stored in the database)."""
    return (_now() + pd.Timedelta(days=SNOOZE_DAYS)).isoformat(timespec="seconds")


def snoozed(df: pd.DataFrame) -> pd.Series:
    """Jobs put off with "Later" whose date hasn't come yet."""
    until = pd.to_datetime(df["snoozed_until"], utc=True, format="ISO8601", errors="coerce")
    return until > _now()


def snooze_label(until) -> str:
    """'until 15 Dec', in your Mac's time zone."""
    when = pd.Timestamp(until).to_pydatetime().astimezone()
    return f"until {when.day} {when:%b}"


def triage_queue(df: pd.DataFrame, include_low: bool = False) -> pd.DataFrame:
    """Jobs waiting in Triage: open, not removed by the rules, not yet saved/applied/dismissed,
    not put off with "Later". A job posted in several cities counts once (see merge_groups).
    Without `include_low`, jobs on the low-score shelf are left out.
    Jobs the AI hasn't scored yet wait outside Triage (the header counts them
    as "waiting for a score"), so a big new feed can't flood it. Best score first."""
    queue = merge_groups(df[(df["closed"] == 0) & df["filtered_reason"].isna() & df["hidden_reason"].isna()
                            & (df["status"] == "new") & df["seen_at"].isna() & df["fit_score"].notna()
                            & ~snoozed(df)])
    if not include_low:
        queue = queue[~below_shelf(queue)]
    return triage_order(queue)


# Where a job is, best first, for breaking ties between equal scores.
AREA_RANK = {"home": 0, "vague": 1, "abroad": 2, "out": 3}  # home = Paris region or London


def triage_order(df: pd.DataFrame) -> pd.DataFrame:
    """Triage's "Best score" order. Many jobs share a score (several 82s...), so
    between equal scores: jobs that fit my start date first, then Paris region or
    London, then a place too vague to tell, then abroad; then the newest.
    A job listed in several cities counts as its best city."""
    if df.empty:
        return df
    places = df["group_locations"] if "group_locations" in df else df["location"].map(lambda loc: (loc,))
    area = [min(AREA_RANK[target_area(loc)] for loc in locations) for locations in places]
    ranked = df.assign(_misfit=~fits_start(df), _area=area)
    return ranked.sort_values(["fit_score", "_misfit", "_area", "date"], ascending=[False, True, True, False],
                              na_position="last").drop(columns=["_misfit", "_area"])


def header_counts(df: pd.DataFrame) -> list[tuple[int, str]]:
    """The header pills. Only jobs that are open and passed every rule count.
    A job posted in several cities counts once."""
    visible = merge_groups(df[(df["closed"] == 0) & df["filtered_reason"].isna() & df["hidden_reason"].isna()])
    everything = merge_groups(df)
    return [
        (len(triage_queue(df)), "to triage"),
        (int(((visible["fit_score"] >= 70) & (visible["status"] != "dismissed")).sum()), "strong (70+)"),
        (int((visible["status"] == "saved").sum()), "saved"),
        (int(everything["status"].isin(["applied", "interview", "offer"]).sum()), "applied"),
        (int(everything["status"].isin(["interview", "offer"]).sum()), "interviews"),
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
