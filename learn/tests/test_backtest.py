"""baseline_policy(): alert to curtail, no alert to no_action, and unscorable
days kept apart from the outcome labels. replay_day(): one day's decision scan
on data loaded once. run_backtest(): replays a list of days and labels each
scored call. All inputs are SYNTHETIC."""

from dataclasses import fields, replace
from datetime import date, datetime

import pandas as pd
import pytest

import learn.backtest
from learn.backtest import LIMITATIONS, DayCall, baseline_policy, replay_day, run_backtest
from schemas import RiskRecord, RiskResult
from schemas.window import TimeWindow
from sense.config import CT, SenseConfig
from sense.fourcp import load_4cp
from sense.schedule import run_scan, scan_times
from sense.store import SenseData, dataset_path, save_frame
from sense.tests.synthetic import make_data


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


# ---------------------------------------------------------------- replay_day


@pytest.fixture(scope="module")
def july():
    """SYNTHETIC data for 1-20 July 2025."""
    return make_data(date(2025, 7, 1), 20)


def _cfg(tmp_path, sd=1_500.0) -> SenseConfig:
    return SenseConfig(data_dir=tmp_path / "data", forecast_error_sd_mw=sd)


def _save_processed(data: SenseData, cfg: SenseConfig) -> None:
    """Write the SYNTHETIC frames where run_scan reads them (under tmp_path only)."""
    start, end = pd.Timestamp("2025-07-01", tz=CT), pd.Timestamp("2025-07-21", tz=CT)
    for f in fields(SenseData):
        df = getattr(data, f.name)
        if df is not None:
            save_frame(df, dataset_path(cfg.processed_dir, f.name, start, end))


@pytest.mark.parametrize("day", [date(2025, 7, 1), date(2025, 7, 10), date(2025, 7, 15)])
def test_replay_day_matches_run_scan(tmp_path, july, day):
    """Same answer as run_scan reading files, for a no-month-peak day and normal days."""
    cfg = _cfg(tmp_path)
    _save_processed(july, cfg)
    replay = replay_day(day, july, cfg)

    snap, result = run_scan(replay.as_of, cfg)
    assert result is not None
    assert replay.call == baseline_policy(result)
    assert replay.peak_probability == result.record.peak_probability
    assert replay.baseline_alert == result.record.baseline_alert
    assert replay.forecast_peak_mw == result.features["forecast_peak_mw"]
    assert replay.forecast_peak_hour == result.features["forecast_peak_hour"]
    assert replay.month_to_date_peak_mw == snap.month_to_date_peak_mw


def test_uncalibrated_config_gives_an_unscored_day_with_a_reason(tmp_path, july):
    """10 July has a month-to-date peak, so score() needs sd and raises NotCalibratedError."""
    replay = replay_day(date(2025, 7, 10), july, _cfg(tmp_path, sd=None))
    assert not replay.call.scored
    assert replay.call.decision is None
    assert replay.call.reason.startswith("NotCalibratedError: forecast_error_sd_mw is not set")
    assert replay.peak_probability is None and replay.baseline_alert is None
    # The snapshot's numbers are still reported.
    assert replay.forecast_peak_mw is not None and replay.month_to_date_peak_mw is not None


def test_day_without_a_load_forecast_is_unscored(tmp_path, july):
    """SYNTHETIC gap: drop every load-forecast row for 10 July, so the 7 a.m.
    snapshot has no hours ahead and score() raises NotScorableError (no patching)."""
    day = date(2025, 7, 10)
    lf = july.load_forecast
    gap = replace(july, load_forecast=lf[lf["interval_start"].dt.date != day])
    replay = replay_day(day, gap, _cfg(tmp_path))
    assert not replay.call.scored
    assert replay.call.decision is None
    assert "NotScorableError" in replay.call.reason
    assert replay.peak_probability is None and replay.baseline_alert is None
    assert replay.forecast_peak_mw is None and replay.forecast_peak_hour is None


def test_decision_scan_is_7am_central(tmp_path, july):
    replay = replay_day(date(2025, 7, 10), july, _cfg(tmp_path))
    assert replay.as_of == pd.Timestamp("2025-07-10 07:00", tz=CT)
    assert replay.as_of.utcoffset() == pd.Timedelta(hours=-5)  # CDT


