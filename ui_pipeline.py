"""The Pipeline tab: your applications as a board.

Saved → Applied → Interview are the main columns. Offer and Rejected fold
away below. Each card has a → button for the usual next move; the open
button shows the full detail pane (status, next step, notes) under the board.
"""

import html
from datetime import date

import pandas as pd
import streamlit as st

import application_kit
from ui_common import STATUS_LABELS, has, is_demo, logo_html, merge_groups, score_level
from ui_split import _act, _go, detail_pane, job_keys, kit_label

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


def _contact_html(job) -> str:
    """'Contact: Marie Dupont, Product lead (HEC alumni)' and 'Follow up by 12 Jan',
    in red once that date has passed."""
    parts = []
    name, role, how = (job.get(f) for f in ("contact", "contact_role", "contact_how"))
    if has(name) or has(role):
        who = ", ".join(str(x) for x in (name, role) if has(x))
        if has(how):
            who += f" ({how})"
        parts.append(f'<div class="pc-contact">👤 {html.escape(who)}</div>')
    when = pd.to_datetime(job.get("follow_up_date"), errors="coerce")
    if pd.notna(when):
        overdue = when.date() < date.today()
        text = f"Follow-up overdue: {when:%d %b}" if overdue else f"Follow up by {when:%d %b}"
        parts.append(f'<div class="pc-next{" overdue" if overdue else ""}">{text}</div>')
    return "".join(parts)


def by_urgency(group: pd.DataFrame) -> pd.DataFrame:
    """Nearest application deadline first; cards with no deadline after them,
    most recently moved first."""
    deadline = pd.to_datetime(group["apply_by"], errors="coerce")
    return (group.assign(_deadline=deadline)
            .sort_values(["_deadline", "status_updated_at"], ascending=[True, False], na_position="last")
            .drop(columns="_deadline"))


# ------------------------------------------------------------------ funnel

FUNNEL = ["saved", "applied", "interview", "offer"]


def _reached(apps: pd.DataFrame) -> dict[str, pd.Series]:
    """Which applications got at least as far as each stage. A rejected job
    counts as applied when it has an application date."""
    status = apps["status"]
    applied = status.isin(["applied", "interview", "offer"]) | ((status == "rejected") & apps["applied_at"].notna())
    return {"saved": pd.Series(True, index=apps.index), "applied": applied,
            "interview": status.isin(["interview", "offer"]), "offer": status == "offer"}


def funnel_counts(apps: pd.DataFrame) -> dict[str, int]:
    """How many applications reached each stage: saved → applied → interview → offer."""
    return {stage: int(hit.sum()) for stage, hit in _reached(apps).items()}


def conversion(counts: dict[str, int]) -> dict[str, int | None]:
    """Each stage as a % of the stage before it (None when the one before is empty)."""
    return {stage: (round(100 * counts[stage] / counts[prev]) if counts[prev] else None)
            for prev, stage in zip(FUNNEL, FUNNEL[1:])}


def _rate(value) -> str:
    return "–" if value is None else f"{value}%"


def funnel_html(apps: pd.DataFrame) -> str:
    if apps.empty:
        return '<div class="funnel">Your funnel appears here once you save a job.</div>'
    counts, rates = funnel_counts(apps), conversion(funnel_counts(apps))
    parts = []
    for stage in FUNNEL:
        if stage in rates:
            parts.append(f'<span class="frate">→ {_rate(rates[stage])} →</span>')
        parts.append(f'<span class="fstage"><b>{counts[stage]}</b><span>{STATUS_LABELS[stage].lower()}</span></span>')
    return f'<div class="funnel">{"".join(parts)}</div>'


def funnel_by_family_html(apps: pd.DataFrame) -> str:
    """One row per role family: counts, with the rate from the stage before."""
    head = "".join(f"<th>{STATUS_LABELS[s]}</th>" for s in FUNNEL)
    rows = []
    families = apps["role_label"].fillna("Not scored")
    for family in sorted(families.unique()):
        group = apps[families == family]
        counts, rates = funnel_counts(group), conversion(funnel_counts(group))
        cells = "".join(f"<td>{counts[s]}" + (f' <span class="frate">({_rate(rates[s])})</span>' if s in rates else "")
                        + "</td>" for s in FUNNEL)
        rows.append(f"<tr><td>{html.escape(str(family))}</td>{cells}</tr>")
    return f'<table class="funnel-table"><tr><th>Role family</th>{head}</tr>{"".join(rows)}</table>'


def _funnel(apps: pd.DataFrame):
    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        st.markdown(funnel_html(apps), unsafe_allow_html=True)
        st.space("stretch")
        by_family = st.toggle("By role family", key="funnel_by_family",
                              help="Which kinds of roles get answers")
    if by_family:
        st.markdown(funnel_by_family_html(apps), unsafe_allow_html=True)


