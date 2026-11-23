"""Step 7: the honesty test. SYNTHETIC data except the one real-data test, which
runs only with RUN_SLOW_TESTS=1."""

import os
from dataclasses import fields, replace
from datetime import date

import pandas as pd
import pytest

import learn.backtest
import learn.calibration
import learn.honesty
import sense.risk
import sense.snapshot
from learn.backtest import BACKTEST_COLUMNS, HONESTY_NOTE, LIMITATIONS, DayCall, decision_time, run_backtest
from learn.calibration import leave_one_summer_out_calibrations
from learn.honesty import (
    DECISION_PATH_COLUMNS, LABEL_DERIVED_COLUMNS, Leak, check_records, differing_cells, honesty_check, known_time,
    label_independence_check, leak_dataset, poison_after, scramble_fourcp, snapshot_diff,
)
from learn.tests.test_backtest import CURTAIL, _force, _fourcp, _without_forecast
from learn.tests.test_calibration import _bumped, _concat
from learn.tests.test_calibration import _fourcp as _fourcp_2023_2024
from schemas.window import TimeWindow
from sense.config import CT, REPO_ROOT, SenseConfig
from sense.snapshot import build_snapshot
from sense.tests.synthetic import make_data
from sense.timeutil import next_day_start

AS_OF = pd.Timestamp("2025-07-10 07:00", tz=CT)


@pytest.fixture(scope="module")
def july():
    """SYNTHETIC data for 1-20 July 2025."""
    return make_data(date(2025, 7, 1), 20)


@pytest.fixture
def cfg(tmp_path) -> SenseConfig:
    return SenseConfig(data_dir=tmp_path / "data", forecast_error_sd_mw=1_500.0)


def _broken(dataset):
    """A known_at that skips the time cut for ONE dataset (the selection rule found
    in sense/snapshot.py:known_at); every other dataset is still cut."""
    real = sense.snapshot.known_at

    def known_at(data, as_of, cfg):
        cut = real(data, as_of, cfg)
        if dataset in ("weather_forecast", "weather_observed"):
            kind = "forecast" if dataset == "weather_forecast" else "observed"
            w = pd.concat([cut.weather[cut.weather["kind"] != kind], data.weather[data.weather["kind"] == kind]])
            return replace(cut, weather=w)
        return replace(cut, **{dataset: getattr(data, dataset)})

    return known_at


def _no_allowance():
    """A known_at that ignores the weather publish allowance (it reads forecasts issued
    within the last weather_publish_lag_hours); the ERCOT cut is unchanged."""
    real = sense.snapshot.known_at

    def known_at(data, as_of, cfg):
        return real(data, as_of, replace(cfg, weather_publish_lag_hours=0.0))

    return known_at


# ---------------------------------------------------------------- (a), (b) poison_after


def test_a_poison_after_touches_only_rows_known_after_the_scan(july, cfg):
    p = poison_after(july, AS_OF, cfg)
    invented = 0
    for name in ("actual_load", "load_forecast", "wind", "solar", "weather"):
        orig, out = getattr(july, name), getattr(p.data, name)
        n = len(orig)
        after = (known_time(name, orig, cfg) > AS_OF).to_numpy()
        kept = out.iloc[:n]
        pd.testing.assert_frame_equal(kept[~after].reset_index(drop=True), orig[~after].reset_index(drop=True))
        assert after.any(), name
        a, b = orig[after].reset_index(drop=True), kept[after].reset_index(drop=True)
        if name == "actual_load":
            assert list(b["actual_load_mw"]) == pytest.approx(list(a["actual_load_mw"] + 50_000), abs=1e-6, rel=0)
        elif name == "load_forecast":
            assert list(b["forecast_load_mw"]) == pytest.approx(list(2 * a["forecast_load_mw"]), abs=1e-6, rel=0)
        elif name in ("wind", "solar"):
            assert list(b["forecast_mw"]) == pytest.approx(list(2 * a["forecast_mw"]), abs=1e-6, rel=0)
        else:
            assert list(b["temp_f"]) == pytest.approx(list(a["temp_f"] + 30), abs=1e-6, rel=0)
        extra = out.iloc[n:]
        assert (known_time(name, extra, cfg) > AS_OF).all()
        invented += len(extra)
    assert invented > 0
    w = p.data.weather.iloc[len(july.weather):]
    inside = w[(w["kind"] == "forecast") & (w["issued_at"] <= AS_OF)]
    assert not inside.empty  # issued before the scan, effectively known after it
    assert (inside["issued_at"] + pd.Timedelta(hours=cfg.weather_publish_lag_hours) > AS_OF).all()
    assert p.poisoned_rows == invented + sum(
        int((known_time(n, getattr(july, n), cfg) > AS_OF).sum()) for n in ("actual_load", "load_forecast", "wind", "solar", "weather")
    )


