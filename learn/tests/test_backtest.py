"""baseline_policy(): alert to curtail, no alert to no_action, and unscorable
days kept apart from the outcome labels. replay_day(): one day's decision scan
on data loaded once. run_backtest(): replays a list of days and labels each
scored call. All inputs are SYNTHETIC."""

import csv
import io
import json
import os
from dataclasses import fields, replace
from datetime import date, datetime

import pandas as pd
import pytest

import learn.backtest
from learn.backtest import (
    CAP_COUNT_NOTE,
    DOLLAR_NOTE,
    LIMITATIONS,
    MAX_CURTAIL_DAYS_PER_MONTH,
    NOTICE_HOURS,
    DayCall,
    _apply_notice,
    _cap_count_complete,
    baseline_policy,
    replay_day,
    run_backtest,
)
from schemas import RiskRecord, RiskResult
from schemas.window import TimeWindow
from sense.config import CT, REPO_ROOT, SenseConfig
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
        # unscored with a curtail: an unscored day can never carry a curtail decision
        {"scored": False, "decision": "curtail", "window": TimeWindow(start_hour=16, end_hour=18), "reason": "x"},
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
    item = LIMITATIONS[0]
    assert "2 hours" in item and "enforced" in item and "DOLLAR_NOTE" in item
    assert not any("not enforced" in i.lower() or "not part of this run" in i for i in LIMITATIONS)
    doc = learn.backtest.__doc__
    assert "2 hours" in doc and "never edits a call" in doc and "not enforced" not in doc.lower()
    assert "not part of this run" not in doc and "DOLLAR_NOTE" in doc


def test_the_dollar_note_is_a_limitation_names_its_source_and_keeps_no_second_copy_of_the_numbers():
    assert DOLLAR_NOTE in LIMITATIONS
    for phrase in ("decide/bench/facility.json", "sha256", "never subtracted", "Miss one and they don't",
                   "both readings", "regret"):
        assert phrase in DOLLAR_NOTE, phrase
    for number in ("15,000", "15000", "$200", "200/MWh"):
        assert number not in DOLLAR_NOTE, number


def test_the_dollar_note_flags_day_1_calls_and_the_retrospective_2023_summer():
    assert "day-1" in DOLLAR_NOTE and "p = 1.0 by rule" in DOLLAR_NOTE
    assert "2023 dollars are a retrospective check" in DOLLAR_NOTE and "CALIBRATION_NOTE" in DOLLAR_NOTE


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

    def policy(result, unscored_reason, events_used):
        if result is None:
            return baseline_policy(None, unscored_reason, events_used)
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

    def recording_baseline(result, unscored_reason, events_used):
        received.append(result)
        return baseline_policy(result, unscored_reason, events_used)

    days = [OFF_PEAK_DAY, PEAK_DAY]
    default = run_backtest(july, _fourcp(), days, cfg)
    recorded = run_backtest(july, _fourcp(), days, cfg, policy=recording_baseline)
    pd.testing.assert_frame_equal(default, recorded)
    for day, result, (_, row) in zip(days, received, default.iterrows()):
        replay = replay_day(day, july, cfg)
        assert result == replay.result
        assert row["decision"] == replay.call.decision


def test_policy_cannot_score_a_day_the_scan_could_not(tmp_path, july):
    def always_no_action(result, unscored_reason, events_used):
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
        "notice_applied", "notice_window_start", "notice_window_end",
        "cap_applied", "events_used_before", "uncapped_window_start", "uncapped_window_end",
        "cap_count_complete", "calibration_kind", "calibration_year", "calibration_source",
    ]
    assert len(df) == len(days)
    assert list(df["day"]) == days
    assert df["scored"].all()


# ---------------------------------------------------------------- step 4: monthly cap

CURTAIL = ("curtail", (16, 18))
CAP_REASON = "cap reached: 3 of 3 curtail days used this month"


def _by_day(calls: dict, default):
    """Stub policy: a fixed (decision, window) per scan date, ``default`` otherwise;
    a day the scan could not score stays unscored."""

    def policy(result, unscored_reason, events_used):
        if result is None:
            return baseline_policy(None, unscored_reason, events_used)
        decision, window = calls.get(result.record.timestamp.date(), default)
        w = None if window is None else TimeWindow(start_hour=window[0], end_hour=window[1])
        return DayCall(scored=True, decision=decision, window=w)

    return policy