# ------------------------------------------------------------------- cards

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
    demo = is_demo()  # next steps, contacts and follow-ups are private: hidden on a big screen
    if not demo and (has(job["next_step"]) or has(job["next_step_date"])):
        when = pd.to_datetime(job["next_step_date"], errors="coerce")
        overdue = pd.notna(when) and when.date() < date.today()
        due = "" if pd.isna(when) else f' · {when:%d %b}'
        step = html.escape(job["next_step"]) if has(job["next_step"]) else "Next step"
        lines.append(f'<div class="pc-next{" overdue" if overdue else ""}">→ {step}{due}</div>')
    contact = "" if demo else _contact_html(job)
    if contact:
        lines.append(contact)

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


# ----------------------------------------------------------------- to apply

URGENT_DAYS = 3  # the days left turn red at this many days or fewer


def days_left(apply_by) -> int | None:
    """Days until the application deadline (0 = today, negative = passed), None without one."""
    when = pd.to_datetime(apply_by, errors="coerce")
    return None if pd.isna(when) else (when.date() - date.today()).days


def to_apply_order(saved: pd.DataFrame) -> pd.DataFrame:
    """Nearest deadline first, then jobs with no deadline (best score first).
    Jobs whose deadline has passed or whose posting closed go last: nothing left to rush."""
    deadline = pd.to_datetime(saved["apply_by"], errors="coerce")
    today = pd.Timestamp(date.today())
    band = pd.Series(1, index=saved.index)  # no deadline
    band[deadline >= today] = 0
    band[(deadline < today) | saved["closed"].astype(bool)] = 2
    return (saved.assign(_band=band, _deadline=deadline)
            .sort_values(["_band", "_deadline", "fit_score"], ascending=[True, True, False], na_position="last")
            .drop(columns=["_band", "_deadline"]))


def due_html(apply_by, closed=False) -> str:
    """'12 days left', red at URGENT_DAYS or fewer; 'Deadline passed' or 'Posting closed' greyed."""
    if closed:
        return '<span class="ta-due passed">Posting closed</span>'
    left = days_left(apply_by)
    if left is None:
        return ""
    if left < 0:
        return '<span class="ta-due passed">Deadline passed</span>'
    text = "Due today" if left == 0 else f"{left} day{'s' if left != 1 else ''} left"
    return f'<span class="ta-due{" soon" if left <= URGENT_DAYS else ""}">{text}</span>'


def _to_apply_row(job):
    k = job["key"]
    selected = st.session_state.get("pl_cur") == k
    score = job["fit_score"]
    badge = (f'<span class="rscore {score_level(score)}">{int(score)}</span>' if pd.notna(score)
             else '<span class="rscore none">·</span>')
    sub = html.escape(f'{job["company"]} · {job["place"]}')
    with st.container(horizontal=True, vertical_alignment="center", gap="small", key=f"tarow_{k}"):
        with st.container(key=f"row_ta_{k}"):
            st.markdown(
                f'<div class="ta-row jrow{" sel" if selected else ""}">{logo_html(job["domain"], job["company"])}'
                f'<div class="rmain"><div class="rtitle">{html.escape(job["title"])}</div>'
                f'<div class="rsub">{sub}</div></div>'
                f'<div class="rside">{badge}{due_html(job["apply_by"], job["closed"])}</div></div>',
                unsafe_allow_html=True)
            # An invisible button covers the row: a click opens the job below the board.
            st.button(" ", key=f"rowbtn_ta_{k}", on_click=_go, args=("pl", k))
        keys = job_keys(job)
        kit_label(keys, application_kit.kit_state(keys, job["notes"]), compact=True)
        st.button("Applied", icon=":material/check_circle:", key=f"ta_applied_{k}",
                  help="You sent the application: move it to Applied",
                  on_click=_act, args=("pl", job_keys(job), f"{job['title']} · {job['company']}", "applied",
                                       None, None))


def _to_apply(apps: pd.DataFrame):
    """Saved jobs you haven't applied to yet, the most urgent first."""
    saved = to_apply_order(apps[apps["status"] == "saved"])
    if saved.empty:
        return
    st.markdown(f'<div class="pcol-head">To apply <span>{len(saved)}</span></div>', unsafe_allow_html=True)
    with st.container(key="to_apply", gap="xsmall"):
        for _, job in saved.iterrows():
            _to_apply_row(job)


def render_pipeline_tab(all_jobs: pd.DataFrame):
    apps = merge_groups(all_jobs[all_jobs["status"].isin(BOARD + FOLDED)])  # a job in several cities: one card
    if apps.empty:
        st.info("No applications yet. In Triage or Explore, click **Save** or **Applied** on a job to add it here. Your funnel (saved → applied → interview → offer) will show here too.")
        return
    apps = apps.sort_values("status_updated_at", ascending=False)
    _to_apply(apps)
    _funnel(apps)

    columns = st.columns(len(BOARD), gap="small")
    for col, status in zip(columns, BOARD):
        group = by_urgency(apps[apps["status"] == status])
        with col:
            st.markdown(f'<div class="pcol-head">{STATUS_LABELS[status]} <span>{len(group)}</span></div>',
                        unsafe_allow_html=True)
            for _, job in group.iterrows():
                _card(job)
            if group.empty:
                st.markdown('<div class="pcol-empty">Nothing here yet</div>', unsafe_allow_html=True)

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