def test_b_poison_after_does_not_modify_its_input(july, cfg):
    before = {f.name: None if getattr(july, f.name) is None else getattr(july, f.name).copy() for f in fields(july)}
    poison_after(july, AS_OF, cfg)
    for name, df in before.items():
        if df is not None:
            pd.testing.assert_frame_equal(getattr(july, name), df)


# ---------------------------------------------------------------- (c), (d), (i), (l) the check itself


@pytest.fixture(scope="module")
def july_report(july, tmp_path_factory):
    cfg = SenseConfig(data_dir=tmp_path_factory.mktemp("d"), forecast_error_sd_mw=1_500.0)
    days = [date(2025, 7, d) for d in (1, 9, 10, 15)]
    return honesty_check(july, _fourcp(), days, cfg)


def test_c_rows_are_unchanged_under_poison_on_the_legacy_cfg_path(july_report):
    assert july_report.status.startswith("pass")
    assert july_report.days["row_unchanged"].all() and july_report.days["snapshot_unchanged"].all()
    assert (july_report.days["poisoned_rows"] > 0).all()


def test_c_rows_are_unchanged_under_poison_on_the_mapping_path(tmp_path):
    data = _concat(_bumped(date(2023, 7, 1), 12, 137, 900), _bumped(date(2024, 7, 1), 12, 251, 700))
    cals = leave_one_summer_out_calibrations(data, SenseConfig())  # built once, from clean data
    cfg = SenseConfig(data_dir=tmp_path / "d")
    days = [date(y, 7, d) for y in (2023, 2024) for d in (4, 5, 6)]
    report = honesty_check(data, _fourcp_2023_2024(), days, cfg, test_days=[date(2023, 7, 6), date(2024, 7, 6)], calibrations=cals)
    assert report.status.startswith("pass"), report.summary
    assert report.days["row_unchanged"].all()


def test_d_each_constructible_leak_changes_the_snapshot(july_report):
    cov = july_report.coverage.set_index("dataset")
    assert cov.loc["actual_load", "status"] == "proven"
    assert "month_to_date_peak_mw" in cov.loc["actual_load", "row_level_reach"]
    assert cov.loc["load_forecast", "status"] == "proven"
    assert "forecast_peak_mw" in cov.loc["load_forecast", "row_level_reach"]
    for ds in ("wind", "solar", "weather_forecast", "weather_observed"):
        assert cov.loc[ds, "snapshot_changed"], ds
        assert cov.loc[ds, "status"] == "proven at snapshot level only", ds


def test_i_an_absent_dataset_is_unproven_and_coverage_is_incomplete_not_a_failure(july_report):
    cov = july_report.coverage.set_index("dataset")
    assert cov.loc["load_15min", "status"] == "unproven: dataset not in the data (live mode only)"
    assert not july_report.coverage_complete
    assert july_report.status == "pass: coverage incomplete (unproven: load_15min)"
    assert july_report.summary.startswith("row unchanged on 4 of 4 days")
    assert "6 of 7 datasets proven; unproven: load_15min" in july_report.summary


