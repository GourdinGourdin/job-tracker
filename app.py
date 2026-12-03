"""The dashboard.

Start it with:   uv run streamlit run app.py
Then open http://localhost:8501 in your browser.

Streamlit reruns this whole file from top to bottom every time you click
something. So the code reads like a simple script: load data, draw it.
The Triage and Explore tabs live in ui_jobs.py; shared helpers in ui_common.py.
"""

import re
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

import db
from fetchers import FETCHERS
from models import Company
from ui_common import (CATEGORIES, FITS_START_HELP, below_shelf, days_since, fits_start, header_counts, inject_css,
                       load_jobs, logo_url, merge_groups, search_jobs, triage_queue)
from ui_add import add_job_popover, show_added_job
from ui_jobs import render_jobs_tab
from ui_pipeline import render_pipeline_tab
from ui_split import split_view
from ui_status import last_update_html

st.set_page_config(page_title="Job Tracker", page_icon="🎯", layout="wide")
db.init_db()
inject_css()
if "toast" in st.session_state:  # set by an action during the previous click
    st.toast(st.session_state.pop("toast"), icon=":material/check:")

PROFILE_DIR = Path(__file__).parent / "data" / "profile"

# ------------------------------------------------------------------- header

runs = db.runs_dataframe(limit=1)
last_run = runs.iloc[0]["finished_at"] if len(runs) else None
progress = db.count_scoring_progress()
all_jobs = load_jobs(include_closed=True)

def fetched_ago(iso_text) -> str:
    """'Jobs fetched 3 hours ago (yesterday 23:18)' in your Mac's time zone."""
    if not iso_text:
        return "Jobs never fetched: go to Settings → Update jobs"
    when = datetime.fromisoformat(iso_text).astimezone()  # UTC -> local time
    hours = (datetime.now().astimezone() - when).total_seconds() / 3600
    age = "just now" if hours < 1 else f"{int(hours)} h ago" if hours < 48 else f"{int(hours // 24)} days ago"
    return f"Jobs fetched {age} ({when:%d %b, %H:%M})"


to_score = progress["pending"]
queue = triage_queue(all_jobs, include_low=True)  # Triage applies the low-score shelf itself
pills = "".join(f'<div class="stat{" accent" if i == 0 else ""}"><b>{value:,}</b><span>{label}</span></div>'
                for i, (value, label) in enumerate(header_counts(all_jobs)))
scoring_note = f" · {to_score:,} jobs waiting for a score" if to_score else ""
st.markdown(
    f'<div class="app-header"><div><div class="app-title">🎯 Job Tracker</div>'
    f'<div class="app-sub">{last_update_html(db.last_finished_run())} · {sum(c['ats'] != 'imported' for c in db.active_companies())} companies watched{scoring_note}</div></div>'
    f'<div class="stats">{pills}</div></div>',
    unsafe_allow_html=True,
)

# on_change="rerun" makes tabs lazy: only the open tab runs (faster).
tab_triage, tab_pipeline, tab_explore, tab_settings = st.tabs(
    [":material/inbox: Triage", ":material/view_kanban: Pipeline", ":material/search: Explore",
     ":material/settings: Settings"],
    key="main_tab", on_change="rerun",
)

# =================================================================== TRIAGE

def update_jobs_button(key: str):
    if st.button("Update jobs now", icon=":material/refresh:", key=key,
                 help="Fetches every company's jobs, then scores new ones (can take a while)."):
        from run_daily import run  # imported here so the dashboard starts fast

        with st.status("Fetching and scoring jobs...", expanded=True) as status_box:
            result = run(log=status_box.write)
            status_box.update(label=f"Done: {result['jobs_new']} new jobs", state="complete")
        st.session_state.pop("triage_keys", None)


def caught_up():
    st.markdown(f'<div class="empty"><div class="empty-big">All caught up ✓</div>'
                f'<div>{fetched_ago(last_run)}. The next update runs automatically tomorrow at 07:30.</div></div>',
                unsafe_allow_html=True)
    with st.container(horizontal=True, gap="small"):
        update_jobs_button("update_caught_up")
        add_job_popover("caught_up")
    saved = merge_groups(all_jobs[(all_jobs["status"] == "saved") & (all_jobs["closed"] == 0)])
    if len(saved):
        st.markdown("**Saved but not applied yet**, best fit first:")
        for _, job in saved.sort_values("fit_score", ascending=False).head(5).iterrows():
            st.markdown(f"- [{job['title']}]({job['url']}) · {job['company']}"
                        + (f" · fit {int(job['fit_score'])}" if pd.notna(job["fit_score"]) else ""))