def test_decision_hour_picks_that_scan(tmp_path, july):
    cfg = _cfg(tmp_path)
    assert replay_day(date(2025, 7, 10), july, cfg, decision_hour=13).as_of.hour == 13
    with pytest.raises(ValueError, match="no scan at 20:00"):
        replay_day(date(2025, 7, 10), july, cfg, decision_hour=20)


def test_day_outside_the_season_is_refused(tmp_path, july):
    cfg = _cfg(tmp_path)
    day = date(2025, 5, 15)
    assert scan_times(day, cfg) == []
    with pytest.raises(ValueError, match="outside the season"):
        replay_day(day, july, cfg)


# ---------------------------------------------------------------- run_backtest

PEAK_DAY = date(2025, 7, 15)  # July's SYNTHETIC 4CP day
OFF_PEAK_DAY = date(2025, 7, 10)


def _fourcp(drop_month: int | None = None, extra_july: bool = False) -> pd.DataFrame:
    """SYNTHETIC official 4CP table with load_4cp()'s columns: one peak per
    month of the 2025 season. July's is PEAK_DAY, published at 17:00 (interval
    start 16:45 if read as the end, 17:00 if read as the start)."""
    published = {6: "2025-06-20 17:00", 7: "2025-07-15 17:00", 8: "2025-08-18 17:00", 9: "2025-09-04 17:30"}
    rows = [(m, t) for m, t in published.items() if m != drop_month]
    if extra_july:
        rows.append((7, "2025-07-16 17:00"))
    return pd.DataFrame(
        {
            "year": [2025] * len(rows),
            "month": [m for m, _ in rows],
            "interval_time_published": [pd.Timestamp(t, tz=CT) for _, t in rows],
            "interval_convention": ["unconfirmed (start or end of interval)"] * len(rows),
            "demand_mw": [80_000.0] * len(rows),
            "source_doc_id": ["synthetic"] * len(rows),
            "source_published_at": ["2025-11-24T08:38:19-06:00"] * len(rows),
        }
    )


def _force(decision: str, window: tuple[int, int] | None = None):
    """Stub policy: the same scored call on every day the scan could score;
    a day it could not score stays unscored."""

    def policy(result, unscored_reason):
        if result is None:
            return baseline_policy(None, unscored_reason)
        w = None if window is None else TimeWindow(start_hour=window[0], end_hour=window[1])
        return DayCall(scored=True, decision=decision, window=w)

    return policy


def test_synthetic_4cp_table_has_the_load_4cp_shape():
    real, fake = load_4cp(), _fourcp()
    assert list(fake.columns) == list(real.columns)
    assert str(fake["interval_time_published"].dt.tz) == str(real["interval_time_published"].dt.tz)


@pytest.mark.parametrize(
    "decision, window, day, label",
    [
        ("curtail", (16, 18), PEAK_DAY, "hit"),
        ("curtail", (12, 14), PEAK_DAY, "miss"),
        ("curtail", (16, 18), OFF_PEAK_DAY, "false_alarm"),
        ("no_action", None, OFF_PEAK_DAY, "correct_pass"),
        ("no_action", None, PEAK_DAY, "miss"),
    ],
    ids=["hit", "curtail_wrong_window_miss", "false_alarm", "correct_pass", "no_action_on_peak_miss"],
)
def test_forced_call_gets_its_label(tmp_path, july, decision, window, day, label):
    df = run_backtest(july, _fourcp(), [day], _cfg(tmp_path), policy=_force(decision, window))
    row = df.iloc[0]
    assert row["scored"]
    assert row["decision"] == decision
    assert row["label"] == label
    if window is None:
        assert pd.isna(row["window_start"]) and pd.isna(row["window_end"])
    else:
        assert (row["window_start"], row["window_end"]) == window


def test_unscored_day_has_no_label_and_keeps_its_reason(tmp_path, july):
    """sd=None: 10 July has a month-to-date peak, so score() raises NotCalibratedError."""
    df = run_backtest(july, _fourcp(), [OFF_PEAK_DAY], _cfg(tmp_path, sd=None))
    row = df.iloc[0]
    assert not row["scored"]
    assert row["label"] is None
    assert row["decision"] is None
    assert row["convention_sensitive"] is None
    assert row["reason"].startswith("NotCalibratedError")


