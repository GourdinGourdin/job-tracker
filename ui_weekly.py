"""The weekly review card (issue #22), under the dashboard header.

Folded by default, open on Sundays. It only reads: opening it or following
a link marks nothing as seen and changes no status. The companies to check
have the same Checked button as the header list.

Each part is a small tile: its count, then its first few items. In demo mode
the overdue items say only "overdue", not what the next step was.
"""

import html
from datetime import date

import pandas as pd
import streamlit as st

import db
import weekly_review
from ui_common import is_demo
from ui_companies import manual_check_list

TOP = 5  # items shown per tile; the rest are counted

CSS = """
<style>
/* Three tiles side by side on a wide screen, stacked on a narrow one. */
.wr-grid {display:grid; grid-template-columns:repeat(auto-fill, minmax(max(240px, calc((100% - 1.5rem) / 3)), 1fr));
          gap:.75rem; margin:.15rem 0 .4rem;}
.wr-card {min-width:0; padding:.8rem .9rem .6rem; border-radius:.8rem; background:var(--paper-card);
          border:1px solid transparent; box-shadow:var(--card-shadow);}
.wr-top {display:flex; align-items:baseline; gap:.5rem; margin-bottom:.35rem;}
.wr-count {font-size:1.65rem; font-weight:750; line-height:1; letter-spacing:-.02em;
           font-variant-numeric:tabular-nums; color:var(--accent-text);}
.wr-card.late .wr-count {color:var(--overdue);}
.wr-label {font-size:.84rem; font-weight:600; color:var(--muted);}
.wr-list {list-style:none; margin:0 !important; padding:0 !important;}
.wr-list li {min-width:0; margin:0 !important; padding:.3rem 0; border-top:1px solid var(--line-soft);}
.wr-list a {display:block; overflow:hidden; white-space:nowrap; text-overflow:ellipsis; font-size:.9rem;
            font-weight:600; color:inherit; text-decoration:none;}
.wr-list a:hover {color:var(--accent-text); text-decoration:underline;}
.wr-meta {display:block; overflow:hidden; white-space:nowrap; text-overflow:ellipsis; font-size:.78rem; color:var(--muted);}
.wr-late {color:var(--overdue); font-weight:600;}
.wr-more {font-size:.78rem; color:var(--muted); padding-top:.3rem; border-top:1px solid var(--line-soft);}
.wr-head {font-size:.8rem; font-weight:700; text-transform:uppercase; letter-spacing:.07em;
          color:var(--muted); margin:.6rem 0 .25rem;}
.wr-head span {margin-left:.3rem;}
.wr-grid.one {grid-template-columns:1fr;}
.st-key-wr_companies {max-width:44rem;}
</style>
"""


def _tile(label: str, items: list[weekly_review.Item], late: bool = False) -> str:
    """One part of the review: '<count> <label>', then its first TOP items with their links."""
    if not items:
        return ""
    demo = is_demo()
    rows = []
    for i in items[:TOP]:
        detail = "overdue" if late and demo else i.detail  # the step itself is private
        rows.append(
            f'<li><a href="{html.escape(i.url)}" target="_blank" title="{html.escape(i.title)}">{html.escape(i.title)}</a>'
            f'<span class="wr-meta">{html.escape(i.company)} · '
            f'<span class="{"wr-late" if late else ""}">{html.escape(detail)}</span></span></li>')
    more = f'<div class="wr-more">+ {len(items) - TOP} more</div>' if len(items) > TOP else ""
    return (f'<div class="wr-card{" late" if late else ""}"><div class="wr-top"><span class="wr-count">{len(items)}</span>'
            f'<span class="wr-label">{label}</span></div><ul class="wr-list">{"".join(rows)}</ul>{more}</div>')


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
        tiles = [t for t in (_tile("strong new jobs this week", review.strong),
                             _tile(f"saved, not applied for {days}+ days", review.saved),
                             _tile("overdue next steps and follow-ups", review.overdue, late=True)) if t]
        companies = len(review.companies) > 0
        if len(tiles) == 1 and companies:  # one tile: the companies go beside it, not below
            left, right = st.columns([1, 2], gap="medium")
        else:
            left = right = st.container()
        if tiles:
            left.markdown(f'<div class="wr-grid{" one" if len(tiles) == 1 else ""}">{"".join(tiles)}</div>',
                          unsafe_allow_html=True)
        if companies:
            with right:
                st.markdown(f'<div class="wr-head">Companies to check by hand <span>{len(review.companies)}</span></div>',
                            unsafe_allow_html=True)
                with st.container(key="wr_companies"):
                    manual_check_list(review.companies.head(TOP), "weekly")
                    if len(review.companies) > TOP:
                        st.caption(f"And {len(review.companies) - TOP} more under “companies to check” at the top.")