def test_l_first_day_peak_day_and_unscored_day_rows_are_unchanged(july, cfg):
    gap = _without_forecast(july, date(2025, 7, 12))
    days = [date(2025, 7, 1), date(2025, 7, 12), date(2025, 7, 15)]
    clean = run_backtest(gap, _fourcp(), days, cfg)
    assert clean.iloc[0]["peak_probability"] == 1.0 and not clean.iloc[1]["scored"] and clean.iloc[2]["label"] in ("hit", "miss")
    report = honesty_check(gap, _fourcp(), days, cfg)
    assert report.status.startswith("pass") and report.days["row_unchanged"].all()
    first = report.days.iloc[0]
    assert "actual_load" not in first["row_leak_changed"]  # no completed hour on the 1st at 07:00


# ---------------------------------------------------------------- (e) broken scans


@pytest.mark.parametrize(
    "dataset, target, kind",
    [
        ("actual_load", "month_to_date_peak_mw", "row"),
        ("load_forecast", "forecast_peak_mw", "row"),
        ("wind", "forecast_today", "snapshot"),
        ("solar", "forecast_today", "snapshot"),
        ("weather_forecast", "forecast_today", "snapshot"),
        ("weather_observed", "intervals", "snapshot"),
    ],
)
def test_e_a_broken_scan_is_caught(july, cfg, monkeypatch, dataset, target, kind):
    day = date(2025, 7, 10)
    as_of = decision_time(day, cfg)
    poisoned = poison_after(july, as_of, cfg).data
    frame = "weather" if dataset.startswith("weather") else dataset
    # Precondition 1: the poisoned data differ from clean in rows the broken scan reads.
    assert not getattr(poisoned, frame).equals(getattr(july, frame))
    correct = honesty_check(july, _fourcp(), [day], cfg)
    assert correct.status.startswith("pass")
    clean_row = run_backtest(july, _fourcp(), [day], cfg)
    clean_snap = build_snapshot(as_of, july, cfg)
    monkeypatch.setattr(sense.snapshot, "known_at", _broken(dataset))
    # Precondition 2: the named output differs between the clean run and the broken scan on poison.
    broken_row = run_backtest(poisoned, _fourcp(), [day], cfg)
    broken_snap = build_snapshot(as_of, poisoned, cfg)
    if kind == "row":
        assert target in differing_cells(clean_row, broken_row).get(day, [])
    else:
        assert target in snapshot_diff(clean_snap, broken_snap)
        assert differing_cells(clean_row, broken_row) == {}  # no output column reaches it
    report = honesty_check(july, _fourcp(), [day], cfg)
    assert report.status == "fail"
    if kind == "row":
        assert target in report.days.iloc[0]["differing_columns"][day.isoformat()]
    else:
        assert target in report.days.iloc[0]["snapshot_differing_fields"]
        assert report.days.iloc[0]["row_unchanged"]


def test_e_a_scan_that_ignores_the_weather_allowance_is_caught(july, cfg, monkeypatch):
    day = date(2025, 7, 10)
    as_of = decision_time(day, cfg)
    poisoned = poison_after(july, as_of, cfg).data
    clean_snap = build_snapshot(as_of, july, cfg)
    assert build_snapshot(as_of, poisoned, cfg) == clean_snap  # the correct scan ignores the poison
    correct = honesty_check(july, _fourcp(), [day], cfg)
    assert correct.status.startswith("pass")
    monkeypatch.setattr(sense.snapshot, "known_at", _no_allowance())
    # Precondition: a named snapshot field changes between the clean snapshot and the
    # broken scan on poisoned data (forecasts issued inside the allowance window).
    assert "forecast_today" in snapshot_diff(clean_snap, build_snapshot(as_of, poisoned, cfg))
    report = honesty_check(july, _fourcp(), [day], cfg)
    assert report.status == "fail"
    assert "forecast_today" in report.days.iloc[0]["snapshot_differing_fields"]


# ---------------------------------------------------------------- (f), (g), (h), (j), (k)