def _without_forecast(data: SenseData, day: date) -> SenseData:
    """SYNTHETIC gap: no load-forecast rows for ``day``, so its scan raises NotScorableError."""
    lf = data.load_forecast
    return replace(data, load_forecast=lf[lf["interval_start"].dt.date != day])


@pytest.fixture(scope="module")
def month_turn():
    """SYNTHETIC data for 26 July - 4 August 2025."""
    return make_data(date(2025, 7, 26), 10)


def test_cap_text_is_stated_exactly():
    assert MAX_CURTAIL_DAYS_PER_MONTH == 3
    assert CAP_COUNT_NOTE == (
        "The running count includes only curtailments on the days supplied, so it may "
        "underestimate the real monthly usage. Policies can react to events_used, so "
        "decisions on partial inputs (such as the nine evaluation cases) are hypothetical "
        "and may differ from a full-season run. Treat them as hypothetical until a "
        "full-season run confirms them."
    )

    def flat(s):  # docstrings wrap lines
        return " ".join(s.split())

    assert any(CAP_COUNT_NOTE in item for item in LIMITATIONS)
    assert CAP_COUNT_NOTE in flat(learn.backtest.__doc__)
    assert CAP_COUNT_NOTE in flat(run_backtest.__doc__)


def test_a_five_curtail_days_in_a_month_give_three_curtails_then_two_stand_bys(tmp_path, july):
    days = [date(2025, 7, d) for d in range(2, 7)]
    df = run_backtest(july, _fourcp(), days, _cfg(tmp_path), policy=_force(*CURTAIL))
    assert list(df["decision"]) == ["curtail"] * 3 + ["stand_by"] * 2
    assert list(df["cap_applied"]) == [False] * 3 + [True] * 2
    assert list(df["events_used_before"]) == [0, 1, 2, 3, 3]
    capped, kept = df[df["cap_applied"]], df[~df["cap_applied"]]
    assert capped["window_start"].isna().all() and capped["window_end"].isna().all()
    assert list(capped["uncapped_window_start"]) == [16, 16]
    assert list(capped["uncapped_window_end"]) == [18, 18]
    assert list(capped["reason"]) == [CAP_REASON, CAP_REASON]
    assert kept["uncapped_window_start"].isna().all() and kept["uncapped_window_end"].isna().all()
    # Real classify(): a curtail on a non-peak day is a false alarm; stand_by is a correct pass.
    assert list(df["label"]) == ["false_alarm"] * 3 + ["correct_pass"] * 2


def test_b_the_count_starts_again_each_month(tmp_path, month_turn):
    days = [date(2025, 7, d) for d in range(27, 32)] + [date(2025, 8, d) for d in range(1, 5)]
    df = run_backtest(month_turn, _fourcp(), days, _cfg(tmp_path), policy=_force(*CURTAIL))
    assert list(df["events_used_before"]) == [0, 1, 2, 3, 3, 0, 1, 2, 3]
    assert list(df["decision"]) == ["curtail"] * 3 + ["stand_by"] * 2 + ["curtail"] * 3 + ["stand_by"]


def test_c_stand_by_no_action_and_unscored_days_use_no_curtail_day(tmp_path, july):
    gap = _without_forecast(july, date(2025, 7, 4))
    calls = {date(2025, 7, 2): ("stand_by", None), date(2025, 7, 3): ("no_action", None)}
    days = [date(2025, 7, d) for d in range(2, 9)]
    df = run_backtest(gap, _fourcp(), days, _cfg(tmp_path), policy=_by_day(calls, default=CURTAIL))
    assert list(df["scored"]) == [True, True, False, True, True, True, True]
    assert list(df["decision"]) == ["stand_by", "no_action", None, "curtail", "curtail", "curtail", "stand_by"]
    assert list(df["events_used_before"]) == [0, 0, 0, 0, 1, 2, 3]
    assert list(df["cap_applied"]) == [False] * 6 + [True]


