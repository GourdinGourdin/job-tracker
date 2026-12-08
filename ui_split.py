"""The split view shared by Triage and Explore.

Left: a thin list of jobs (logo, title, company, score), 25 per page.
Right: the selected job's details, actions and description.

Click a row to open it: just looking changes nothing. Save, Applied,
Later and Dismiss are what take a job out of Triage (and jump to the next one).

Each view has a `prefix` ("tr" for Triage, "ex" for Explore) so its widgets
and its "current job" never mix with the other view's.
"""

import html
import json
import re
import time
from datetime import date

import pandas as pd
import streamlit as st

import application_kit
import db
from prefilter import is_vie_or_graduate
from locations import short_label
from ui_common import (ALL_STATUSES, CATEGORIES, DISMISS_REASONS, PIPELINE_STATUSES, SNOOZE_DAYS, STATUS_LABELS,
                       WORK_MODES, ago, bump_data, has, is_demo, logo_html, score_level, snooze_end, snooze_label,
                       snoozed)

LIST_PAGE = 25
PANE_HEIGHT = 620
STATUS_DONE = {"saved": "Saved", "applied": "Applied", "dismissed": "Dismissed", "new": "Restored"}
UNDO_SECONDS = 10
_clock = time.monotonic  # tests replace it to make time pass


# ------------------------------------------------------------------- state

def _go(prefix: str, key: str):
    st.session_state[f"{prefix}_cur"] = key


def _remember_for_undo(prefix: str, job_keys, title: str, label: str):
    """Keep the job as it is now, for the Undo bar ('<label>: <title>  [Undo]')."""
    st.session_state[f"undo_{prefix}_job"] = {
        "snapshot": db.status_snapshot(job_keys), "title": title, "label": label,
        "key": st.session_state.get(f"{prefix}_cur"), "until": _clock() + UNDO_SECONDS}


def _act(prefix: str, job_keys, title: str, status: str, reason: str | None, next_key: str | None):
    """`job_keys`: one key, or every posting of a job listed in several cities."""
    if status == "dismissed":
        _remember_for_undo(prefix, job_keys, title, "Dismissed")
    db.set_status(job_keys, status, dismiss_reason=reason)
    if status == "saved":
        application_kit.draft_in_background(job_keys)  # ready by the time you open it
    bump_data()
    st.session_state.toast = f"{STATUS_DONE.get(status, STATUS_LABELS.get(status, status))}: {title}"
    if next_key:
        st.session_state[f"{prefix}_cur"] = next_key


def _later(prefix: str, job_keys, title: str, next_key: str | None):
    """Put a job off for SNOOZE_DAYS days: it leaves Triage, then comes back by itself.
    Its status stays "new" and it is not marked as seen."""
    until = snooze_end()
    label = f"Later, {snooze_label(until)}"
    _remember_for_undo(prefix, job_keys, title, label)
    db.snooze(job_keys, until)
    bump_data()
    st.session_state.toast = f"{label}: {title}"
    if next_key:
        st.session_state[f"{prefix}_cur"] = next_key


def _unsnooze(job_keys, title: str):
    """End a Later early: the job is back in Triage now."""
    db.snooze(job_keys, None)
    bump_data()
    st.session_state.toast = f"Back in Triage: {title}"


def _undo(prefix: str):
    pending = st.session_state.pop(f"undo_{prefix}_job", None)
    if not pending:
        return
    db.restore_status(pending["snapshot"])
    bump_data()
    st.session_state.toast = f"Back: {pending['title']}"
    if pending["key"]:
        st.session_state[f"{prefix}_cur"] = pending["key"]


