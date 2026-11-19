"""Missing intervals are flagged, never filled; DST days keep every real hour."""

from dataclasses import replace
from datetime import date

import pandas as pd

from sense.config import CT, SenseConfig
from sense.schedule import scan_times
from sense.snapshot import build_snapshot
from sense.tests.synthetic import make_data
from sense.timeutil import day_intervals, window_intervals
from sense.weather import parse_open_meteo


# ---------------------------------------------------------------- missing intervals


def test_missing_actual_hours_are_flagged_not_filled(july, cfg):
    gone = pd.DatetimeIndex([pd.Timestamp(f"2025-07-10 {h}:00", tz=CT) for h in (15, 16, 17)])
    holes = replace(july, actual_load=july.actual_load[~july.actual_load["interval_start"].isin(gone)])
    snap = build_snapshot(pd.Timestamp("2025-07-15 12:00", tz=CT), holes, cfg)

    flagged = sorted(f.interval_start for f in snap.flags if f.kind == "missing" and f.interval_start is not None)
    assert flagged == list(gone)
    assert not {r.timestamp for r in snap.intervals} & set(gone)
    assert any("understated" in f.detail for f in snap.flags)
    assert len(snap.intervals) == 14 * 12 - 3  # every other hour is still there


def test_hours_not_yet_due_are_not_flagged(july, cfg):
    # At 07:00 on the 15th, the 14th's actuals are out; the 15th's are not due yet.
    snap = build_snapshot(pd.Timestamp("2025-07-15 07:00", tz=CT), july, cfg)
    assert not [f for f in snap.flags if f.kind == "missing"]


def test_missing_wind_actual_skips_that_row(july, cfg):
    hour = pd.Timestamp("2025-07-05 16:00", tz=CT)
    wind = july.wind.copy()
    wind.loc[wind["interval_start"] == hour, "actual_mw"] = None
    snap = build_snapshot(pd.Timestamp("2025-07-10 07:00", tz=CT), replace(july, wind=wind), cfg)
    assert hour not in {r.timestamp for r in snap.intervals}
    assert any(f.dataset == "wind" and f.interval_start == hour for f in snap.flags)


def test_one_city_missing_averages_the_rest_and_flags_it(july, cfg):
    hour = pd.Timestamp("2025-07-05 16:00", tz=CT)
    w = july.weather
    drop = (w["city"] == "Houston") & (w["kind"] == "observed") & (w["valid_time"] == hour)
    snap = build_snapshot(pd.Timestamp("2025-07-10 07:00", tz=CT), replace(july, weather=w[~drop]), cfg)
    row = next(r for r in snap.intervals if r.timestamp == hour)
    others = w[(w["kind"] == "observed") & (w["valid_time"] == hour) & (w["city"] != "Houston")]
    assert row.temp_f == others["temp_f"].mean()
    assert any(f.kind == "partial_weather" and f.interval_start == hour for f in snap.flags)


# ---------------------------------------------------------------- DST


def test_dst_days_have_23_and_25_hours():
    assert len(day_intervals(date(2025, 3, 9), 60)) == 23
    assert len(day_intervals(date(2025, 11, 2), 60)) == 25
    assert len(day_intervals(date(2025, 11, 2), 15)) == 100
    assert len(day_intervals(date(2025, 7, 30), 15)) == 96


def test_fall_back_keeps_both_1am_hours():
    cfg = SenseConfig(season_months=(11,), window_start_hour=0, window_end_hour=24)
    hours = window_intervals(date(2025, 11, 2), cfg)
    one_am = [h for h in hours if h.hour == 1]
    assert len(hours) == 25 and len(one_am) == 2
    assert {h.utcoffset() for h in one_am} == {pd.Timedelta(hours=-5), pd.Timedelta(hours=-6)}


def test_snapshot_across_fall_back_has_25_rows_and_no_duplicates(tmp_path):
    cfg = SenseConfig(season_months=(11,), window_start_hour=0, window_end_hour=24, data_dir=tmp_path)
    data = make_data(date(2025, 11, 1), 3)  # SYNTHETIC
    snap = build_snapshot(pd.Timestamp("2025-11-03 12:00", tz=CT), data, cfg)
    nov2 = [r.timestamp for r in snap.intervals if r.timestamp.day == 2]
    assert len(nov2) == 25 and len(set(nov2)) == 25
    assert not [f for f in snap.flags if f.kind in ("duplicate", "missing")]


def test_snapshot_across_spring_forward_has_23_rows_and_no_false_gap(tmp_path):
    cfg = SenseConfig(season_months=(3,), window_start_hour=0, window_end_hour=24, data_dir=tmp_path)
    data = make_data(date(2025, 3, 1), 10)  # SYNTHETIC, from the 1st so no earlier gap
    snap = build_snapshot(pd.Timestamp("2025-03-10 12:00", tz=CT), data, cfg)
    mar9 = [r.timestamp for r in snap.intervals if r.timestamp.day == 9]
    assert len(mar9) == 23 and 2 not in {t.hour for t in mar9}
    assert not [f for f in snap.flags if f.kind == "missing"]


def test_open_meteo_utc_times_land_on_the_right_local_hour_across_fall_back():
    payload = {  # SYNTHETIC payload in Open-Meteo's UTC shape
        "utc_offset_seconds": 0,
        "hourly": {"time": ["2025-11-02T06:00", "2025-11-02T07:00", "2025-11-02T08:00"], "t": [60.0, 59.0, 58.0]},
    }
    df = parse_open_meteo(payload, "Dallas", "observed", "t")
    assert [t.isoformat() for t in df["valid_time"]] == [
        "2025-11-02T01:00:00-05:00",
        "2025-11-02T01:00:00-06:00",
        "2025-11-02T02:00:00-06:00",
    ]


def test_scan_times_follow_the_wall_clock_on_dst_days():
    cfg = SenseConfig(season_months=(11,), window_start_hour=7, window_end_hour=19)
    scans = scan_times(date(2025, 11, 2), cfg)
    assert [s.hour for s in scans] == list(range(7, 19))


def test_timestamps_with_and_without_fractional_seconds_both_parse():
    """INC-011: ERCOT publish times mix whole and fractional seconds in one file."""
    from sense.timeutil import series_to_ct

    out = series_to_ct(pd.Series(["2023-06-16T05:50:00.724000-05:00", "2023-07-07T07:30:01-05:00", None]))
    assert out.iloc[0] == pd.Timestamp("2023-06-16 05:50:00.724", tz=CT)
    assert out.iloc[1] == pd.Timestamp("2023-07-07 07:30:01", tz=CT)
    assert pd.isna(out.iloc[2])
