"""Settings → Profile & scoring: how well the scores agree with your choices,
and the offer to rescore after your brief or CV changed."""

import statistics
from collections import Counter

import streamlit as st

import db
import scoring
from ui_common import is_demo

MIN_DECISIONS = 3
# Medians this many points apart (or more) count as the scores agreeing with you.
CLEAR_GAP = 10


def calibration(rows) -> dict:
    """Numbers for the calibration card from db.decisions() rows."""
    kept = [r["fit_score"] for r in rows if r["decision"] == "kept" and r["fit_score"] is not None]
    dismissed = [r["fit_score"] for r in rows if r["decision"] == "dismissed" and r["fit_score"] is not None]
    reasons = Counter(r["dismiss_reason"] for r in rows if r["decision"] == "dismissed" and r["dismiss_reason"])
    return {
        "decisions": len(rows),
        "kept_median": round(statistics.median(kept)) if kept else None,
        "dismissed_median": round(statistics.median(dismissed)) if dismissed else None,
        "top_reasons": sorted(reasons.items(), key=lambda item: (-item[1], item[0]))[:3],
    }


def verdict(stats: dict) -> str:
    kept, dismissed = stats["kept_median"], stats["dismissed_median"]
    if kept is None or dismissed is None:
        return "Save and dismiss a few more jobs to compare the two groups."
    gap = kept - dismissed
    if gap >= CLEAR_GAP:
        return f"The scores agree with your choices: jobs you keep score {gap} points higher."
    if gap > 0:
        return (f"The scores only partly agree with your choices (a {gap}-point gap). "
                "Making your brief more specific may help.")
    return ("The scores don't match your choices yet: jobs you dismiss score as high as the ones you keep. "
            "Try making your brief more specific.")


def render_calibration() -> None:
    st.subheader("How well the scores match you")
    stats = calibration(db.decisions())
    with st.container(border=True, key="calibration_card"):
        if stats["decisions"] < MIN_DECISIONS:
            st.markdown("**Not enough decisions yet.** Save or dismiss a few jobs and this card "
                        "will show whether the scores agree with your choices.")
            return
        c1, c2 = st.columns(2)
        c1.metric("Median score, jobs you kept", "–" if stats["kept_median"] is None else stats["kept_median"],
                  help="Saved, applied, interview or offer")
        c2.metric("Median score, jobs you dismissed",
                  "–" if stats["dismissed_median"] is None else stats["dismissed_median"])
        st.markdown(verdict(stats))
        if stats["top_reasons"] and not is_demo():  # examples of your own choices: hidden in demo mode
            st.caption("Top dismiss reasons: " + " · ".join(f"{reason} ({count})"
                                                          for reason, count in stats["top_reasons"]))


@st.fragment(run_every=10)
def _rescore_progress() -> None:
    """Refreshes on its own every 10 seconds while the rescore runs."""
    status = scoring.rescore_status()
    if status is None:
        st.success("Rescore finished.")
        return
    st.progress(status["done"] / status["total"] if status["total"] else 0.0,
                text=f"Rescoring in the background: {status['done']} of {status['total']} jobs done. "
                     "You can keep using the dashboard.")


def render_rescore_offer() -> None:
    """While a rescore runs: its progress. Otherwise, if your profile changed since
    most jobs were scored: an offer to rescore them."""
    if scoring.rescore_status() is not None:
        _rescore_progress()
        return
    count = scoring.profile_change()
    if count is None:
        return
    minutes = max(1, round(count * scoring.seconds_per_job() / 60))
    with st.container(border=True, key="rescore_offer"):
        st.markdown(f"**Your profile changed.** Rescore {count} job{'s' if count != 1 else ''} "
                    f"(about {minutes} min)?")
        st.caption("Each job keeps its old score until its new one is ready.")
        if st.button(f"Rescore {count} jobs", type="primary", key="rescore_profile"):
            if scoring.start_background_rescore():
                st.session_state.toast = "Rescore started in the background"
            st.rerun()