@st.fragment(run_every=1)
def undo_bar(prefix: str):
    """'Dismissed: <job>  [Undo]' for UNDO_SECONDS after a Dismiss or a Later. Ticks every second
    on its own, and reruns the whole page once the time is up so the ticking stops."""
    pending = st.session_state.get(f"undo_{prefix}_job")
    if not pending:
        return
    left = pending["until"] - _clock()
    if left <= 0:
        st.session_state.pop(f"undo_{prefix}_job", None)
        st.rerun(scope="app")
    with st.container(horizontal=True, vertical_alignment="center", gap="small", key=f"undobar_{prefix}"):
        st.markdown(f'<span class="undo-text">{html.escape(pending.get("label", "Dismissed"))}: '
                    f'{html.escape(pending["title"])}</span>',
                    unsafe_allow_html=True)
        if st.button(f"Undo ({int(left + 0.999)}s)", icon=":material/undo:", key=f"undo_{prefix}",
                     type="tertiary"):
            _undo(prefix)
            st.rerun(scope="app")  # a click inside a fragment would otherwise redraw only the bar


def _save_pipeline(job_keys, form_key: str):
    values = {name: st.session_state[f"{form_key}_{name}"]
              for name in ("status", "next_step", "next_step_date", "contact", "contact_role", "contact_how",
                           "follow_up_date", "notes")}
    values = {k: (v.isoformat() if isinstance(v, date) else (v or None)) for k, v in values.items()}
    notes = _with_added_notes(values["notes"] or "", st.session_state.get(f"{form_key}_notes_base", ""),
                              db.notes_of(job_keys[0]) or "")
    values["notes"] = notes or None
    st.session_state[f"{form_key}_notes"] = st.session_state[f"{form_key}_notes_base"] = notes
    was = db.job_by_key(job_keys[0])["status"]
    db.update_application(job_keys, values)
    if values["status"] == "saved" and was != "saved":
        application_kit.draft_in_background(job_keys)
    bump_data()
    st.session_state.toast = "Application updated"


def _with_added_notes(typed: str, drawn: str, stored: str) -> str:
    """The notes to save from the form: what you typed, plus what was added to the
    notes since the form was drawn (an application kit drafted in the background)."""
    if stored == drawn or not stored.startswith(drawn.rstrip()):
        return typed
    added = stored[len(drawn.rstrip()):].strip()
    return f"{typed.rstrip()}\n\n{added}" if typed.strip() else added


# -------------------------------------------------------------------- list

def clean_reason(text) -> str:
    """The AI sometimes writes **bold** markdown: remove the stars."""
    return re.sub(r"\*\*|__|`", "", str(text)) if has(text) else ""


def _row(job, prefix: str, selected: bool):
    classes = ["jrow"]
    if selected:
        classes.append("sel")
    if job["status"] == "dismissed":
        classes.append("gone")
    score = job["fit_score"]
    badge = (f'<span class="rscore {score_level(score)}">{int(score)}</span>' if pd.notna(score)
             else '<span class="rscore none">·</span>')
    tag = "" if job["status"] == "new" else f'<span class="rtag">{STATUS_LABELS[job["status"]]}</span>'
    if job["status"] == "new" and job["is_snoozed"]:
        tag = f'<span class="rtag">Later · {snooze_label(job["snoozed_until"])}</span>'
    title = html.escape(job["title"])
    sub = html.escape(f'{job["company"]} · {job["place"]}')
    with st.container(key=f"row_{prefix}_{job['key']}"):
        st.markdown(
            f'<div class="{" ".join(classes)}">{logo_html(job["domain"], job["company"])}'
            f'<div class="rmain"><div class="rtitle">{title}</div><div class="rsub">{sub}{tag}</div></div>'
            f'<div class="rside">{badge}<span class="rage">{ago(job["date"])}</span></div></div>',
            unsafe_allow_html=True,
        )
        # An invisible button covers the whole row, so a click anywhere selects it.
        st.button(" ", key=f"rowbtn_{prefix}_{job['key']}", on_click=_go, args=(prefix, job["key"]))


