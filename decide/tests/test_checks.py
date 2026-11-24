"""Each rule in docs/code_checks.md, enforced by decide.checks."""

from decide.checks import check_draft, check_review
from decide.models import ObjectionResponse
from decide.tests.conftest import make_draft
from schemas.case import Review

CALLED = {"get_forecast", "find_similar_days"}


def draft_failures(draft, *, hour=9, notice=2, called=CALLED, objections=None, left=3, curtailed_today=False):
    return check_draft(
        draft,
        current_hour=hour,
        notice_hours=notice,
        tools_called=called,
        objections=objections or [],
        events_left_this_month=left,
        curtailed_earlier_today=curtailed_today,
    )


def test_grounded_curtail_passes():
    assert draft_failures(make_draft()) == []


def test_curtail_window_in_the_past_fails():
    failures = draft_failures(make_draft(start=9, end=12), hour=9, notice=0)
    assert any(f.startswith("Window not in the past") for f in failures)


def test_curtail_window_inside_notice_time_fails():
    failures = draft_failures(make_draft(start=10, end=12), hour=9, notice=2)
    assert [f for f in failures if f.startswith("Notice time allowed")]
    assert draft_failures(make_draft(start=11, end=13), hour=9, notice=2) == []


def test_stand_by_and_no_action_skip_window_checks():
    for decision in ("stand_by", "no_action"):
        assert draft_failures(make_draft(decision=decision, start=7, end=9), hour=12) == []


def test_evidence_must_name_a_tool_called_in_this_run():
    draft = make_draft(sources=("get_forecast: 84 GW", "my own estimate"))
    failures = draft_failures(draft)
    assert len(failures) == 1 and "my own estimate" in failures[0]


def test_evidence_naming_a_tool_that_was_not_called_fails():
    draft = make_draft(sources=("get_forecast: 84 GW", "find_similar_days: 3 of 4", "get_weather: 106F"))
    assert any("get_weather" in f for f in draft_failures(draft))


def test_tool_name_must_match_as_a_whole_word():
    draft = make_draft(sources=("get_forecasts_v2", "find_similar_days"))
    assert any("get_forecasts_v2" in f for f in draft_failures(draft))


def test_curtail_needs_grid_data_and_similar_days():
    draft = make_draft(sources=("get_forecast: 84 GW",))
    failures = draft_failures(draft, called={"get_forecast"})
    assert failures == ["Curtail is grounded: a curtail call needs a find_similar_days call first."]

    draft = make_draft(sources=("find_similar_days: 3 of 4",))
    failures = draft_failures(draft, called={"find_similar_days"})
    assert failures == ["Curtail is grounded: a curtail call needs a grid-data tool call first."]


def test_curtail_needs_at_least_one_evidence_item():
    failures = draft_failures(make_draft(sources=()))
    assert failures == ["Curtail is grounded: a curtail call needs at least one evidence item."]
    assert draft_failures(make_draft(decision="no_action", sources=())) == []


def test_monthly_cap_is_a_hard_check():
    capped = [f for f in draft_failures(make_draft(), left=0) if f.startswith("Monthly cap")]
    assert len(capped) == 1
    assert draft_failures(make_draft(), left=1) == []
    # A new window on a day that already has a curtail revises that day's event.
    assert draft_failures(make_draft(), left=0, curtailed_today=True) == []
    # The cap limits curtail days only.
    assert draft_failures(make_draft(decision="stand_by"), left=0) == []


def test_every_objection_needs_one_response_with_a_reason():
    objections = ["Window ignores notice time", "Wind is rising"]
    one = [ObjectionResponse(objection=objections[0], response="accept", reason="Moved start to 4 p.m.")]
    assert any("2 objection(s)" in f for f in draft_failures(make_draft(responses=one), objections=objections))

    blank = one + [ObjectionResponse(objection=objections[1], response="rebut", reason="  ")]
    assert any("needs a reason" in f for f in draft_failures(make_draft(responses=blank), objections=objections))

    full = one + [ObjectionResponse(objection=objections[1], response="rebut", reason="get_forecast shows wind flat")]
    assert draft_failures(make_draft(responses=full), objections=objections) == []


def test_review_objections_must_match_verdict():
    draft = make_draft()
    assert check_review(Review(verdict="approve", objections=[], round=0), draft) == []
    assert check_review(Review(verdict="approve", objections=["x"], round=0), draft)
    assert check_review(Review(verdict="revise", objections=[], round=0), draft)
    assert check_review(Review(verdict="downgrade", objections=[], round=0), draft)


def test_downgrade_only_from_curtail():
    review = Review(verdict="downgrade", objections=["Evidence is thin"], round=0)
    assert check_review(review, make_draft(decision="curtail")) == []
    failures = check_review(review, make_draft(decision="stand_by"))
    assert failures and failures[0].startswith("Downgrade only from curtail")
