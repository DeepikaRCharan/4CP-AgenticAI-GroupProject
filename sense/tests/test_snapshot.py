"""build_snapshot must never use data published after as_of."""

from dataclasses import replace

import pandas as pd
import pytest

from sense.config import CT
from sense.snapshot import build_snapshot, known_at

AS_OF = [
    pd.Timestamp("2025-07-01 07:00", tz=CT),  # nothing published for July yet
    pd.Timestamp("2025-07-08 07:00", tz=CT),
    pd.Timestamp("2025-07-15 14:20", tz=CT),  # mid-afternoon, between postings
    pd.Timestamp("2025-07-19 18:59", tz=CT),
]


def _times(snap):
    for row in snap.intervals:
        yield "interval end", row.timestamp + pd.Timedelta(hours=1)
        yield "forecast_issued_at", row.forecast_issued_at
    for row in snap.forecast_today:
        for name in ("load_forecast_issued_at", "wind_forecast_issued_at", "solar_forecast_issued_at"):
            if getattr(row, name) is not None:
                yield name, getattr(row, name)
    for name, ts in snap.known_through.items():
        if ts is not None:
            yield f"known_through[{name}]", ts


@pytest.mark.parametrize("as_of", AS_OF)
def test_every_timestamp_used_is_at_or_before_as_of(july, cfg, as_of):
    snap = build_snapshot(as_of, july, cfg)
    for name, ts in _times(snap):
        assert ts <= as_of, f"{name} {ts} is after as_of {as_of}"


@pytest.mark.parametrize("as_of", AS_OF)
def test_weather_forecast_needs_issue_time_plus_lag(july, cfg, as_of):
    snap = build_snapshot(as_of, july, cfg)
    lag = pd.Timedelta(hours=cfg.weather_publish_lag_hours)
    for row in snap.forecast_today:
        if row.temp_forecast_issued_at is not None:
            assert row.temp_forecast_issued_at + lag <= as_of


def _poison_future(data, as_of):
    """Change every value published after as_of and add absurd rows from the future."""

    def bump(df, col, key="published_at"):
        df = df.copy()
        later = df[key] > as_of
        df.loc[later, col] = df.loc[later, col] * 10
        return df

    future_rows = data.load_forecast[data.load_forecast["published_at"] > as_of].head(50).copy()
    future_rows["published_at"] = as_of + pd.Timedelta(minutes=1)
    future_rows["forecast_load_mw"] = 999_999.0
    weather = data.weather.copy()
    weather.loc[weather["issued_at"] > as_of, "temp_f"] = 150.0
    return replace(
        data,
        actual_load=bump(data.actual_load, "actual_load_mw"),
        load_forecast=pd.concat([bump(data.load_forecast, "forecast_load_mw"), future_rows]),
        wind=bump(bump(data.wind, "actual_mw"), "forecast_mw"),
        solar=bump(bump(data.solar, "actual_mw"), "forecast_mw"),
        weather=weather,
    )


@pytest.mark.parametrize("as_of", AS_OF)
def test_changing_future_data_does_not_change_the_snapshot(july, cfg, as_of):
    clean = build_snapshot(as_of, july, cfg)
    poisoned = build_snapshot(as_of, _poison_future(july, as_of), cfg)
    assert poisoned.model_dump() == clean.model_dump()


def test_publish_time_boundary(july, cfg):
    first = july.load_forecast["published_at"].min()
    assert len(known_at(july, first, cfg).load_forecast) > 0
    assert len(known_at(july, first - pd.Timedelta(seconds=1), cfg).load_forecast) == 0


def test_actuals_appear_only_after_ercot_posts_them(july, cfg):
    # Synthetic NP6-345 posts a day's actuals at 01:00 the next day.
    before = build_snapshot(pd.Timestamp("2025-07-10 00:59", tz=CT), july, cfg)
    after = build_snapshot(pd.Timestamp("2025-07-10 01:00", tz=CT), july, cfg)
    assert max(r.timestamp for r in before.intervals).day == 8
    assert max(r.timestamp for r in after.intervals).day == 9


def test_interval_forecast_is_the_last_one_before_the_hour(july, cfg):
    snap = build_snapshot(pd.Timestamp("2025-07-12 07:00", tz=CT), july, cfg)
    for row in snap.intervals:
        assert row.forecast_issued_at <= row.timestamp
        assert row.timestamp - row.forecast_issued_at < pd.Timedelta(hours=1)


def test_interval_rows_follow_the_schema(july, cfg):
    snap = build_snapshot(pd.Timestamp("2025-07-12 07:00", tz=CT), july, cfg)
    assert len(snap.intervals) == 11 * 12  # 1-11 July, 07:00-18:00
    running = 0.0
    for row in snap.intervals:
        assert 7 <= row.timestamp.hour < 19
        assert row.net_load_mw == pytest.approx(row.actual_load_mw - row.wind_mw - row.solar_mw)
        running = max(running, row.actual_load_mw)
        assert row.month_to_date_peak_mw == running
    assert snap.month_to_date_peak_mw == running


def test_first_morning_of_month_has_no_peak_yet(july, cfg):
    snap = build_snapshot(pd.Timestamp("2025-07-01 07:00", tz=CT), july, cfg)
    assert snap.intervals == [] and snap.month_to_date_peak_mw is None
    assert any(f.kind == "no_month_peak" for f in snap.flags)
    assert len(snap.forecast_today) == 12


def test_forecast_today_covers_only_hours_still_ahead(july, cfg):
    snap = build_snapshot(pd.Timestamp("2025-07-15 14:20", tz=CT), july, cfg)
    assert [r.timestamp.hour for r in snap.forecast_today] == [14, 15, 16, 17, 18]


def test_stale_forecast_is_flagged(july, cfg):
    as_of = pd.Timestamp("2025-07-15 12:00", tz=CT)
    cutoff = as_of - pd.Timedelta(hours=5)  # ERCOT stops posting 5 hours earlier
    stalled = replace(july, load_forecast=july.load_forecast[july.load_forecast["published_at"] <= cutoff])
    flags = [f for f in build_snapshot(as_of, stalled, cfg).flags if f.kind == "stale"]
    assert [f.dataset for f in flags] == ["load_forecast"]
    assert all(f.kind != "stale" for f in build_snapshot(as_of, july, cfg).flags)