def _job_list(view: pd.DataFrame, prefix: str, idx: int):
    page = idx // LIST_PAGE
    start, end = page * LIST_PAGE, min((page + 1) * LIST_PAGE, len(view))
    with st.container(height=PANE_HEIGHT - 52, key=f"list_{prefix}", border=False):
        for i in range(start, end):
            _row(view.iloc[i], prefix, selected=i == idx)

    keys = view["key"]
    with st.container(horizontal=True, vertical_alignment="center", gap="xsmall", key=f"pager_{prefix}"):
        st.markdown(f'<span class="pager-text">{idx + 1} of {len(view):,}</span>', unsafe_allow_html=True)
        st.space("stretch")
        last_start = (len(view) - 1) // LIST_PAGE * LIST_PAGE
        for icon, name, tip, target, off in (
            ("first_page", "pgfirst", "First page", 0, page == 0),
            ("chevron_left", "pgprev", "Previous page", max(start - LIST_PAGE, 0), page == 0),
            ("chevron_right", "pgnext", "Next page", min(end, len(view) - 1), end >= len(view)),
            ("last_page", "pglast", "Last page", last_start, end >= len(view)),
        ):
            st.button("", icon=f":material/{icon}:", key=f"{name}_{prefix}", help=tip, disabled=off,
                      on_click=_go, args=(prefix, keys.iloc[target]))


# ↑ / ↓ move through the list (the user asked for this on 2026-12-08). The listener
# is added once to the page; it does nothing while you type in a field, and only
# acts on the list that is on screen (Triage or Explore).
ARROW_KEYS_JS = """<script>(() => {
    const doc = window.parent.document;
    if (doc.__jobTrackerArrows) return;
    doc.__jobTrackerArrows = true;
    doc.addEventListener('keydown', (event) => {
        if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
        if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
        const target = event.target;
        if (target.closest && target.closest('input, textarea, select, [contenteditable="true"], [role="listbox"], [role="slider"]')) return;
        const list = [...doc.querySelectorAll('[class*="st-key-list_"]')].find(el => el.offsetParent !== null);
        if (!list) return;
        const prefix = [...list.classList].find(c => c.startsWith('st-key-list_')).slice('st-key-list_'.length);
        const rows = [...list.querySelectorAll('[class*="st-key-row_"]')];
        const current = rows.findIndex(row => row.querySelector('.jrow.sel'));
        const down = event.key === 'ArrowDown';
        const next = rows[current + (down ? 1 : -1)];
        const button = next ? next.querySelector('button')
                            : doc.querySelector(`.st-key-${down ? 'pgnext' : 'pgprev'}_${prefix} button:not([disabled])`);
        if (!button) return;
        event.preventDefault();  // don't also scroll the page
        button.click();
    });
})();</script>"""


def _arrow_keys() -> None:
    st.html(ARROW_KEYS_JS, unsafe_allow_javascript=True)


# ------------------------------------------------------------- detail pane

def _chips(job) -> list[str]:
    chips = [x for x in (job["role_label"], job["contract_label"]) if has(x)]
    if is_vie_or_graduate(job["title"], job["description"]):
        chips.append("VIE / Graduate")
    if pd.notna(job["years_required"]):
        chips.append(f"{int(job['years_required'])} yrs asked")
    start = _start_chip(job)
    if start:
        chips.append(start)
    if has(job["language"]):
        chips.append(str(job["language"]).upper())
    return chips


TIMING_WORDS = {"good": "fits", "too_early": "too early", "late": "later than planned"}


def _start_chip(job) -> str | None:
    """'Starts Jan 2027 · too early', 'Starts ASAP · too early', or the posting's own words."""
    month = job["start_month"]
    if month == "asap":
        when = "ASAP"
    elif has(month) and month != "unknown":
        when = pd.Timestamp(f"{month}-01").strftime("%b %Y")
    else:
        return f"Start: {job['start_date_hint']}" if has(job["start_date_hint"]) else None
    word = TIMING_WORDS.get(job["start_timing"])
    return f"Starts {when}" + (f" · {word}" if word else "")


def _json_list(text) -> list:
    try:
        return json.loads(text) if has(text) else []
    except ValueError:
        return []