def test_f_the_comparison_covers_every_column(july, cfg):
    clean = run_backtest(july, _fourcp(), [date(2025, 7, 10), date(2025, 7, 11)], cfg)
    for col in BACKTEST_COLUMNS:
        other = clean.copy()
        other[col] = other[col].astype(object)
        other.at[1, col] = "CHANGED"
        assert differing_cells(clean, other) == {date(2025, 7, 11): [col]}, col


def test_g_same_day_actuals_published_at_0550_next_morning_are_invisible(july, cfg):
    al = july.actual_load
    late = replace(july, actual_load=al.assign(
        published_at=[next_day_start(t.date()) + pd.Timedelta(hours=5, minutes=50) for t in al["interval_start"]]))
    as_of = pd.Timestamp("2025-07-10 07:00", tz=CT)
    p = poison_after(late, as_of, cfg).data.actual_load.iloc[: len(al)]
    day9 = (al["interval_start"].dt.date == date(2025, 7, 9)).to_numpy()  # published 10 July 05:50: known
    day10 = (al["interval_start"].dt.date == date(2025, 7, 10)).to_numpy()  # published 11 July 05:50: after
    assert (p.loc[day9, "actual_load_mw"].to_numpy() == al.loc[day9, "actual_load_mw"].to_numpy()).all()
    assert (p.loc[day10, "actual_load_mw"].to_numpy() == al.loc[day10, "actual_load_mw"].to_numpy() + 50_000).all()
    report = honesty_check(late, _fourcp(), [date(2025, 7, 9), date(2025, 7, 10)], cfg)
    assert report.status.startswith("pass") and report.days["row_unchanged"].all()


@pytest.mark.parametrize(
    "dataset, change, match",
    [
        ("actual_load", lambda r: r.assign(published_at=r["interval_end"] - pd.Timedelta(minutes=1)), "before its interval ends"),
        ("load_forecast", lambda r: r.assign(published_at=r["interval_start"] + pd.Timedelta(minutes=1)), "began before it was published"),
        ("weather_forecast", lambda r: r.assign(issued_at=r["valid_time"]), "at or after the hour it forecasts"),
    ],
)
def test_h_an_invalid_leak_is_refused(july, cfg, dataset, change, match):
    leak = leak_dataset(july, AS_OF, dataset, cfg)
    frame = "weather" if dataset.startswith("weather") else dataset
    rows = getattr(leak.data, frame).iloc[len(getattr(july, frame)):]
    check_records(dataset, rows)  # the real leak is valid
    with pytest.raises(ValueError, match=match):
        check_records(dataset, change(rows))


def test_j_an_ineffective_control_is_a_coverage_gap_not_a_failure(july, cfg, monkeypatch):
    real = learn.honesty.leak_dataset

    def no_effect(data, as_of, dataset, cfg_):
        return Leak(dataset, data, None) if dataset == "solar" else real(data, as_of, dataset, cfg_)

    monkeypatch.setattr(learn.honesty, "leak_dataset", no_effect)
    report = honesty_check(july, _fourcp(), [date(2025, 7, 10)], cfg)
    cov = report.coverage.set_index("dataset")
    assert cov.loc["solar", "status"].startswith("unproven: control ineffective")
    assert report.status == "pass: coverage incomplete (unproven: solar, load_15min)"


def test_k_nothing_recalibrates_during_the_check(tmp_path, monkeypatch):
    data = _concat(_bumped(date(2023, 7, 1), 12, 137, 900), _bumped(date(2024, 7, 1), 12, 251, 700))
    cals = leave_one_summer_out_calibrations(data, SenseConfig())

    def refuse(*args, **kwargs):
        raise AssertionError("nothing may recalibrate during the honesty check")

    monkeypatch.setattr(learn.calibration, "calibrate_forecast_error", refuse)
    monkeypatch.setattr(sense.risk, "calibrate_forecast_error", refuse)
    report = honesty_check(data, _fourcp_2023_2024(), [date(2024, 7, 5), date(2024, 7, 6)], SenseConfig(data_dir=tmp_path / "d"), calibrations=cals)
    assert report.status.startswith("pass")


