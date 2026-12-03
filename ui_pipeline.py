"""The Pipeline tab: your applications as a board.

Saved → Applied → Interview are the main columns. Offer and Rejected fold
away below. Each card has a → button for the usual next move; the open
button shows the full detail pane (status, next step, notes) under the board.
"""

import html
from datetime import date

import pandas as pd
import streamlit as st

from ui_common import STATUS_LABELS, has, logo_html, merge_groups, score_level
from ui_split import _act, _go, detail_pane, job_keys

BOARD = ["saved", "applied", "interview"]
FOLDED = ["offer", "rejected"]
NEXT_STAGE = {"saved": "applied", "applied": "interview", "interview": "offer"}


def _days_in_stage(job) -> str:
    when = pd.to_datetime(job["status_updated_at"], utc=True, errors="coerce")
    if pd.isna(when):
        return ""
    days = (pd.Timestamp.now(tz="UTC") - when).days
    return "today" if days < 1 else f"{days} d in stage"


def _deadline_html(job) -> str:
    """'Apply by 15 Jan 2027'. Red once the date has passed, while you still
    have to apply (on a Saved card). After applying, it is just a reminder."""
    when = pd.to_datetime(job["apply_by"], errors="coerce")
    if pd.isna(when):
        return ""
    overdue = when.date() < date.today() and job["status"] == "saved"
    text = f"Deadline passed: {when:%d %b %Y}" if overdue else f"Apply by {when:%d %b %Y}"
    return f'<div class="pc-next{" overdue" if overdue else ""}">{text}</div>'


def by_urgency(group: pd.DataFrame) -> pd.DataFrame:
    """Nearest application deadline first; cards with no deadline after them,
    most recently moved first."""
    deadline = pd.to_datetime(group["apply_by"], errors="coerce")
    return (group.assign(_deadline=deadline)
            .sort_values(["_deadline", "status_updated_at"], ascending=[True, False], na_position="last")
            .drop(columns="_deadline"))


def _card(job):
    k = job["key"]
    score = job["fit_score"]
    badge = (f'<span class="rscore {score_level(score)}">{int(score)}</span>' if pd.notna(score) else "")
    lines = [f'<div class="pc-head">{logo_html(job["domain"], job["company"])}'
             f'<span class="pc-company">{html.escape(job["company"])}</span>{badge}</div>',
             f'<div class="pc-title"><a href="{html.escape(job["url"])}" target="_blank">{html.escape(job["title"])}</a></div>']
    meta = [_days_in_stage(job)]
    if job["closed"]:
        meta.append("⚠ posting closed")
    lines.append(f'<div class="pc-meta">{" · ".join(m for m in meta if m)}</div>')
    deadline = _deadline_html(job)
    if deadline:
        lines.append(deadline)
    if has(job["next_step"]) or has(job["next_step_date"]):
        when = pd.to_datetime(job["next_step_date"], errors="coerce")
        overdue = pd.notna(when) and when.date() < date.today()
        due = "" if pd.isna(when) else f' · {when:%d %b}'
        step = html.escape(job["next_step"]) if has(job["next_step"]) else "Next step"
        lines.append(f'<div class="pc-next{" overdue" if overdue else ""}">→ {step}{due}</div>')

    selected = st.session_state.get("pl_cur") == k
    with st.container(border=True, key=f"pcard_{k}"):
        st.markdown(f'<div class="pcard{" sel" if selected else ""}">{"".join(lines)}</div>', unsafe_allow_html=True)
        with st.container(horizontal=True, gap="xsmall", horizontal_alignment="right"):
            st.button("", icon=":material/open_in_full:", key=f"pl_open_{k}", help="Details, next step, notes",
                      on_click=_go, args=("pl", k))
            nxt = NEXT_STAGE.get(job["status"])
            if nxt:
                st.button(STATUS_LABELS[nxt], icon=":material/arrow_forward:", key=f"pl_next_{k}",
                          help=f"Move to {STATUS_LABELS[nxt]}",
                          on_click=_act, args=("pl", job_keys(job), f"{job['title']} · {job['company']}", nxt, None, None))


def render_pipeline_tab(all_jobs: pd.DataFrame):
    apps = merge_groups(all_jobs[all_jobs["status"].isin(BOARD + FOLDED)])  # a job in several cities: one card
    if apps.empty:
        st.info("No applications yet. In Triage or Explore, click **Save** or **Applied** on a job to add it here.")
        return
    apps = apps.sort_values("status_updated_at", ascending=False)

    columns = st.columns(len(BOARD), gap="small")
    for col, status in zip(columns, BOARD):
        group = by_urgency(apps[apps["status"] == status])
        with col:
            st.markdown(f'<div class="pcol-head">{STATUS_LABELS[status]} <span>{len(group)}</span></div>',
                        unsafe_allow_html=True)
            for _, job in group.iterrows():
                _card(job)
            if group.empty:
                st.caption("Nothing here.")

    folded = st.columns(len(FOLDED), gap="small")
    for col, status in zip(folded, FOLDED):
        group = by_urgency(apps[apps["status"] == status])
        with col.expander(f"{STATUS_LABELS[status]} · {len(group)}"):
            for _, job in group.iterrows():
                _card(job)

    cur = st.session_state.get("pl_cur")
    match = apps[apps["key"] == cur]
    if len(match):
        st.markdown('<div class="pcol-head" style="margin-top:1rem">Details</div>', unsafe_allow_html=True)
        with st.container(border=True, key="pane_pl"):
            detail_pane(match.iloc[0], "pl", None)