def _ai_chips(job) -> str:
    """✓ what fits and ⚠ what doesn't, written by the AI, plus the 3 ratings."""
    out = "".join(f'<span class="chip ok">✓ {html.escape(str(m))}</span>' for m in _json_list(job["matches"]))
    out += "".join(f'<span class="chip warn">⚠ {html.escape(str(c))}</span>' for c in _json_list(job["concerns"]))
    try:
        parts = json.loads(job["score_parts"]) if has(job["score_parts"]) else {}
    except ValueError:
        parts = {}
    if parts.get("role_match") is not None:
        out += (f'<div class="parts">Role {parts["role_match"]}/10 · Level {parts["level_match"]}/10 · '
                f'CV {parts["profile_match"]}/10</div>')
    return out


def _is_heading(line: str) -> bool:
    """'The impact you will have', 'What we look for:' — short, no sentence ending."""
    return len(line) <= 70 and not line.endswith((".", ",", ";")) and len(line.split()) <= 10


# Some feeds (Schneider Electric's Jibe site) send the description as one flat block:
# no line breaks at all. These are the section titles and task verbs used to cut it back
# into headings and bullets. Display only: the stored text (what the AI reads) is unchanged.
FLAT_HEADINGS = [
    # French
    "Présentation du stage", "Présentation du poste", "Présentation de l'entreprise", "Présentation de l’entreprise",
    "Votre environnement de travail", "Votre environnement", "Contexte", "Le contexte", "Vos missions", "Missions",
    "Vos responsabilités", "Principales responsabilités", "Responsabilités", "Votre rôle", "Le poste", "Votre profil",
    "Profil recherché", "Profil", "Compétences requises", "Compétences appréciées", "Compétences", "Soft skills",
    "Qualifications", "Livrables attendus", "Durée", "Date de début", "Pourquoi nous rejoindre", "Pourquoi nous rejoindre ?",
    "Ce que nous offrons", "Ce que nous vous offrons", "Avantages", "Qui sommes-nous", "Qui sommes-nous ?",
    "Gouvernance des données", "Reporting et analyse", "Collaboration et amélioration continue",
    # English
    "Position Overview", "About the role", "About the job", "About us", "About Schneider Electric",
    "What you will do", "What you'll do", "What will you do", "Your responsibilities", "Key responsibilities",
    "Responsibilities", "What we are looking for", "What we're looking for", "Who you are", "Your profile",
    "Requirements", "Qualifications", "Preferred qualifications", "Skills", "What we offer", "Benefits",
    "Why us", "Why us?", "Let us learn about you", "Looking to make an IMPACT with your career?",
]
TASK_VERBS = [
    "Accompagner", "Améliorer", "Analyser", "Animer", "Assister", "Assurer", "Automatiser", "Collaborer",
    "Concevoir", "Construire", "Contribuer", "Coordonner", "Définir", "Développer", "Documenter", "Effectuer",
    "Élaborer", "Fiabiliser", "Garantir", "Gérer", "Identifier", "Maintenir", "Mener", "Mettre", "Optimiser",
    "Organiser", "Participer", "Piloter", "Préparer", "Produire", "Proposer", "Réaliser", "Rédiger", "Suivre",
    "Soutenir", "Travailler", "Veiller",
]
_HEADING_RE = re.compile(
    r"(?:(?<=^)|(?<=[\s.:!?]))(" + "|".join(re.escape(h) for h in sorted(FLAT_HEADINGS, key=len, reverse=True))
    + r")(?=\s*:?\s+[A-ZÀ-ÖØ-Þ·•\-]|\s*:?\s*$)")
# A task verb starts a bullet after a sentence end, or right after a small untitled
# heading ("Clôture mensuelle et qualité des données Collaborer avec...").
_VERB_RE = re.compile(r"(?<=[.:;a-zà-öø-ÿ]) +(?=(?:" + "|".join(TASK_VERBS) + r")\b)")
_STARTS_WITH_VERB = re.compile(r"^(?:" + "|".join(TASK_VERBS) + r")\b")
_BULLET_RE = re.compile(r"\s*[·•]\s*|\s+-\s+(?=[A-ZÀ-ÖØ-Þ])")