def test_c2_an_unscored_day_is_supplied_but_uses_no_curtail_day(tmp_path, july):
    """1-8 July with 4 July unscored: the count is complete on every row, and
    4 July leaves the count where it was."""
    gap = _without_forecast(july, date(2025, 7, 4))
    calls = {date(2025, 7, 1): ("no_action", None)}
    days = [date(2025, 7, d) for d in range(1, 9)]
    df = run_backtest(gap, _fourcp(), days, _cfg(tmp_path), policy=_by_day(calls, default=CURTAIL)).set_index("day")
    assert not df.loc[date(2025, 7, 4), "scored"]
    assert df.loc[date(2025, 7, 1), "decision"] == "no_action"
    assert df["cap_count_complete"].all()
    assert df.loc[date(2025, 7, 5), "events_used_before"] == df.loc[date(2025, 7, 4), "events_used_before"]


def test_d_unsorted_days_give_the_same_values_in_the_order_given(tmp_path, july):
    cfg, policy = _cfg(tmp_path), _force(*CURTAIL)
    in_order = [date(2025, 7, d) for d in range(2, 7)]
    shuffled = [in_order[i] for i in (3, 0, 4, 2, 1)]
    a = run_backtest(july, _fourcp(), in_order, cfg, policy=policy)
    b = run_backtest(july, _fourcp(), shuffled, cfg, policy=policy)
    assert list(b["day"]) == shuffled
    pd.testing.assert_frame_equal(b.set_index("day").loc[in_order].reset_index(), a)


def test_e_policy_receives_the_curtail_days_used_so_far_in_date_order(tmp_path, july):
    seen = []
    curtail = _force(*CURTAIL)

    def recording(result, unscored_reason, events_used):
        seen.append((result.record.timestamp.date(), events_used))
        return curtail(result, unscored_reason, events_used)

    days = [date(2025, 7, d) for d in (6, 2, 4, 3, 5)]
    run_backtest(july, _fourcp(), days, _cfg(tmp_path), policy=recording)
    assert seen == [(date(2025, 7, d), n) for d, n in zip(range(2, 7), [0, 1, 2, 3, 3])]


@pytest.mark.parametrize(
    "last_day, label",
    [(PEAK_DAY, "miss"), (date(2025, 7, 13), "correct_pass")],
    ids=["capped_peak_day_is_a_miss", "capped_off_peak_day_is_a_correct_pass"],
)
def test_f_a_capped_day_is_labelled_as_stand_by(tmp_path, july, last_day, label):
    """Uncapped, a 16-18 curtail on PEAK_DAY is a hit (test_forced_call_gets_its_label)."""
    earlier = [date(2025, 7, d) for d in (10, 11, 12)]
    assert max(earlier) < last_day  # the three curtail days come first in date order
    row = run_backtest(july, _fourcp(), earlier + [last_day], _cfg(tmp_path), policy=_force(*CURTAIL)).iloc[-1]
    assert row["cap_applied"] and row["decision"] == "stand_by"
    assert row["label"] == label


def test_unscored_day_cannot_be_curtailed(tmp_path, july):
    def always_curtail(result, unscored_reason, events_used):
        return DayCall(scored=True, decision="curtail", window=TimeWindow(start_hour=16, end_hour=18))

    gap = _without_forecast(july, OFF_PEAK_DAY)
    with pytest.raises(ValueError, match="could not score"):
        run_backtest(gap, _fourcp(), [OFF_PEAK_DAY], _cfg(tmp_path), policy=always_curtail)


# ---------------------------------------------------------------- cap_count_complete


def test_h_a_full_month_so_far_is_complete_on_every_row(tmp_path, july):
    assert all(_cap_count_complete([date(2025, 7, d) for d in range(1, 32)], _cfg(tmp_path)).values())
    df = run_backtest(july, _fourcp(), [date(2025, 7, d) for d in range(1, 6)], _cfg(tmp_path))
    assert list(df["cap_count_complete"]) == [True] * 5


def test_i_a_missing_early_day_makes_later_days_incomplete(tmp_path):
    days = [date(2025, 7, d) for d in range(1, 11) if d != 4]
    flags = _cap_count_complete(days, _cfg(tmp_path))
    assert [flags[d] for d in days] == [True] * 3 + [False] * 6


@pytest.mark.parametrize("day", [date(2025, 6, 1), date(2025, 7, 1), date(2025, 9, 1)])
def test_j_the_first_day_of_a_month_is_complete_alone(tmp_path, day):
    assert _cap_count_complete([day], _cfg(tmp_path)) == {day: True}