def test_classify_is_never_called_for_an_unscored_day(tmp_path, july, monkeypatch):
    """sd=None: 1 July has no month peak yet, so it is scored; 10 July is not."""
    seen = []
    real_classify = learn.backtest.classify

    def spy(decision, window, day, *args, **kwargs):
        seen.append(day)
        return real_classify(decision, window, day, *args, **kwargs)

    monkeypatch.setattr(learn.backtest, "classify", spy)
    df = run_backtest(july, _fourcp(), [date(2025, 7, 1), OFF_PEAK_DAY], _cfg(tmp_path, sd=None))
    assert list(df["scored"]) == [True, False]
    assert seen == [date(2025, 7, 1)]


def test_default_policy_is_the_baseline_rule_given_the_scans_risk_result(tmp_path, july):
    cfg = _cfg(tmp_path)
    received = []

    def recording_baseline(result, unscored_reason):
        received.append(result)
        return baseline_policy(result, unscored_reason)

    days = [OFF_PEAK_DAY, PEAK_DAY]
    default = run_backtest(july, _fourcp(), days, cfg)
    recorded = run_backtest(july, _fourcp(), days, cfg, policy=recording_baseline)
    pd.testing.assert_frame_equal(default, recorded)
    for day, result, (_, row) in zip(days, received, default.iterrows()):
        replay = replay_day(day, july, cfg)
        assert result == replay.result
        assert row["decision"] == replay.call.decision


def test_policy_cannot_score_a_day_the_scan_could_not(tmp_path, july):
    def always_no_action(result, unscored_reason):
        return DayCall(scored=True, decision="no_action")

    with pytest.raises(ValueError, match="could not score"):
        run_backtest(july, _fourcp(), [OFF_PEAK_DAY], _cfg(tmp_path, sd=None), policy=always_no_action)


def test_missing_4cp_month_is_refused(tmp_path, july):
    with pytest.raises(ValueError, match="no official 4CP row for 2025-07"):
        run_backtest(july, _fourcp(drop_month=7), [OFF_PEAK_DAY], _cfg(tmp_path))


def test_4cp_month_listed_twice_is_refused(tmp_path, july):
    with pytest.raises(ValueError, match="more than one row for 2025-07"):
        run_backtest(july, _fourcp(extra_july=True), [OFF_PEAK_DAY], _cfg(tmp_path))


def test_duplicate_day_is_refused(tmp_path, july):
    with pytest.raises(ValueError, match="appears more than once"):
        run_backtest(july, _fourcp(), [OFF_PEAK_DAY, PEAK_DAY, OFF_PEAK_DAY], _cfg(tmp_path))


def test_day_outside_the_season_is_refused_before_any_replay(tmp_path, july, monkeypatch):
    def no_replay(*args, **kwargs):
        raise AssertionError("replay_day must not run before the days are checked")

    monkeypatch.setattr(learn.backtest, "replay_day", no_replay)
    with pytest.raises(ValueError, match="outside the season"):
        run_backtest(july, _fourcp(), [OFF_PEAK_DAY, date(2025, 5, 15)], _cfg(tmp_path))


def test_convention_is_passed_to_classify(tmp_path, july):
    """July's peak is published at 17:00. Read as the end, the interval starts at
    16:45 (hour 16); read as the start, at 17:00. A 17-19 window hits only under
    "start". The default is "end"."""
    cfg, policy = _cfg(tmp_path), _force("curtail", (17, 19))
    end = run_backtest(july, _fourcp(), [PEAK_DAY], cfg, policy=policy).iloc[0]
    start = run_backtest(july, _fourcp(), [PEAK_DAY], cfg, convention="start", policy=policy).iloc[0]
    assert end["label"] == "miss"
    assert start["label"] == "hit"
    assert end["convention_sensitive"] and start["convention_sensitive"]


def test_one_row_per_day_in_order_with_the_agreed_columns(tmp_path, july):
    days = [date(2025, 7, d) for d in (3, 10, 15, 18)]
    df = run_backtest(july, _fourcp(), days, _cfg(tmp_path))
    assert list(df.columns) == [
        "day", "as_of", "scored", "reason", "decision", "window_start", "window_end",
        "label", "convention_sensitive", "peak_probability", "baseline_alert",
        "forecast_peak_mw", "forecast_peak_hour", "month_to_date_peak_mw",
    ]
    assert len(df) == len(days)
    assert list(df["day"]) == days
    assert df["scored"].all()