if tab_triage.open:
    with tab_triage:
        show_added_job()  # a job you just added: say so and select it
        # The list is frozen when you open it, so jobs don't jump around while
        # you work. Refresh picks up jobs that arrived since.
        # It holds every posting, so a job listed in several cities stays one row.
        queue_keys = [k for keys in queue["group_keys"] for k in keys]
        if "triage_keys" not in st.session_state:
            st.session_state.triage_keys = queue_keys
        by_key = all_jobs.set_index("key", drop=False)
        # Keep jobs still waiting, plus the ones you handled (shown struck/tagged);
        # drop jobs cut by a rule or closed since the list was built.
        handled = set(all_jobs.loc[all_jobs["status"] != "new", "key"])
        waiting = set(queue_keys)
        snapshot = [k for k in st.session_state.triage_keys if k in waiting or k in handled]
        view = merge_groups(by_key.loc[snapshot].reset_index(drop=True))
        triage_sort = st.session_state.get("triage_sort") or "Best score"
        if triage_sort == "Newest":
            view = view.sort_values("date", ascending=False)
        else:
            view = view.sort_values(["fit_score", "date"], ascending=[False, False], na_position="last")
        # Low-score shelf: hide jobs still waiting that scored below the bar, unless
        # the toggle is on. Jobs you already acted on stay visible.
        low = below_shelf(view) & (view["status"] == "new")
        n_low = int(low.sum())
        show_low = st.session_state.get("triage_show_low", False)
        if not show_low:
            view = view[~low]
        if st.session_state.get("triage_fits_start", False):
            view = view[fits_start(view)]
        view = view.reset_index(drop=True)
        left = int(((view["status"] == "new") & view["seen_at"].isna()).sum()) if len(view) else 0
        in_list = set(snapshot)
        arrived = sum(not in_list.intersection(keys) for keys in queue["group_keys"])

        if view.empty and not n_low:
            caught_up()
        else:
            query = st.session_state.get("triage_search", "")
            found = search_jobs(view, query).reset_index(drop=True)
            with st.container(horizontal=True, vertical_alignment="center", gap="small"):
                st.text_input("Search", key="triage_search", icon=":material/search:",
                              placeholder="Search keywords: data, LLM, Paris…",
                              label_visibility="collapsed", width=260)
                st.segmented_control("Sort", ["Best score", "Newest"], default="Best score",
                                     key="triage_sort", label_visibility="collapsed")
                st.markdown(f"**{len(found):,} match{'es' if len(found) != 1 else ''}**" if query.strip()
                            else f"**{left:,} left to look at**")
                if n_low:
                    st.toggle(f"Show {n_low} lower scores", key="triage_show_low",
                              help="Jobs scoring under 55. Hiding them changes nothing in your data.")
                st.toggle("Fits my start date", key="triage_fits_start",
                          help=FITS_START_HELP)
                st.space("stretch")
                add_job_popover("toolbar")
                if st.button(f"Refresh · {arrived} new" if arrived else "Refresh", icon=":material/sync:",
                             type="tertiary", key="triage_refresh",
                             help="Rebuild the list: drops what you've handled, adds new jobs."):
                    st.session_state.pop("triage_keys")
                    st.session_state.pop("tr_cur", None)
                    st.session_state.tr_idx = 0
                    st.rerun()
            if found.empty and not query.strip():
                caught_up()
            elif found.empty:
                st.markdown(f'<div class="empty"><div class="empty-big">No job matches “{query.strip()}”</div>'
                            "Try fewer or shorter words. Every word must appear in the title, company, "
                            "place or description.</div>", unsafe_allow_html=True)
            else:
                if left == 0 and not query.strip():
                    caught_up()
                split_view(found, "tr", auto_advance=True)

# ================================================================== EXPLORE

if tab_explore.open:
    with tab_explore:
        render_jobs_tab()

# ================================================================= PIPELINE

if tab_pipeline.open:
    with tab_pipeline:
        render_pipeline_tab(all_jobs)