def test_k_a_june_gap_does_not_affect_july(tmp_path):
    june, july_days = [date(2025, 6, d) for d in (1, 2, 4)], [date(2025, 7, d) for d in (1, 2, 3)]
    flags = _cap_count_complete(june + july_days, _cfg(tmp_path))
    assert [flags[d] for d in june] == [True, True, False]
    assert all(flags[d] for d in july_days)


def test_l_unsorted_input_gives_the_same_flags(tmp_path):
    days, cfg = [date(2025, 7, d) for d in (1, 2, 3, 5, 6)], _cfg(tmp_path)
    assert _cap_count_complete(days[::-1], cfg) == _cap_count_complete(days, cfg)


def test_m_the_nine_evaluation_days_alone_are_all_incomplete(tmp_path):
    """No case is on the 1st and no case month has its earlier days supplied, so
    every flag is False: cap decisions on these days alone are hypothetical."""
    with (REPO_ROOT / "learn" / "eval_cases.csv").open(newline="") as f:
        days = [date.fromisoformat(r["day"]) for r in csv.DictReader(f)]
    flags = _cap_count_complete(days, _cfg(tmp_path))
    assert len(flags) == 9 and not any(flags.values())
    assert flags[date(2023, 6, 27)] is False


# ---------------------------------------------------------------- step 9a: facility notice


def test_notice_a_window_starting_exactly_at_decision_plus_notice_is_allowed(tmp_path, july):
    """07:00 decision + 2 h: a window starting at 09:00 is allowed."""
    row = run_backtest(july, _fourcp(), [OFF_PEAK_DAY], _cfg(tmp_path), policy=_force("curtail", (9, 12))).iloc[0]
    assert row["decision"] == "curtail" and not row["notice_applied"]
    assert (row["window_start"], row["window_end"]) == (9, 12)
    assert pd.isna(row["notice_window_start"]) and pd.isna(row["notice_window_end"])


def test_notice_a_window_one_hour_earlier_is_blocked(tmp_path, july):
    row = run_backtest(july, _fourcp(), [OFF_PEAK_DAY], _cfg(tmp_path), policy=_force("curtail", (8, 12))).iloc[0]
    assert row["decision"] == "stand_by" and row["notice_applied"]
    assert (row["notice_window_start"], row["notice_window_end"]) == (8, 12)
    assert pd.isna(row["window_start"]) and pd.isna(row["window_end"])
    assert row["reason"] == "notice: the facility needs 2 h notice, so a curtail window can start at 09:00 at the earliest, not 08:00"
    assert row["label"] == "correct_pass"  # labelled as the stand_by it became
    assert not row["cap_applied"]


def test_notice_is_measured_from_the_decision_scan(tmp_path, july):
    cfg = _cfg(tmp_path)
    ok = run_backtest(july, _fourcp(), [OFF_PEAK_DAY], cfg, decision_hour=13, policy=_force("curtail", (15, 18))).iloc[0]
    blocked = run_backtest(july, _fourcp(), [OFF_PEAK_DAY], cfg, decision_hour=13, policy=_force("curtail", (14, 18))).iloc[0]
    assert ok["decision"] == "curtail" and not ok["notice_applied"]
    assert blocked["decision"] == "stand_by" and blocked["notice_applied"]
    assert "15:00 at the earliest, not 14:00" in blocked["reason"]


def test_notice_uses_minutes_and_central_time():
    """A 07:30 decision: 09:00 is 90 minutes ahead (blocked), 10:00 is 150 (allowed).
    The same instant given in UTC gives the same answer."""
    def curtail(start):
        return DayCall(scored=True, decision="curtail", window=TimeWindow(start_hour=start, end_hour=start + 2))

    for as_of in (pd.Timestamp("2025-07-10 07:30", tz=CT), pd.Timestamp("2025-07-10 12:30", tz="UTC")):
        blocked, applied = _apply_notice(curtail(9), as_of)
        assert applied and blocked.decision == "stand_by" and blocked.window is None
        assert blocked.reason.endswith("can start at 09:30 at the earliest, not 09:00")
        allowed, applied = _apply_notice(curtail(10), as_of)
        assert not applied and allowed == curtail(10)  # returned unchanged, never edited
    with pytest.raises(ValueError, match="time zone"):
        _apply_notice(curtail(9), pd.Timestamp("2025-07-10 07:30"))


