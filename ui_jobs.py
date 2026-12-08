"""The Explore tab: filter panel on top, then the split view (ui_split.py)."""

import re

import pandas as pd
import streamlit as st

import db
from locations import SUGGESTIONS, matches
from scoring import CONTRACT_TYPES, ROLE_FAMILIES
from ui_common import ALL_STATUSES, CATEGORIES, FITS_START_HELP, WORK_MODES, fits_start, load_jobs, merge_groups
from ui_split import split_view, undo_bar

DATE_WINDOWS = {"Any time": None, "Last 24 hours": 1, "Last 7 days": 7, "Last 30 days": 30}
# One click picks which part of your pipeline you see.
STATUS_VIEWS = {
    "To review": ["new"],
    "Active": [s for s in ALL_STATUSES if s != "dismissed"],
    "Saved": ["saved"],
    "Applied+": ["applied", "interview", "offer"],
    "Dismissed": ["dismissed"],
    "All": ALL_STATUSES,
}

# Every filter widget's key starts with "f_" so "Reset filters" can clear them all.
FILTER_DEFAULTS = {
    "f_keywords": "", "f_locations": [], "f_companies": [], "f_roles": [], "f_contracts": [],
    "f_types": [], "f_modes": [], "f_min_score": 0, "f_window": "Any time",
    "f_status": "Active", "f_exclude": "", "f_in_description": False,
    "f_starred": False, "f_fits_start": False, "f_show_hidden": False, "f_show_filtered": False, "f_show_closed": False,
}


def reset_filters():
    for key, value in FILTER_DEFAULTS.items():
        st.session_state[key] = value


# --------------------------------------------------------------- presets

# One click sets these filters (every other filter goes back to its default).
BUILT_IN_PRESETS = [
    {"name": "Strong & fits start", "filters": {"f_min_score": 70, "f_fits_start": True}},
    {"name": "Paris AI roles", "filters": {"f_locations": ["Paris"], "f_roles": ["Product & AI build"]}},
    {"name": "New this week", "filters": {"f_window": "Last 7 days", "f_status": "To review"}},
    {"name": "Saved, to apply", "filters": {"f_status": "Saved"}},
]
PRESETS_SETTING = "explore_presets"  # your own presets, kept in the database


def user_presets() -> list[dict]:
    presets = db.get_setting(PRESETS_SETTING, [])
    return [p for p in presets if isinstance(p, dict) and p.get("name") and isinstance(p.get("filters"), dict)]


def apply_preset(filters: dict):
    reset_filters()
    for key, value in filters.items():
        if key in FILTER_DEFAULTS:
            st.session_state[key] = value


def save_preset():
    name = (st.session_state.get("preset_name") or "").strip()
    if not name:
        st.session_state.toast = "Give the preset a name first"
        return
    filters = {k: st.session_state[k] for k, v in FILTER_DEFAULTS.items() if st.session_state.get(k, v) != v}
    presets = [p for p in user_presets() if p["name"] != name] + [{"name": name, "filters": filters}]
    db.set_setting(PRESETS_SETTING, presets)
    st.session_state.preset_name = ""
    st.session_state.toast = f"Preset saved: {name}"


def delete_preset(index: int):
    presets = user_presets()
    if 0 <= index < len(presets):
        gone = presets.pop(index)
        db.set_setting(PRESETS_SETTING, presets)
        st.session_state.toast = f"Preset deleted: {gone['name']}"


def preset_bar():
    """A row of one-click presets, then 'Save current filters as a preset'."""
    mine = user_presets()
    with st.container(horizontal=True, wrap=True, gap="small", vertical_alignment="center", key="presets"):
        st.caption("Presets:", width="content")
        for i, preset in enumerate(BUILT_IN_PRESETS):
            st.button(preset["name"], key=f"preset_b{i}", on_click=apply_preset, args=(preset["filters"],))
        for i, preset in enumerate(mine):
            st.button(preset["name"], key=f"preset_u{i}", icon=":material/star:",
                      on_click=apply_preset, args=(preset["filters"],))
        with st.popover("Save", icon=":material/add:", help="Save the current filters as a one-click preset"):
            st.text_input("Preset name", key="preset_name", placeholder="e.g. London fintech")
            st.button("Save current filters", key="preset_save", type="primary", on_click=save_preset)
            if mine:
                st.caption("Your presets:")
                for i, preset in enumerate(mine):
                    st.button(f"Delete “{preset['name']}”", key=f"preset_del_{i}", icon=":material/delete:",
                              type="tertiary", on_click=delete_preset, args=(i,))


