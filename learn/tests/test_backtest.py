"""baseline_policy(): alert to curtail, no alert to no_action, and unscorable
days kept apart from the outcome labels. All inputs are SYNTHETIC."""

from datetime import datetime

import pytest

import learn.backtest
from learn.backtest import LIMITATIONS, DayCall, baseline_policy
from schemas import RiskRecord, RiskResult
from schemas.window import TimeWindow
from sense.config import CT


def _result(alert: bool, window=(16, 18), p=0.7, method="normal-forecast-error") -> RiskResult:
    """SYNTHETIC RiskResult for the 7 a.m. scan on 2024-08-20."""
    return RiskResult(
        record=RiskRecord(
            timestamp=datetime(2024, 8, 20, 7, tzinfo=CT),
            peak_probability=p,
            likely_window=TimeWindow(start_hour=window[0], end_hour=window[1]),
            top_drivers=["driver 1", "driver 2", "driver 3"],
            baseline_alert=alert,
        ),
        method=method,
        features={},
        reasons=[],
    )


# ---------------------------------------------------------------- scored days


def test_alert_curtails_over_the_likely_window():
    call = baseline_policy(_result(alert=True, window=(15, 19)))
    assert call.scored
    assert call.decision == "curtail"
    assert call.window == TimeWindow(start_hour=15, end_hour=19)
    assert call.reason is None


def test_no_alert_is_no_action_without_a_window():
    call = baseline_policy(_result(alert=False, p=0.2))
    assert call.scored
    assert call.decision == "no_action"
    assert call.window is None


def test_no_month_peak_yet_curtails():
    """First day of a month: score() gives p=1 and the alert fires, so the policy curtails."""
    call = baseline_policy(_result(alert=True, p=1.0, method="no-month-peak"))
    assert call.decision == "curtail"


# ---------------------------------------------------------------- unscorable days


def test_unscorable_day_has_no_decision_and_keeps_its_reason():
    call = baseline_policy(None, unscored_reason="NotCalibratedError: forecast_error_sd_mw is not set")
    assert not call.scored
    assert call.decision is None  # not "no_action": excluded from the outcome totals
    assert call.window is None
    assert call.reason.startswith("NotCalibratedError")


@pytest.mark.parametrize("reason", [None, ""])
def test_unscorable_day_needs_a_reason(reason):
    with pytest.raises(ValueError, match="reason"):
        baseline_policy(None, unscored_reason=reason)


def test_scored_result_with_an_unscored_reason_is_refused():
    with pytest.raises(ValueError, match="unscored_reason"):
        baseline_policy(_result(alert=True), unscored_reason="should not be here")


# ---------------------------------------------------------------- DayCall rules


@pytest.mark.parametrize(
    "kwargs",
    [
        {"scored": False, "decision": "no_action", "reason": "x"},  # unscored with a decision
        {"scored": False, "window": TimeWindow(start_hour=16, end_hour=18), "reason": "x"},
        {"scored": False},  # unscored without a reason
        {"scored": True},  # scored without a decision
        {"scored": True, "decision": "curtail"},  # curtail without a window
        {"scored": True, "decision": "no_action", "window": TimeWindow(start_hour=16, end_hour=18)},
        {"scored": True, "decision": "stand_by", "window": TimeWindow(start_hour=16, end_hour=18)},
    ],
)
def test_inconsistent_day_calls_are_refused(kwargs):
    with pytest.raises(ValueError):
        DayCall(**kwargs)


def test_stand_by_is_a_valid_scored_call():
    """A Skeptic downgrade arrives as stand_by; it needs no window."""
    assert DayCall(scored=True, decision="stand_by").decision == "stand_by"


# ---------------------------------------------------------------- limitations


def test_notice_limitation_is_stated():
    assert any("2 hours" in item and "dollar" in item for item in LIMITATIONS)
    assert "2 hours" in learn.backtest.__doc__
