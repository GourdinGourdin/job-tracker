"""The weekly review card (issue #22), under the dashboard header.

Folded by default, open on Sundays. It only reads: opening it or following
a link marks nothing as seen and changes no status. The companies to check
have the same Checked button as the header list.
"""

import html
from datetime import date

import pandas as pd
import streamlit as st

import db
import weekly_review
from ui_companies import manual_check_list

CSS = """
<style>
.wr-head {font-size:.78rem; font-weight:650; text-transform:uppercase; letter-spacing:.06em;
          opacity:.7; margin:.5rem 0 .25rem;}
.wr-head span {opacity:.6; margin-left:.3rem;}
.wr-list {margin:0; padding-left:1.1rem; font-size:.86rem;}
.wr-list li {margin:0 0 .2rem;}
.wr-list a {color:#8F4120; font-weight:550;}
.wr-list .wr-meta {opacity:.6;}
.wr-list .wr-late {color:#C0392B;}
</style>
"""


def _section(title: str, items: list[weekly_review.Item], late: bool = False) -> str:
    if not items:
        return ""
    rows = "".join(
        f'<li><a href="{html.escape(i.url)}" target="_blank">{html.escape(i.title)}</a>'
        f'<span class="wr-meta"> · {html.escape(i.company)} · </span>'
        f'<span class="{"wr-late" if late else "wr-meta"}">{html.escape(i.detail)}</span></li>'
        for i in items)
    return f'<div class="wr-head">{title} <span>{len(items)}</span></div><ul class="wr-list">{rows}</ul>'


def render_weekly_card(all_jobs: pd.DataFrame) -> None:
    """`all_jobs` is the dashboard's job list, closed jobs included. Hidden when nothing needs attention."""
    review = weekly_review.build(all_jobs, db.companies_dataframe())
    count = weekly_review.total(review)
    if not count:
        return
    st.markdown(CSS, unsafe_allow_html=True)
    with st.expander(f"Weekly review · {count} to look at", icon=":material/event_note:",
                     expanded=date.today().weekday() == 6):
        days = weekly_review.SAVED_WAIT_DAYS
        body = (_section("Strong new jobs this week", review.strong)
                + _section(f"Saved, not applied for {days}+ days", review.saved)
                + _section("Overdue next steps and follow-ups", review.overdue, late=True))
        if body:
            st.markdown(body, unsafe_allow_html=True)
        if len(review.companies):
            st.markdown(f'<div class="wr-head">Companies to check by hand <span>{len(review.companies)}</span></div>',
                        unsafe_allow_html=True)
            manual_check_list(review.companies, "weekly")