def split_terms(text: str) -> list[str]:
    """'deployment, AI product' -> ['deployment', 'ai product']"""
    return [t.strip().lower() for t in (text or "").split(",") if t.strip()]


# ------------------------------------------------------------- filter panel

def filter_panel(jobs: pd.DataFrame) -> dict:
    for key, value in FILTER_DEFAULTS.items():
        st.session_state.setdefault(key, value)

    preset_bar()
    with st.container(border=True, key="filters"):
        # The 3 filters you use most stay visible; the rest fold away.
        c1, c2, c3, c4 = st.columns([3, 3, 2, 0.5], vertical_alignment="bottom")
        c1.text_input("Keywords", key="f_keywords", icon=":material/search:",
                      placeholder="deployment, product, AI…",
                      help="Searches titles, companies and teams. Separate several words with commas: "
                           "a job matches if it contains any of them.")
        c2.multiselect("Locations", SUGGESTIONS, key="f_locations", accept_new_options=True,
                       placeholder="City, region, country, continent…",
                       help="Type any place and press Enter: Lyon, Île-de-France, Germany, Europe, "
                            "EMEA, Bay Area, Remote… A job matches if it is in any of them.")
        c3.slider("Min. fit score", 0, 100, key="f_min_score", step=5,
                  help="Jobs not scored yet are always shown, after the scored ones.")
        changed = sum(st.session_state[k] != v for k, v in FILTER_DEFAULTS.items())
        c4.button("", on_click=reset_filters, width="stretch", disabled=not changed,
                  icon=":material/restart_alt:", help="Clear every filter")

        more_active = sum(st.session_state[k] != FILTER_DEFAULTS[k] for k in MORE_FILTER_KEYS)
        with st.expander("More filters" + (f" · {more_active} active" if more_active else "")):
            m1, m2, m3 = st.columns(3)
            m1.multiselect("Companies", sorted(jobs["company"].unique(), key=str.lower), key="f_companies",
                           placeholder="Any company")
            m2.multiselect("Role family", list(ROLE_FAMILIES.values()), key="f_roles", placeholder="Any role")
            m3.multiselect("Contract", list(CONTRACT_TYPES.values()), key="f_contracts", placeholder="Any contract")
            m4, m5, m6 = st.columns(3)
            m4.multiselect("Company type", list(CATEGORIES.values()), key="f_types", placeholder="Any type")
            m5.multiselect("Work mode", list(WORK_MODES.values()), key="f_modes", placeholder="Any mode")
            m6.selectbox("Posted", list(DATE_WINDOWS), key="f_window")
            m7, m8 = st.columns(2)
            m7.text_input("Exclude words in the title", key="f_exclude", placeholder="sales, senior…",
                          help="Hide jobs whose title contains any of these words (comma-separated).")
            m7.checkbox("Also search keywords in job descriptions", key="f_in_description")
            m8.checkbox("⭐ Starred companies only", key="f_starred")
            m8.checkbox("Fits my start date", key="f_fits_start",
                        help=FITS_START_HELP)
            m8.checkbox("Show jobs hidden by the AI rules", key="f_show_hidden",
                        help="Jobs asking 3+ years, an unwanted contract, or outside tech/AI/data.")
            m8.checkbox("Show jobs removed by the pre-filter", key="f_show_filtered",
                        help="Senior titles, work-study contracts, jobs outside Europe, postings over a month old, "
                             "and jobs requiring a language other than French or English. Worth a look now and then.")
            m8.checkbox("Show closed jobs", key="f_show_closed")

    return {k: st.session_state[k] for k in FILTER_DEFAULTS}


