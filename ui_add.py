"""Triage's "Add a job" button: paste a job link (and, for sites that need a
login, the description). The work happens in intake.py."""

import streamlit as st

from ui_common import SHELF_SCORE, bump_data


def add_job_popover(place: str) -> None:
    """The button and its small form. `place` keeps the widget keys apart when
    the button is drawn twice on one page."""
    with st.popover("Add a job", icon=":material/add_link:",
                    help="Add a job you found elsewhere (LinkedIn, JobTeaser, a company site)."):
        with st.form(f"add_job_{place}", border=False):
            url = st.text_input("Job link", placeholder="https://…", key=f"add_url_{place}")
            text = st.text_area("Job description (optional)", height=120, key=f"add_text_{place}",
                                placeholder="Needed for LinkedIn and JobTeaser: copy the description from "
                                            "the page and paste it here.")
            a, b = st.columns(2)
            title = a.text_input("Job title (optional)", key=f"add_title_{place}")
            company = b.text_input("Company (optional)", key=f"add_company_{place}")
            st.caption("Leave title and company empty to read them from the page.")
            submitted = st.form_submit_button("Add and score", type="primary", key=f"add_go_{place}")
        if submitted:
            from intake import add_job  # imported here so the dashboard starts fast

            with st.spinner("Reading the page and scoring the job…"):
                result = add_job(url, description=text, title=title, company=company)
            if result.needs:
                st.warning(result.message)
                return
            bump_data()
            st.session_state.added_job = {"key": result.key, "message": result.message,
                                          "in_triage": result.in_triage, "score": result.fit_score}
            for field in ("url", "text", "title", "company"):
                st.session_state.pop(f"add_{field}_{place}", None)
            st.rerun()


def show_added_job() -> None:
    """After a job was added: say what happened and select it in Triage.
    Call before Triage draws its list and filters."""
    added = st.session_state.pop("added_job", None)
    if not added:
        return
    if added["in_triage"]:
        # Make sure nothing hides it: search, start-date filter, low-score shelf.
        st.session_state.triage_search = ""
        st.session_state.triage_fits_start = False
        if added["score"] is not None and added["score"] < SHELF_SCORE:
            st.session_state.triage_show_low = True
        if added["key"] not in st.session_state.get("triage_keys", [added["key"]]):
            st.session_state.triage_keys.append(added["key"])
        st.session_state.tr_cur = added["key"]
        st.success(added["message"], icon=":material/check:")
    else:
        st.info(added["message"], icon=":material/info:")