def reflow_flat(text: str) -> str:
    """Rebuild headings and bullets in a description that came as one flat line."""
    if "\n" in text or len(text) < 200:
        return text
    out = _HEADING_RE.sub(lambda m: f"\n{m.group(1)}\n", text)
    out = _BULLET_RE.sub("\n- ", out)
    out = _VERB_RE.sub("\n- ", out)
    out = re.sub(r"\.\s+\.", ".", out)
    lines = []
    for line in out.splitlines():
        line = line.strip() if line.strip().startswith("- ") else line.strip(" :")
        if _STARTS_WITH_VERB.match(line):
            line = "- " + line  # the first task right after a heading
        if line:
            lines.append(line)
    return "\n".join(lines)


def _description_html(text) -> str:
    """The posting, one line per paragraph / bullet / heading (as the fetchers store it),
    turned into spaced paragraphs, bullet lists and small headings."""
    if not has(text):
        return '<div class="jdesc empty">No description in the feed. Click Open posting to read it.</div>'
    blocks, bullets = [], []
    lines = [line.strip() for line in reflow_flat(str(text)[:12000]).splitlines() if line.strip()]
    # Some sites wrap each bullet's text in its own paragraph, leaving a lone "-"
    # on one line and the text on the next: glue them back together.
    merged = []
    for line in lines:
        if merged and merged[-1] in ("-", "•", "*"):
            merged[-1] = "- " + line
        else:
            merged.append(line)
    for line in merged:
        if line in ("-", "•", "*"):
            continue
        if line.startswith(("- ", "• ", "* ")):
            bullets.append(f"<li>{html.escape(line[2:].strip())}</li>")
            continue
        if bullets:
            blocks.append(f"<ul>{''.join(bullets)}</ul>")
            bullets = []
        tag = "h5" if _is_heading(line) else "p"
        blocks.append(f"<{tag}>{html.escape(line)}</{tag}>")
    if bullets:
        blocks.append(f"<ul>{''.join(bullets)}</ul>")
    return f'<div class="jdesc">{"".join(blocks)}</div>'


def job_keys(job) -> tuple:
    """Every posting a row stands for (several when the job is listed in several cities)."""
    keys = job.get("group_keys")
    return tuple(keys) if isinstance(keys, (tuple, list)) else (job["key"],)


def _locations_html(job) -> str:
    """Every posting of a job listed in several cities, each with its own link.
    Empty for a single posting."""
    urls, locations = job.get("group_urls"), job.get("group_locations")
    if not isinstance(urls, (tuple, list)) or len(urls) < 2:
        return ""
    links = "".join(
        f'<li><a href="{html.escape(url)}" target="_blank">{html.escape(short_label(loc) if has(loc) else "Location not given")}</a></li>'
        for url, loc in zip(urls, locations))
    return f'<div class="dlocs"><b>Posted {len(urls)} times, in:</b><ul>{links}</ul></div>'