def test_notice_leaves_non_curtail_and_unscored_calls_unchanged(tmp_path, july):
    as_of = pd.Timestamp("2025-07-10 07:00", tz=CT)
    for call in (DayCall(scored=True, decision="stand_by"), DayCall(scored=True, decision="no_action"),
                 DayCall(scored=False, reason="NotScorableError: SYNTHETIC")):
        assert _apply_notice(call, as_of) == (call, False)
    gap = _without_forecast(july, OFF_PEAK_DAY)
    row = run_backtest(gap, _fourcp(), [OFF_PEAK_DAY], _cfg(tmp_path), policy=_force("curtail", (8, 12))).iloc[0]
    assert not row["scored"] and not row["notice_applied"] and pd.isna(row["notice_window_start"])


def test_notice_a_blocked_call_does_not_use_a_cap_day(tmp_path, july):
    calls = {date(2025, 7, 2): ("curtail", (8, 12))}  # blocked by the notice
    days = [date(2025, 7, d) for d in range(2, 7)]
    df = run_backtest(july, _fourcp(), days, _cfg(tmp_path), policy=_by_day(calls, default=CURTAIL))
    assert list(df["notice_applied"]) == [True, False, False, False, False]
    assert list(df["events_used_before"]) == [0, 0, 1, 2, 3]
    assert list(df["decision"]) == ["stand_by", "curtail", "curtail", "curtail", "stand_by"]
    assert list(df["cap_applied"]) == [False, False, False, False, True]


def test_notice_replay_day_and_run_backtest_agree(tmp_path, july):
    """At a 17:00 decision the baseline's window starts at 17:00, inside the notice."""
    cfg = _cfg(tmp_path)
    days = [date(2025, 7, 1), OFF_PEAK_DAY]
    df = run_backtest(july, _fourcp(), days, cfg, decision_hour=17)
    for day, (_, row) in zip(days, df.iterrows()):
        replay = replay_day(day, july, cfg, decision_hour=17)
        expected, applied = _apply_notice(replay.call, replay.as_of)
        assert row["as_of"] == replay.as_of and row["peak_probability"] == replay.peak_probability
        assert row["decision"] == expected.decision and row["notice_applied"] == applied
        window = (None, None) if expected.window is None else (expected.window.start_hour, expected.window.end_hour)
        assert (None if pd.isna(row["window_start"]) else row["window_start"],
                None if pd.isna(row["window_end"]) else row["window_end"]) == window
    assert df["notice_applied"].any()  # 1 July: no month peak yet, so the baseline curtails at 17:00


FACILITY = REPO_ROOT / "decide" / "bench" / "facility.json"


@pytest.mark.skipif(not FACILITY.is_file(), reason="decide/bench/facility.json is not on this branch")
def test_the_bench_facility_profile_matches_the_backtest_constants():
    profile = json.loads(FACILITY.read_text())
    assert profile["notice_hours"] == NOTICE_HOURS
    assert profile["max_events_per_month"] == MAX_CURTAIL_DAYS_PER_MONTH


COMMITTED_BASELINE = REPO_ROOT / "learn" / "runs" / "baseline-2023-2024" / "backtest.csv"
NOTICE_COLUMNS = ["notice_applied", "notice_window_start", "notice_window_end"]


@pytest.mark.skipif(os.environ.get("RUN_SLOW_TESTS") != "1", reason="real-data baseline comparison; set RUN_SLOW_TESTS=1")
def test_the_committed_2023_2024_baseline_is_unchanged_except_the_notice_columns():
    """Every committed baseline row and column, except the three notice columns
    (so this stays valid after a rerun with them is committed). At the 07:00
    decision every baseline window starts at 13:00 or later, so no row is blocked."""
    from learn.calibration import leave_one_summer_out_calibrations
    from learn.run import _csv, season_days
    from sense.fourcp import load_4cp
    from sense.store import SenseData

    data = SenseData.load(REPO_ROOT / "data" / "backtest")
    cfg = SenseConfig()
    cals = leave_one_summer_out_calibrations(data, cfg)
    new = run_backtest(data, load_4cp(), season_days([2023, 2024], cfg), cfg, calibrations=cals)
    assert not new["notice_applied"].any()
    fresh = pd.read_csv(io.BytesIO(_csv(new))).drop(columns=NOTICE_COLUMNS)
    committed = pd.read_csv(COMMITTED_BASELINE)
    committed = committed.drop(columns=[c for c in NOTICE_COLUMNS if c in committed.columns])
    pd.testing.assert_frame_equal(fresh, committed)