# ================================================================= SETTINGS

if tab_settings.open:
    with tab_settings:
        tab_profile, tab_companies = st.tabs([":material/person: Profile & scoring", ":material/apartment: Companies"])

    with tab_companies:
        companies = db.companies_dataframe()

        def feed_status(row) -> str:
            if row["ats"] == "manual":
                return "Manual check"
            if row["ats"] == "imported":
                return "Added from links"
            if row["fail_streak"] >= 3:
                return "⚠️ Feed broken"
            if row["last_fetch_ok"] == 0:
                return "Failed last run"
            if row["last_fetch_ok"] == 1:
                return "OK"
            return "Not fetched yet"

        st.subheader("Watched companies")
        company_table = pd.DataFrame({
            "id": companies["id"],
            "starred": companies["starred"].astype(bool),
            "active": companies["active"].astype(bool),
            "Logo": companies["domain"].map(logo_url),
            "Name": companies["name"],
            "domain": companies["domain"],
            "Type": companies["category"].map(CATEGORIES),
            "Job system": companies["ats"],
            "Open jobs": companies["open_jobs"],
            "Feed": companies.apply(feed_status, axis=1),
            "Careers page": companies["careers_url"],
        })
        st.data_editor(
            company_table,
            column_config={
                "id": None,
                "starred": st.column_config.CheckboxColumn("⭐", help="Always shown, with a star badge"),
                "active": st.column_config.CheckboxColumn("Watch", help="Untick to stop watching"),
                "Logo": st.column_config.ImageColumn("", width=40),
                "domain": st.column_config.TextColumn("Website", help="e.g. mistral.ai. Used for the logo."),
                "Careers page": st.column_config.LinkColumn(display_text="Open ↗"),
            },
            disabled=["Logo", "Name", "Type", "Job system", "Open jobs", "Feed", "Careers page"],
            hide_index=True,
            width="stretch",
            height=420,
            key="companies_editor",
        )
        company_changes = st.session_state["companies_editor"]["edited_rows"]
        if st.button("Save company changes", type="primary", disabled=not company_changes):
            for row_index, fields in company_changes.items():
                row = company_table.loc[int(row_index)]
                db.update_company_flags(
                    row["id"],
                    starred=fields.get("starred", row["starred"]),
                    active=fields.get("active", row["active"]),
                )
                if "domain" in fields:
                    db.update_company_domain(row["id"], (fields["domain"] or "").strip().lower())
            st.success("Saved.")
            st.rerun()

        st.subheader("Check manually")
        st.caption("These career sites have no feed the tool can read yet. Open them now and then, "
                   "then click Checked so you know when you last looked.")
        manual = companies[(companies["ats"] == "manual") & (companies["active"] == 1)].copy()
        manual["days"] = manual["last_manual_check"].map(days_since)
        manual = manual.sort_values("days", ascending=False, na_position="first")
        for _, row in manual.iterrows():
            a, b, c, d = st.columns([3, 2, 2, 1])
            a.write(f"**{row['name']}** · {CATEGORIES.get(row['category'], row['category'])}")
            b.link_button("Careers page ↗", row["careers_url"])
            c.write("Never checked" if pd.isna(row["days"]) else f"Checked {int(row['days'])} days ago")
            if d.button("Checked", key=f"checked_{row['id']}"):
                db.mark_manual_check(row["id"])
                st.rerun()

        st.subheader("Add a company")
        with st.form("add_company", clear_on_submit=True):
            f1, f2, f3 = st.columns(3)
            name = f1.text_input("Name")
            category = f2.selectbox("Type", list(CATEGORIES), format_func=CATEGORIES.get)
            ats = f3.selectbox("Job system", list(FETCHERS) + ["manual"],
                               help="Look at the URL of a job on their site: jobs.ashbyhq.com/<id>, "
                                    "jobs.lever.co/<id>, boards.greenhouse.io/<id>, apply.workable.com/<id>")
            g1, g2, g3 = st.columns([1, 2, 1])
            ats_id = g1.text_input("Id in that job system", help="The <id> part of the URL")
            careers_url = g2.text_input("Careers page URL")
            starred = g3.checkbox("⭐ Star")
            domain = st.text_input("Website (for the logo)", placeholder="mistral.ai")
            if st.form_submit_button("Add company"):
                if not name or not careers_url or (ats != "manual" and not ats_id):
                    st.error("Please fill in the name, the careers page, and the id (unless the job system is manual).")
                else:
                    try:
                        found = len(FETCHERS[ats](ats_id)) if ats != "manual" else None
                    except Exception as error:
                        st.error(f"Could not read that feed: {error}")
                    else:
                        company_id = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
                        db.add_company(Company(id=company_id, name=name, category=category, ats=ats,
                                               ats_id=ats_id or None, careers_url=careers_url, starred=starred,
                                               domain=domain.strip().lower() or None))
                        st.success(f"Added {name}" + (f": {found} jobs found, they appear after the next run." if found is not None else "."))

    # ------------------------------------------------------- profile & scoring

    with tab_profile:
        left, right = st.columns(2)

        with left:
            st.subheader("Your profile")
            st.caption("The AI reads these to score each job. With the local model (default) "
                       "they never leave this Mac.")
            PROFILE_DIR.mkdir(parents=True, exist_ok=True)
            cv_path = PROFILE_DIR / "cv.pdf"
            if cv_path.exists():
                st.write(f"CV on file, uploaded {datetime.fromtimestamp(cv_path.stat().st_mtime):%d %b %Y}.")
            uploaded = st.file_uploader("Upload your CV (PDF)", type="pdf")
            if uploaded is not None:
                cv_path.write_bytes(uploaded.getvalue())
                st.success("CV saved.")

            brief_path = PROFILE_DIR / "brief.md"
            brief = st.text_area(
                "Your brief: what you want and don't want (5 to 10 lines)",
                value=brief_path.read_text() if brief_path.exists() else "",
                height=220,
                placeholder="e.g. I want roles mixing business and AI: solutions, deployment, strategy & ops, "
                            "AI product. I enjoy... I don't want pure sales, pure software engineering...",
            )
            if st.button("Save brief"):
                brief_path.write_text(brief)
                st.success("Brief saved.")

            dismissed = all_jobs[all_jobs["status"] == "dismissed"].sort_values("first_seen", ascending=False)
            st.subheader("Recent dismissals")
            if dismissed.empty:
                st.caption("None yet. The last 20 reasons will guide the AI scoring.")
            else:
                st.dataframe(dismissed[["title", "company", "dismiss_reason"]].head(20), hide_index=True, width="stretch")

        with right:
            st.subheader("Update jobs")
            st.caption("Fetches every company's jobs, then scores new ones for up to 60 minutes.")
            if st.button("Run now", type="primary"):
                from run_daily import run  # imported here so the dashboard starts fast

                with st.status("Fetching and scoring jobs...", expanded=True) as status_box:
                    stats = run(log=status_box.write)
                    status_box.update(label=f"Done: {stats['jobs_new']} new jobs", state="complete")

            st.subheader("AI scoring")
            p1, p2, p3 = st.columns(3)
            p1.metric("Scored", progress["scored"])
            p2.metric("Waiting", progress["pending"])
            p3.metric("Hidden by rules", progress["hidden"])
            how_many = st.number_input("Jobs to score now", min_value=1, max_value=2000, value=50, step=50,
                                       help="Best first: starred companies, then Paris, France, Europe...")
            b1, b2 = st.columns(2)
            if b1.button("Score now"):
                from scoring import score_pending

                with st.status(f"Scoring up to {how_many} jobs...", expanded=True) as status_box:
                    try:
                        result = score_pending(max_jobs=int(how_many), log=status_box.write)
                        status_box.update(label=f"Scored {result['scored']} jobs", state="complete")
                    except Exception as error:
                        status_box.update(label=f"Scoring failed: {error}", state="error")
            if b2.button("Rescore everything", help="Use after editing your brief or CV. Scores every open job again."):
                db.clear_scores()
                st.success("All scores cleared. Click Score now, or wait for the next daily run.")

            st.subheader("Recent runs")
            history = db.runs_dataframe(limit=10)
            if history.empty:
                st.caption("No runs yet.")
            else:
                st.dataframe(
                    history[["started_at", "companies_ok", "companies_failed", "jobs_seen", "jobs_new",
                             "jobs_closed", "jobs_scored", "tokens_used"]],
                    hide_index=True, width="stretch",
                )
                with st.expander("Log of the last run"):
                    st.text(history.iloc[0]["log"] or "")