def detail_pane(job, prefix: str, next_key: str | None):
    """Everything about one job. `next_key` is where Save/Dismiss jumps to (None = stay)."""
    k = f"{prefix}_{job['key']}"
    facts = [CATEGORIES.get(job["category"], job["category"]),
             job["location"] if has(job["location"]) else "Location not given"]
    if has(job["work_mode"]):
        facts.append(WORK_MODES.get(job["work_mode"], job["work_mode"]))
    if has(job["employment_type"]):
        facts.append(job["employment_type"])
    if has(job["date"]):
        facts.append(f"posted {ago(job['date'])}")
    if job["closed"]:
        facts.append("⚠ closed")

    meta = " · ".join(str(f) for f in facts if has(f))
    head = (f'<div class="dhead">{logo_html(job["domain"], job["company"], big=True)}'
            f'<div><div class="dcompany">{"⭐ " if job["starred"] else ""}{html.escape(job["company"])}</div>'
            f'<div class="dtitle"><a href="{html.escape(job["url"])}" target="_blank">{html.escape(job["title"])}</a></div>'
            f'<div class="dmeta" title="{html.escape(meta)}">{html.escape(meta)}</div></div></div>')

    score = job["fit_score"]
    if pd.notna(score):
        chips = "".join(f'<span class="chip">{html.escape(c)}</span>' for c in _chips(job))
        head += (f'<div class="dfit"><span class="rscore big {score_level(score)}">{int(score)}</span>'
                 f'<div><div class="dreason">{html.escape(clean_reason(job["fit_reason"]))}</div>'
                 f'<div class="chips">{_ai_chips(job)}</div><div class="chips">{chips}</div></div></div>')
    else:
        head += '<div class="dfit muted">Not scored by the AI yet.</div>'
    for label, field in (("Hidden by the AI rules", "hidden_reason"), ("Removed by the pre-filter", "filtered_reason")):
        if has(job[field]):
            head += f'<div class="dwarn">{label}: {html.escape(str(job[field]))}</div>'
    head += _locations_html(job)
    st.markdown(head, unsafe_allow_html=True)

    # ---- actions
    title = f"{job['title']} · {job['company']}"
    keys = job_keys(job)  # Save, Applied and Dismiss apply to every city's posting
    status = job["status"]
    with st.container(horizontal=True, gap="small", key=f"actions_{prefix}"):
        if status == "dismissed":
            st.button("Restore", icon=":material/undo:", key=f"restore_{k}", on_click=_act, args=(prefix, keys, title, "new", None, None))
        else:
            st.button("Saved" if status == "saved" else "Save", icon=":material/bookmark:", key=f"save_{k}",
                      type="primary", disabled=status != "new",
                      on_click=_act, args=(prefix, keys, title, "saved", None, next_key))
            st.button("Applied", icon=":material/check_circle:", key=f"applied_{k}",
                      disabled=status in ("applied", "interview", "offer"),
                      on_click=_act, args=(prefix, keys, title, "applied", None, next_key))
            if status == "new" and job.get("is_snoozed", False):
                st.button("Back to Triage", icon=":material/move_to_inbox:", key=f"unsnooze_{k}",
                          help=f"You put it off with Later, {snooze_label(job['snoozed_until'])}. Bring it back now.",
                          on_click=_unsnooze, args=(keys, title))
            elif status == "new":
                st.button("Later", icon=":material/schedule:", key=f"later_{k}",
                          help=f"Out of Triage for {SNOOZE_DAYS} days, then it comes back by itself.",
                          on_click=_later, args=(prefix, keys, title, next_key))
            with st.popover("Dismiss", icon=":material/close:",
                            help="Your reasons teach the AI scoring what you don't want."):
                st.button("Just dismiss", key=f"dismiss_{k}", type="primary", width="stretch",
                          on_click=_act, args=(prefix, keys, title, "dismissed", None, next_key))
                st.caption("Or say why:")
                for i, reason in enumerate(DISMISS_REASONS[:-1]):
                    st.button(reason, key=f"why{i}_{k}", type="tertiary", width="stretch",
                              on_click=_act, args=(prefix, keys, title, "dismissed", reason, next_key))
        st.link_button("Open posting", job["url"], icon=":material/open_in_new:", key=f"open_{k}")

    if status == "dismissed" and has(job["dismiss_reason"]):
        st.caption(f"Dismissed: {job['dismiss_reason']}")

    if status in PIPELINE_STATUSES and is_demo():
        st.markdown('<div class="demo-note">Application details, notes, contacts and the application kit '
                    'are hidden in demo mode.</div>', unsafe_allow_html=True)
    elif status in PIPELINE_STATUSES:
        kit = None
        if status in KIT_STATUSES:
            job, kit = _application_kit(job, k, keys)
        pipeline_form(job, k, keys)
        if kit:
            with st.container(border=True, key=f"kitout_{k}"):
                st.markdown(kit)

    st.markdown(_description_html(job["description"]), unsafe_allow_html=True)


