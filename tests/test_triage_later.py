"""Triage: the "Later" button (snooze a job for 7 days) and the order of jobs
that share a score. Same seams as test_dashboard.py: a fake daily run fills a
temporary database, then the real dashboard runs on it."""

import pandas as pd
import pytest

import ui_common
from conftest import model_answer, posting
from test_dashboard import (ANSWERS, CITIES, CITY_ANSWERS, JOBS, dashboard, header, key_of,  # noqa: F401
                            open_tab, reopen, row_of, seen_marks, statuses, triage_titles)

TUESDAY = pd.Timestamp("2026-12-08 10:00", tz="UTC")
EXPLORE = ":material/search: Explore"


@pytest.fixture
def clock(monkeypatch):
    """The dashboard's clock, fixed on Tuesday 8 Dec 2026, 10:00 UTC. Move it with clock.set(...)."""

    class Clock:
        now = TUESDAY

        def set(self, when):
            self.now = when

    fake = Clock()
    monkeypatch.setattr(ui_common, "_now", lambda: fake.now)
    return fake


def later(app, title, prefix="tr"):
    app.button(key=f"later_{prefix}_{key_of(title)}").click().run()
    assert not app.exception, app.exception
    return app


def refresh(app):
    app.button(key="triage_refresh").click().run()
    assert not app.exception, app.exception
    return app


def test_later_takes_a_job_out_of_triage_without_marking_it_seen(dashboard):
    app = dashboard(JOBS, ANSWERS)
    assert header(app)["to triage"] == 2

    later(app, "Strong Fit Role")
    assert header(app)["to triage"] == 1
    assert "Later · until" in row_of(app, "Strong Fit Role")  # tagged in the list, like a saved job
    assert statuses()["Strong Fit Role"] == "new"
    assert seen_marks() == 0

    assert triage_titles(refresh(app)) == ["Decent Fit Role"]


def test_later_on_a_job_in_three_cities_puts_off_every_city(dashboard):
    app = dashboard(CITIES, CITY_ANSWERS)
    assert header(app)["to triage"] == 2

    later(app, "Solutions Consultant - Paris")
    assert header(app)["to triage"] == 1
    # Had only one city been put off, the other two would come back as one row here.
    assert triage_titles(refresh(app)) == ["Strong Fit Role"]
    assert set(statuses().values()) == {"new"}


def undo_text(app) -> str:
    return next(m.value for m in app.markdown if 'class="undo-text' in m.value)


def test_undo_after_later_puts_the_job_back_in_triage(dashboard):
    app = later(dashboard(JOBS, ANSWERS), "Strong Fit Role")
    assert "Later, until" in undo_text(app) and "Strong Fit Role" in undo_text(app)

    app.button(key="undo_tr").click().run()
    assert not app.exception, app.exception
    assert header(app)["to triage"] == 2
    assert "Later" not in row_of(app, "Strong Fit Role")
    assert not [b for b in app.button if b.key == "undo_tr"]  # used up
    assert triage_titles(refresh(app)) == ["Strong Fit Role", "Decent Fit Role"]


def test_a_job_put_off_comes_back_by_itself_after_7_days(dashboard, clock):
    later(dashboard(JOBS, ANSWERS), "Strong Fit Role")

    clock.set(TUESDAY + pd.Timedelta(days=6, hours=23))
    assert header(reopen())["to triage"] == 1

    clock.set(TUESDAY + pd.Timedelta(days=7, minutes=1))
    app = reopen()
    assert header(app)["to triage"] == 2
    assert triage_titles(app) == ["Strong Fit Role", "Decent Fit Role"]
    assert "Later" not in row_of(app, "Strong Fit Role")
    assert seen_marks() == 0


def test_explore_tags_a_job_put_off_with_its_date(dashboard, clock):
    app = open_tab(later(dashboard(JOBS, ANSWERS), "Strong Fit Role"), EXPLORE)
    assert "Later · until 15 Dec" in row_of(app, "Strong Fit Role")
    assert "Later" not in row_of(app, "Decent Fit Role")


def test_back_to_triage_ends_the_wait_early(dashboard, clock):
    app = open_tab(later(dashboard(JOBS, ANSWERS), "Strong Fit Role"), EXPLORE)
    key = key_of("Strong Fit Role")
    app.session_state["ex_cur"] = key
    app.run()
    pane = next(m.value for m in app.markdown if 'class="dhead' in m.value and "Strong Fit Role" in m.value)
    assert pane and not [b for b in app.button if b.key == f"later_ex_{key}"]

    app.button(key=f"unsnooze_ex_{key}").click().run()
    assert not app.exception, app.exception
    assert header(app)["to triage"] == 2
    assert "Later" not in row_of(app, "Strong Fit Role")


def test_a_job_dismissed_then_restored_is_no_longer_put_off(dashboard, clock):
    app = open_tab(later(dashboard(JOBS, ANSWERS), "Strong Fit Role"), EXPLORE)
    app.segmented_control(key="f_status").set_value("All").run()
    key = key_of("Strong Fit Role")
    app.session_state["ex_cur"] = key
    app.run()

    app.button(key=f"dismiss_ex_{key}").click().run()
    app.button(key=f"restore_ex_{key}").click().run()
    assert not app.exception, app.exception
    assert statuses()["Strong Fit Role"] == "new"
    assert header(app)["to triage"] == 2


def test_a_strong_job_put_off_leaves_the_weekly_review_until_it_comes_back(dashboard, clock):
    from test_weekly_review import card

    app = dashboard(JOBS, ANSWERS)
    assert "Strong Fit Role" in card(app)[1]
    later(app, "Strong Fit Role")
    assert card(app) is None  # it was the only thing to look at
    assert card(reopen()) is None

    clock.set(TUESDAY + pd.Timedelta(days=7, minutes=1))
    assert card(reopen()) is not None


# ------------------------------------------------ equal scores in Triage

TIES = [posting("Top Score Too Early", days_old=1),
        posting("Starts Late Paris", days_old=0),
        posting("Graduate Programme", location="Zurich, Switzerland", days_old=1),
        posting("France-wide Associate", location="France", days_old=1),
        posting("Strategy Associate", location="London, UK", days_old=10),
        posting("Ops Associate", location="Paris, France", days_old=1)]
TIE_ANSWERS = {"Top Score Too Early": model_answer(role_match=10, level_match=10, profile_match=8,
                                                   start_month="2027-01"),
               "Starts Late Paris": model_answer(start_month="2027-12"),  # after the window: no penalty
               "Ops Associate": model_answer(start_month="2027-07")}  # the others: same score, no start date


def test_equal_scores_put_start_date_then_paris_or_london_then_newest_first(dashboard):
    app = dashboard(TIES, TIE_ANSWERS)
    assert triage_titles(app) == [
        "Top Score Too Early",    # a higher score always comes first
        "Ops Associate",          # fits the start date, Paris, 1 day old
        "Strategy Associate",     # fits (no date given), London, 10 days old
        "France-wide Associate",  # fits, place too vague to say
        "Graduate Programme",     # fits, abroad
        "Starts Late Paris",      # starts after the window: last of the equal scores, though newest and in Paris
    ]