# ---------------------------------------------------------------- (m), (n) cap context


def test_m_a_binding_cap_has_the_same_history_clean_and_poisoned(july, cfg):
    days = [date(2025, 7, d) for d in range(2, 8)]
    report = honesty_check(july, _fourcp(), days, cfg, test_days=[date(2025, 7, 7)], policy=_force(*CURTAIL))
    clean = run_backtest(july, _fourcp(), days, cfg, policy=_force(*CURTAIL))
    assert clean["cap_applied"].sum() == 3  # the cap binds on 5, 6 and 7 July
    assert report.status.startswith("pass") and report.days.iloc[0]["row_unchanged"]


def test_m_a_poison_that_changes_an_earlier_day_is_detected(july, cfg, monkeypatch):
    days = [date(2025, 7, d) for d in range(3, 8)]
    monkeypatch.setattr(sense.snapshot, "known_at", _broken("actual_load"))
    report = honesty_check(july, _fourcp(), days, cfg, test_days=[date(2025, 7, 7)])
    row = report.days.iloc[0]
    assert report.status == "fail" and not row["earlier_rows_unchanged"]
    assert any(d != "2025-07-07" for d in row["differing_columns"])


def test_n_a_single_day_against_a_multi_day_run_shows_false_cap_differences(july, cfg):
    """Why the prefix design: alone, 6 July has no cap history, so it differs from
    its row in a multi-day run even though nothing leaked."""
    multi = run_backtest(july, _fourcp(), [date(2025, 7, d) for d in range(2, 7)], cfg, policy=_force(*CURTAIL))
    alone = run_backtest(july, _fourcp(), [date(2025, 7, 6)], cfg, policy=_force(*CURTAIL))
    cols = differing_cells(multi.iloc[[-1]].reset_index(drop=True), alone)[date(2025, 7, 6)]
    assert {"events_used_before", "decision", "cap_applied"} <= set(cols)


# ---------------------------------------------------------------- (o) official 4CP labels


def test_o_the_column_groups_partition_the_backtest_output():
    label, decision = set(LABEL_DERIVED_COLUMNS), set(DECISION_PATH_COLUMNS)
    assert not label & decision
    assert label | decision == set(BACKTEST_COLUMNS)  # a new column fails here until it is classified
    assert all(LABEL_DERIVED_COLUMNS.values()) and all(DECISION_PATH_COLUMNS.values())


def test_o_a_legitimate_scoring_change_moves_only_label_derived_columns(july, cfg):
    """A 16-17 curtail on a 17:00 peak is a hit under the end reading and a miss under
    the start reading, so the peak day is convention-sensitive. Scrambling moves July's
    peak from 15 July to 3 July: 15 July goes hit -> false_alarm, 3 July false_alarm -> hit."""
    days = [date(2025, 7, d) for d in (3, 10, 15, 18)]
    policy = _force("curtail", (16, 17))
    real = run_backtest(july, _fourcp(), days, cfg, policy=policy).set_index("day")
    scrambled = run_backtest(july, scramble_fourcp(_fourcp(), days), days, cfg, policy=policy).set_index("day")
    cells = differing_cells(real.reset_index(), scrambled.reset_index())
    assert cells and all(set(cols) <= set(LABEL_DERIVED_COLUMNS) for cols in cells.values())
    peak, moved = date(2025, 7, 15), date(2025, 7, 3)
    assert (real.loc[peak, "label"], scrambled.loc[peak, "label"]) == ("hit", "false_alarm")
    assert (real.loc[moved, "label"], scrambled.loc[moved, "label"]) == ("false_alarm", "hit")
    assert real.loc[peak, "convention_sensitive"] and not scrambled.loc[peak, "convention_sensitive"]
    result = label_independence_check(july, _fourcp(), days, cfg, policy=policy)
    assert result.status == "pass", result.detail