KIT_STATUSES = ("saved", "applied")
KIT_POLL_SECONDS = 3
# The kit drafted in the background on Save: (in the job's details, in a To apply row)
KIT_WORDS = {"drafting": (":material/hourglass_top: Drafting your application kit… You can keep working.",
                          "Drafting kit…"),
             "ready": (":material/check_circle: Kit ready, in your notes", "Kit ready"),
             "failed": ("Kit not drafted: {message}", "Kit not drafted")}


def kit_label(keys: tuple, state, compact: bool):
    """Where the job's application kit is. While it is being drafted, the label checks
    again every few seconds and refreshes the page once the kit is in the notes."""
    if state and state[0] == "drafting":
        with st.container(width="content" if compact else "stretch"):  # the fragment's block would stretch
            st.fragment(_kit_label_live, run_every=KIT_POLL_SECONDS)(keys, compact)
    else:
        _kit_label(state, compact)


def _kit_label_live(keys: tuple, compact: bool):
    application_kit.keep_drafting()  # starts the worker again if it stopped (crash, Mac restarted)
    state = application_kit.kit_state(keys)
    if state is None or state[0] != "drafting":
        bump_data()
        st.rerun(scope="app")  # the notes, the list and every label at once
    _kit_label(state, compact)


def _kit_label(state, compact: bool):
    if state is None:
        if compact:  # an empty slot, so the scores line up in the To apply list
            st.markdown('<span class="ta-kit none"></span>', unsafe_allow_html=True, width="content")
        return
    name, message = state
    text = KIT_WORDS[name][1 if compact else 0].format(message=message)
    if compact:
        st.markdown(f'<span class="ta-kit {name}">{html.escape(text)}</span>', unsafe_allow_html=True,
                    width="content")
    else:
        st.markdown(f'<span class="kit-state {name}">{text}</span>' if name == "failed" else text,
                    unsafe_allow_html=name == "failed")


def _application_kit(job, k: str, keys: tuple):
    """The "Prepare application" button, and where the kit drafted on Save is. Returns
    the job (with its new notes once the kit is added) and the kit text to show, or None."""
    state = application_kit.kit_state(keys, job["notes"])
    clicked = False
    with st.container(horizontal=True, vertical_alignment="center", gap="small", key=f"kitbar_{k}"):
        if not state or state[0] != "drafting":  # never a second kit while one is drafted
            clicked = st.button("Prepare application", icon=":material/auto_awesome:", key=f"kit_{k}",
                                help="The AI on this Mac drafts CV points to stress, a why-me paragraph and "
                                     "likely interview topics, and adds them to your notes.")
        if not clicked:
            kit_label(keys, state, compact=False)
    if not clicked:
        return job, st.session_state.get(f"kit_text_{k}") or _kit_not_in_box(job, k)
    with st.spinner("Drafting your application kit with the AI on this Mac. This can take a minute..."):
        try:
            text = application_kit.prepare(job, keys)
        except application_kit.KitError as e:
            st.warning(str(e), icon=":material/error:")
            return job, None
    bump_data()
    job = job.copy()
    job["notes"] = db.notes_of(keys[0])
    st.session_state.pop(f"pipe_{k}_notes", None)  # so the Notes box shows the kit too
    st.session_state[f"kit_text_{k}"] = text
    return job, text


def _kit_not_in_box(job, k: str) -> str | None:
    """A kit that landed in the notes while the job was open: the Notes box isn't
    redrawn (you may be typing in it), so the kit is shown under the form instead."""
    heading = f"## {application_kit.HEADING} · "
    if f"pipe_{k}_notes" not in st.session_state:  # the box is drawn afresh: it shows the kit
        return None
    drawn = st.session_state.get(f"pipe_{k}_notes_base", "")
    notes = _text(job, "notes")
    if heading in drawn or heading not in notes:
        return None
    return notes[notes.rfind(heading):]


