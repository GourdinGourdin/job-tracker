"""Companies in the dashboard: the "companies to check" reminder (header) and
the company health table (Settings → Companies)."""

import pandas as pd
import streamlit as st

import db
from ui_common import CATEGORIES, days_since, logo_url

# A company checked by hand comes back on the list this many days after "Checked".
CHECK_EVERY_DAYS = 14


def manual_companies(companies: pd.DataFrame) -> pd.DataFrame:
    """Watched companies with no feed (job system "manual"), with `days` since
    you last checked them. Never checked first, then the longest wait."""
    manual = companies[(companies["ats"] == "manual") & (companies["active"] == 1)].copy()
    manual["days"] = manual["last_manual_check"].map(days_since)
    return manual.sort_values(["days", "name"], ascending=[False, True], na_position="first")


def companies_to_check(companies: pd.DataFrame) -> pd.DataFrame:
    """Manual companies never checked, or checked CHECK_EVERY_DAYS or more days ago."""
    manual = manual_companies(companies)
    return manual[manual["days"].isna() | (manual["days"] >= CHECK_EVERY_DAYS)]


def manual_check_list(companies: pd.DataFrame, key: str) -> None:
    """One line per company: name, careers link, when you last looked, and a
    Checked button. `key` keeps the buttons apart when the list is shown twice."""
    for _, row in companies.iterrows():
        a, b, c = st.columns([3, 2, 1.4], vertical_alignment="center")
        when = ("never checked" if pd.isna(row["days"]) else "checked today" if row["days"] == 0
                else f"checked {int(row['days'])} days ago")
        a.markdown(f"**{row['name']}**  \n:gray[{CATEGORIES.get(row['category'], row['category'])} · {when}]")
        b.link_button("Careers page", row["careers_url"], icon=":material/open_in_new:")
        if c.button("Checked", key=f"checked_{key}_{row['id']}", icon=":material/check:"):
            db.mark_manual_check(row["id"])
            st.session_state.toast = f"{row['name']} checked. It comes back in {CHECK_EVERY_DAYS} days."
            st.rerun()


def to_check_button(companies: pd.DataFrame) -> None:
    """The header button "N companies to check", which opens the list. Hidden when none are due."""
    due = companies_to_check(companies)
    if due.empty:
        return
    label = f"{len(due)} compan{'y' if len(due) == 1 else 'ies'} to check"
    with st.popover(label, icon=":material/fact_check:", key="to_check"):
        st.caption(f"These careers sites have no feed the tool can read. Have a look, then click Checked: "
                   f"the company leaves this list for {CHECK_EVERY_DAYS} days.")
        manual_check_list(due, "pill")


def health_flag(row) -> str:
    """Short status: feed problems first, then "nothing relevant lately"."""
    if row["ats"] == "manual":
        return "Checked by hand"
    if row["ats"] == "imported":
        return "Added from links"
    if row["fail_streak"] >= 3:
        return "⚠️ Feed broken"
    if row["last_fetch_ok"] == 0:
        return "Failed last run"
    if pd.isna(row["last_fetch_ok"]):
        return "Not fetched yet"
    if row["relevant_recent"] == 0:
        return f"💤 Nothing relevant in {db.QUIET_DAYS} days"
    return "OK"


def health_table(companies: pd.DataFrame) -> pd.DataFrame:
    """The Settings → Companies table. `starred`, `active` and `domain` are the
    columns you can edit; the rest is read-only."""
    return pd.DataFrame({
        "id": companies["id"],
        "starred": companies["starred"].astype(bool),
        "active": companies["active"].astype(bool),
        "Logo": companies["domain"].map(logo_url),
        "Name": companies["name"],
        "domain": companies["domain"],
        "Type": companies["category"].map(CATEGORIES),
        "Job system": companies["ats"],
        "Open jobs": companies["open_jobs"].astype(int),
        "Kept": companies["kept"].astype(int),
        "Strong": companies["strong"].astype(int),
        "Last fetch OK": pd.to_datetime(companies["last_success"], utc=True, format="ISO8601"),
        "Failed runs in a row": companies["fail_streak"].astype(int),
        "Status": companies.apply(health_flag, axis=1),
        "Careers page": companies["careers_url"],
    })


HEALTH_COLUMNS = {
    "id": None,
    "starred": st.column_config.CheckboxColumn("⭐", help="Always shown, with a star badge"),
    "active": st.column_config.CheckboxColumn("Watch", help="Untick to stop watching"),
    "Logo": st.column_config.ImageColumn("", width=40),
    "domain": st.column_config.TextColumn("Website", help="e.g. mistral.ai. Used for the logo."),
    "Open jobs": st.column_config.NumberColumn(help="Jobs still online at this company"),
    "Kept": st.column_config.NumberColumn(help="Open jobs that passed your rules (place, seniority, contract)"),
    "Strong": st.column_config.NumberColumn(help="Open jobs that scored 70 or more and that you haven't dismissed"),
    "Last fetch OK": st.column_config.DatetimeColumn(format="distance",
                                                     help="When the tool last read this company's jobs without error"),
    "Failed runs in a row": st.column_config.NumberColumn(help="Daily runs in a row where the feed failed. "
                                                                "3 or more means the feed is probably broken."),
    "Status": st.column_config.TextColumn(help=f"💤 means no job that passed your rules and scored "
                                               f"{db.RELEVANT_SCORE}+ appeared in the last {db.QUIET_DAYS} days."),
    "Careers page": st.column_config.LinkColumn(display_text="Open ↗"),
}
HEALTH_READ_ONLY = ["Logo", "Name", "Type", "Job system", "Open jobs", "Kept", "Strong", "Last fetch OK",
                    "Failed runs in a row", "Status", "Careers page"]