def test_o_the_decision_does_not_depend_on_the_official_peak_table(july, cfg):
    days = [date(2025, 7, d) for d in (3, 10, 15, 18)]
    scrambled = scramble_fourcp(_fourcp(), days)
    assert list(scrambled.columns) == list(_fourcp().columns) and len(scrambled) == len(_fourcp())
    result = label_independence_check(july, _fourcp(), days, cfg)
    assert result.status == "pass", result.detail
    assert date(2025, 7, 15) in result.label_changed_days


def test_o_a_decision_that_reads_the_official_peak_is_a_failure(july, cfg, monkeypatch):
    seen = {}
    real = learn.backtest._peaks_by_month

    def recording(fourcp):
        seen.clear()
        seen.update(real(fourcp))
        return dict(seen)

    monkeypatch.setattr(learn.backtest, "_peaks_by_month", recording)

    def peak_reader(result, unscored_reason, events_used):
        if result is None:
            return learn.backtest.baseline_policy(None, unscored_reason, events_used)
        day = result.record.timestamp.date()
        peak = seen[(day.year, day.month)].astimezone(CT).date()
        if day == peak:
            return DayCall(scored=True, decision="curtail", window=TimeWindow(start_hour=16, end_hour=18))
        return DayCall(scored=True, decision="no_action")

    days = [date(2025, 7, d) for d in (3, 10, 15, 18)]
    result = label_independence_check(july, _fourcp(), days, cfg, policy=peak_reader)
    assert result.status == "fail"
    assert "decision" in result.decision_columns_changed[date(2025, 7, 15)]


def test_o_a_scramble_that_changes_no_label_is_ineffective(july, tmp_path):
    uncalibrated = SenseConfig(data_dir=tmp_path / "d", forecast_error_sd_mw=None)
    result = label_independence_check(july, _fourcp(), [date(2025, 7, 10), date(2025, 7, 12)], uncalibrated)
    assert result.status == "ineffective"


def test_the_honesty_limitation_is_stated():
    assert HONESTY_NOTE in LIMITATIONS
    for phrase in ("proven", "official 4CP peak table", "policy code, cfg and its thresholds", "load_15min"):
        assert phrase in HONESTY_NOTE


def test_both_notes_are_limitations_and_the_honesty_note_names_the_mapping():
    from learn.backtest import CALIBRATION_NOTE

    assert CALIBRATION_NOTE in LIMITATIONS and HONESTY_NOTE in LIMITATIONS
    assert "does not prove the calibration mapping" in HONESTY_NOTE
    assert "holds it fixed" in HONESTY_NOTE and "see CALIBRATION_NOTE" in HONESTY_NOTE


# ---------------------------------------------------------------- real data


@pytest.mark.skipif(os.environ.get("RUN_SLOW_TESTS") != "1", reason="real-data honesty check; set RUN_SLOW_TESTS=1")
def test_real_data_honesty_and_label_independence():
    """data/backtest, 8 days across both summers (first-of-month and official 4CP
    days included). Deliberately uses the legacy cfg path with FIXED numbers
    (sd 1,638 MW, bias -1,123 MW) to isolate the scan from calibration."""
    from sense.fourcp import load_4cp
    from sense.store import SenseData

    data = SenseData.load(REPO_ROOT / "data" / "backtest")
    cfg = SenseConfig(forecast_error_sd_mw=1_638.0, forecast_error_bias_mw=-1_123.0)
    days = [date(2023, 6, 26), date(2023, 6, 27), date(2023, 7, 1), date(2023, 7, 10),
            date(2024, 6, 30), date(2024, 8, 1), date(2024, 8, 20), date(2024, 8, 21)]
    report = honesty_check(data, load_4cp(), days, cfg)
    print(report.summary)
    print(report.coverage.to_string(index=False))
    assert report.status.startswith("pass"), report.summary
    cov = report.coverage.set_index("dataset")
    assert cov.loc["actual_load", "status"] == "proven" and cov.loc["load_forecast", "status"] == "proven"
    assert label_independence_check(data, load_4cp(), days, cfg).status == "pass"