def _text(job, field: str) -> str:
    value = job.get(field)
    return str(value) if has(value) else ""


def pipeline_form(job, k: str, keys: tuple):
    """Status, next step, date, contact, follow-up date and notes of an application."""
    form_key = f"pipe_{k}"
    with st.form(form_key, border=True):
        a, b, c = st.columns([1.2, 2, 1.2])
        a.selectbox("Status", ALL_STATUSES, index=ALL_STATUSES.index(job["status"]),
                    format_func=STATUS_LABELS.get, key=f"{form_key}_status")
        b.text_input("Next step", value=job["next_step"] if has(job["next_step"]) else "",
                     placeholder="e.g. Follow up with recruiter", key=f"{form_key}_next_step")
        when = pd.to_datetime(job["next_step_date"], errors="coerce")
        c.date_input("By", value=None if pd.isna(when) else when.date(), key=f"{form_key}_next_step_date")
        d, e, f, g = st.columns([1.2, 1.2, 2, 1.2])
        d.text_input("Contact name", value=_text(job, "contact"), key=f"{form_key}_contact")
        e.text_input("Their role", value=_text(job, "contact_role"), placeholder="e.g. Product lead",
                     key=f"{form_key}_contact_role")
        f.text_input("How you know them", value=_text(job, "contact_how"),
                     placeholder="e.g. HEC alumni, met at forum", key=f"{form_key}_contact_how")
        follow = pd.to_datetime(job.get("follow_up_date"), errors="coerce")
        g.date_input("Follow up on", value=None if pd.isna(follow) else follow.date(),
                     key=f"{form_key}_follow_up_date")
        if f"{form_key}_notes" not in st.session_state:  # what the box starts with (see _save_pipeline)
            st.session_state[f"{form_key}_notes_base"] = _text(job, "notes")
        st.text_area("Notes", value=_text(job, "notes"), height=120, key=f"{form_key}_notes")
        st.form_submit_button("Save application", on_click=_save_pipeline, args=(keys, form_key))


# -------------------------------------------------------------- split view

def split_view(view: pd.DataFrame, prefix: str, auto_advance: bool) -> None:
    """`view` is already filtered and sorted. With `auto_advance`, Save, Later and
    Dismiss jump to the next job you haven't acted on (Triage)."""
    view = view.assign(is_snoozed=snoozed(view))
    keys = list(view["key"])
    cur = st.session_state.get(f"{prefix}_cur")
    if cur in keys:
        idx = keys.index(cur)
    else:  # first visit, or the job left the list (e.g. dismissed in Explore): keep the same position
        idx = min(st.session_state.get(f"{prefix}_idx", 0), len(keys) - 1)
        cur = keys[idx]
        st.session_state[f"{prefix}_cur"] = cur
    st.session_state[f"{prefix}_idx"] = idx

    next_key = None
    if auto_advance:
        waiting = ((view["status"] == "new") & ~view["is_snoozed"]).tolist()
        ahead = [keys[i] for i in range(idx + 1, len(keys)) if waiting[i]]
        next_key = ahead[0] if ahead else None

    left, right = st.columns([1, 1.9], gap="medium")
    with left:
        _job_list(view, prefix, idx)
    with right:
        with st.container(height=PANE_HEIGHT, key=f"pane_{prefix}", border=True):
            detail_pane(view.iloc[idx], prefix, next_key)

    _arrow_keys()

    # Keep the selected row visible in the list and show the new job's top.
    # (The job key in the comment makes the script run again for each job.)
    st.html(f"""<script>/* {cur} */ setTimeout(() => {{
        const doc = window.parent.document.querySelector('.st-key-list_{prefix}') ? window.parent.document : document;
        doc.querySelector('.st-key-list_{prefix} .jrow.sel')?.scrollIntoView({{block: 'nearest'}});
        const pane = doc.querySelector('.st-key-pane_{prefix}');
        if (pane) pane.scrollTop = 0;
    }}, 80);</script>""", unsafe_allow_javascript=True)