MORE_FILTER_KEYS = ["f_companies", "f_roles", "f_contracts", "f_types", "f_modes", "f_window",
                    "f_exclude", "f_in_description", "f_starred", "f_fits_start", "f_show_hidden", "f_show_filtered",
                    "f_show_closed"]


def apply_filters(jobs: pd.DataFrame, f: dict) -> pd.DataFrame:
    view = jobs
    if not f["f_show_filtered"]:
        view = view[view["filtered_reason"].isna()]
    if not f["f_show_hidden"]:
        view = view[view["hidden_reason"].isna()]
    if not f["f_show_closed"]:
        view = view[view["closed"] == 0]

    keywords = split_terms(f["f_keywords"])
    if keywords:
        pattern = "|".join(re.escape(k) for k in keywords)
        text = view["title"] + " " + view["company"] + " " + view["department"].fillna("")
        if f["f_in_description"]:
            text = text + " " + view["description"].fillna("")
        view = view[text.str.contains(pattern, case=False, regex=True)]
    excluded = split_terms(f["f_exclude"])
    if excluded:
        view = view[~view["title"].str.contains("|".join(re.escape(e) for e in excluded), case=False)]

    if f["f_locations"]:
        terms = list(f["f_locations"])
        view = view[[matches(loc, rem, terms) for loc, rem in zip(view["location"], view["remote"])]]
    if f["f_companies"]:
        view = view[view["company"].isin(f["f_companies"])]
    if f["f_roles"]:
        view = view[view["role_label"].isin(f["f_roles"])]
    if f["f_contracts"]:
        view = view[view["contract_label"].isin(f["f_contracts"])]
    if f["f_types"]:
        view = view[view["category_label"].isin(f["f_types"])]
    if f["f_modes"]:
        wanted = {k for k, v in WORK_MODES.items() if v in f["f_modes"]}
        view = view[view["work_mode"].isin(wanted)]
    if f["f_min_score"]:
        # Unscored jobs and starred companies are never hidden by the score.
        view = view[view["fit_score"].isna() | (view["fit_score"] >= f["f_min_score"]) | view["starred"]]
    days = DATE_WINDOWS[f["f_window"]]
    if days:
        view = view[view["date"] >= pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=days)]
    view = view[view["status"].isin(STATUS_VIEWS[f["f_status"] or "Active"])]
    if f["f_starred"]:
        view = view[view["starred"]]
    if f["f_fits_start"]:
        view = view[fits_start(view)]
    return view


# ------------------------------------------------------------------ the tab

def render_jobs_tab():
    jobs = load_jobs(include_closed=True)
    filters = filter_panel(jobs)
    view = merge_groups(apply_filters(jobs, filters))  # a job listed in several cities is one row
    # How many jobs the AI rules hide with the same filters (to explain the counts).
    hidden = 0 if filters["f_show_hidden"] else int(
        merge_groups(apply_filters(jobs, {**filters, "f_show_hidden": True}))["hidden_reason"].notna().sum())

    bar = st.container(horizontal=True, wrap=True, gap="medium", vertical_alignment="center")
    bar.segmented_control("Status", list(STATUS_VIEWS), key="f_status", label_visibility="collapsed",
                          help="To review = jobs you haven't acted on. Active = everything but dismissed.")
    sort = bar.segmented_control("Sort by", ["Newest", "Best score"], default="Newest",
                                 key="sort", label_visibility="collapsed")
    scored = int(view["fit_score"].notna().sum())
    parts = [f"**{len(view):,} jobs**", f"{scored:,} scored", f"{len(view) - scored:,} waiting for a score"]
    if hidden:
        parts.append(f"{hidden:,} more hidden by the AI rules (see More filters)")
    bar.caption(" · ".join(p for p in parts if not p.startswith("0 ")))
    undo_bar("ex")  # "Dismissed: ... [Undo]" for 10 seconds after a Dismiss

    if view.empty:
        st.info("No job matches these filters. Try removing one, or click Reset.")
        return
    if sort == "Newest":
        view = view.sort_values("date", ascending=False)
    else:
        view = view.sort_values(["fit_score", "date"], ascending=[False, False], na_position="last")
    split_view(view.reset_index(drop=True), "ex", auto_advance=False)
