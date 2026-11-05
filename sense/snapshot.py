"""build_snapshot(as_of): what the system knew at ``as_of``, and nothing after it.

Point-in-time rule: every row carries the time it was published (ERCOT) or issued
(weather). ``known_at`` drops everything published after ``as_of`` in one place;
all later steps see only its output, so nothing downstream can leak the future.

Gaps are flagged, never filled: if an hour lacks a value the hand-off schema
requires, that hour has no IntervalRow and a DataFlag says why.
"""

from __future__ import annotations

from dataclasses import replace

import pandas as pd

from schemas import IntervalRow
from sense.config import SenseConfig
from sense.models import DataFlag, ForecastRow, Load15Row, Snapshot
from sense.store import SenseData
from sense.timeutil import as_ct, day_start, in_window, window_intervals

_ERCOT_SETS = ("actual_load", "load_forecast", "wind", "solar", "load_15min")


# ---------------------------------------------------------------- the cut


def known_at(data: SenseData, as_of: pd.Timestamp, cfg: SenseConfig) -> SenseData:
    """Keep only rows that were public at ``as_of``. The single point-in-time cut."""
    as_of = as_ct(as_of)
    cut = {}
    for name in _ERCOT_SETS:
        df = getattr(data, name)
        cut[name] = None if df is None else df[df["published_at"] <= as_of].copy()
    w = data.weather
    lag = pd.Timedelta(hours=cfg.weather_publish_lag_hours)
    usable = ((w["kind"] == "forecast") & (w["issued_at"] + lag <= as_of)) | (
        (w["kind"] == "observed") & (w["issued_at"] <= as_of) & (w["valid_time"] <= as_of)
    )
    cut["weather"] = w[usable].copy()
    return replace(data, **cut)


# ---------------------------------------------------------------- helpers


def latest_version(df: pd.DataFrame | None, value: str | None = None, keys=("interval_start",)) -> pd.DataFrame:
    """Newest published version of each interval (rows with a null ``value`` skipped)."""
    if df is None:
        return pd.DataFrame(columns=list(keys) + ["published_at"] + ([value] if value else []))
    if value is not None:
        df = df[df[value].notna()]
    if df.empty:
        return df
    return df.sort_values("published_at", kind="stable").drop_duplicates(list(keys), keep="last")


def _by_hour(df: pd.DataFrame) -> dict[int, tuple]:
    return {ts.value: row for ts, row in zip(df["interval_start"], df.itertuples(index=False))}


def _flag(flags, kind, dataset, detail, ts=None):
    flags.append(DataFlag(kind=kind, dataset=dataset, interval_start=ts, detail=detail))


def _expected_hours(start_day, as_of, cfg, overdue: pd.Timedelta) -> list[pd.Timestamp]:
    """In-window hours from start_day through as_of whose data should be out by now."""
    hours = []
    for day in pd.date_range(start_day, as_of.date(), freq="D"):
        for ts in window_intervals(day.date(), cfg, 60):
            if ts + pd.Timedelta(hours=1) + overdue <= as_of:
                hours.append(ts)
    return hours


def _duplicate_flags(known: SenseData, flags) -> None:
    for name, value in (
        ("actual_load", "actual_load_mw"),
        ("load_forecast", "forecast_load_mw"),
        ("wind", "forecast_mw"),
        ("solar", "forecast_mw"),
    ):
        df = getattr(known, name)
        if df is None or df.empty:
            continue
        dup = df[df.duplicated(["interval_start", "published_at"], keep=False)]
        clash = dup.groupby(["interval_start", "published_at"])[value].nunique(dropna=False)
        for (ts, _), n in clash[clash > 1].items():
            _flag(flags, "duplicate", name, "same hour and publish time with different values", ts)


# ---------------------------------------------------------------- build


def build_snapshot(
    as_of,
    data: SenseData | None = None,
    cfg: SenseConfig | None = None,
) -> Snapshot:
    """Everything Sense knew at ``as_of`` for the current month, as hand-off rows.

    ``data`` defaults to the processed files under data/processed/.
    """
    cfg = cfg or SenseConfig.from_env()
    as_of = as_ct(as_of)
    data = data if data is not None else SenseData.load(cfg.processed_dir)
    known = known_at(data, as_of, cfg)  # nothing below this line sees later data
    flags: list[DataFlag] = []
    _duplicate_flags(known, flags)

    month_start = day_start(as_of.date().replace(day=1))

    # ---- actual load: completed in-window hours this month, newest version of each
    actual = latest_version(known.actual_load, "actual_load_mw")
    actual = actual[
        (actual["interval_start"] >= month_start)
        & (actual["interval_end"] <= as_of)
        & in_window(actual["interval_start"], cfg)
    ].sort_values("interval_start")

    expected = _expected_hours(
        month_start.date(), as_of, cfg, pd.Timedelta(hours=cfg.actual_load_overdue_hours)
    )
    have = {ts.value for ts in actual["interval_start"]}
    missing = [ts for ts in expected if ts.value not in have]
    for ts in missing:
        _flag(
            flags,
            "missing",
            "actual_load",
            f"not published by as_of (expected within {cfg.actual_load_overdue_hours:g} h)",
            ts,
        )

    actual = actual.assign(mtd_peak=actual["actual_load_mw"].cummax())
    mtd_peak = mtd_peak_at = None
    if actual.empty:
        _flag(flags, "no_month_peak", "actual_load", "no actual load published yet this month")
    else:
        top = actual.loc[actual["actual_load_mw"].idxmax()]
        mtd_peak, mtd_peak_at = float(top["actual_load_mw"]), top["interval_start"]
        if missing:
            _flag(
                flags,
                "missing",
                "actual_load",
                f"month-to-date peak may be understated: {len(missing)} in-window hour(s) missing",
            )

    # ---- inputs for each completed hour
    # The forecast for an hour is the last one published before that hour began.
    lf = known.load_forecast
    lf_before = _by_hour(latest_version(lf[lf["published_at"] <= lf["interval_start"]], "forecast_load_mw"))
    wind_act = _by_hour(latest_version(known.wind, "actual_mw"))
    solar_act = _by_hour(latest_version(known.solar, "actual_mw"))
    temp_obs, temp_obs_n = _city_mean(known.weather, "observed")
    n_cities = len(cfg.load_centers)

    intervals: list[IntervalRow] = []
    for row in actual.itertuples(index=False):
        key, ts = row.interval_start.value, row.interval_start
        parts = {
            "load_forecast": lf_before.get(key),
            "wind": wind_act.get(key),
            "solar": solar_act.get(key),
        }
        gaps = [name for name, part in parts.items() if part is None]
        if key not in temp_obs:
            gaps.append("weather")
        for name in gaps:
            _flag(flags, "missing", name, "no value for this completed hour; IntervalRow skipped", ts)
        if gaps:
            continue
        if temp_obs_n[key] < n_cities:
            _flag(
                flags,
                "partial_weather",
                "weather",
                f"temp_f averages {temp_obs_n[key]} of {n_cities} load centers",
                ts,
            )
        wind, solar = parts["wind"].actual_mw, parts["solar"].actual_mw
        if wind < 0 or solar < 0:
            _flag(flags, "invalid", "wind" if wind < 0 else "solar",
                  "negative telemetry fails the IntervalRow schema; row skipped", ts)
            continue
        intervals.append(
            IntervalRow(
                timestamp=ts,
                actual_load_mw=row.actual_load_mw,
                forecast_load_mw=parts["load_forecast"].forecast_load_mw,
                forecast_issued_at=parts["load_forecast"].published_at,
                wind_mw=wind,
                solar_mw=solar,
                net_load_mw=row.actual_load_mw - wind - solar,
                temp_f=temp_obs[key],
                month_to_date_peak_mw=row.mtd_peak,
            )
        )

    # ---- forecasts for the in-window hours still ahead today
    lf_now = _by_hour(latest_version(known.load_forecast, "forecast_load_mw"))
    wind_f = _by_hour(latest_version(known.wind, "forecast_mw"))
    solar_f = _by_hour(latest_version(known.solar, "forecast_mw"))
    temp_f_city, temp_f_issued = _city_forecasts(known.weather)

    forecast_today: list[ForecastRow] = []
    for ts in window_intervals(as_of.date(), cfg, 60):
        if ts + pd.Timedelta(hours=1) <= as_of:
            continue
        key = ts.value
        load = lf_now.get(key)
        if load is None:
            _flag(flags, "missing", "load_forecast", "no load forecast for an hour ahead", ts)
            continue
        wind, solar = wind_f.get(key), solar_f.get(key)
        net = None
        if wind is not None and solar is not None:
            net = load.forecast_load_mw - wind.forecast_mw - solar.forecast_mw
        temps = temp_f_city.get(key, {})
        if len(temps) < n_cities:
            _flag(flags, "partial_weather", "weather",
                  f"temperature forecast for {len(temps)} of {n_cities} load centers", ts)
        forecast_today.append(
            ForecastRow(
                timestamp=ts,
                forecast_load_mw=load.forecast_load_mw,
                load_forecast_issued_at=load.published_at,
                wind_forecast_mw=None if wind is None else max(wind.forecast_mw, 0.0),
                wind_forecast_issued_at=None if wind is None else wind.published_at,
                solar_forecast_mw=None if solar is None else max(solar.forecast_mw, 0.0),
                solar_forecast_issued_at=None if solar is None else solar.published_at,
                net_load_forecast_mw=net,
                temp_forecast_f=temps,
                temp_forecast_issued_at=temp_f_issued.get(key),
            )
        )

    # ---- staleness of the newest forecasts known at as_of
    stale_after = pd.Timedelta(hours=cfg.stale_forecast_hours)
    known_through = {}
    for name in ("actual_load", "load_forecast", "wind", "solar", "load_15min"):
        df = getattr(known, name)
        newest = None if df is None or df.empty else df["published_at"].max()
        known_through[name] = newest
        if name in ("load_forecast", "wind", "solar") and (
            newest is None or as_of - newest > stale_after
        ):
            age = "none known" if newest is None else f"newest published {newest:%Y-%m-%d %H:%M %Z}"
            _flag(flags, "stale", name, f"{age}; older than {cfg.stale_forecast_hours:g} h")
    known_through["weather"] = None if known.weather.empty else known.weather["issued_at"].max()

    # ---- 15-minute load (live mode keeps it; history has only hourly)
    load_15 = []
    if known.load_15min is not None and not known.load_15min.empty:
        rows = latest_version(known.load_15min, "actual_load_mw")
        rows = rows[(rows["interval_start"] >= day_start(as_of.date())) & in_window(rows["interval_start"], cfg)]
        load_15 = [
            Load15Row(interval_start=r.interval_start, actual_load_mw=r.actual_load_mw, published_at=r.published_at)
            for r in rows.sort_values("interval_start").itertuples(index=False)
        ]
    elif cfg.resolution_minutes < 60:
        _flag(flags, "hourly_only", "actual_load",
              "15-minute load requested but none available for this time; hourly NP6-345 used")

    return Snapshot(
        as_of=as_of,
        intervals=intervals,
        forecast_today=forecast_today,
        load_15min=load_15,
        month_to_date_peak_mw=mtd_peak,
        month_to_date_peak_at=mtd_peak_at,
        known_through=known_through,
        flags=flags,
    )


# ---------------------------------------------------------------- weather helpers


def _city_mean(weather: pd.DataFrame, kind: str) -> tuple[dict[int, float], dict[int, int]]:
    """Mean temperature across the load centers that have a value, per hour."""
    w = weather[weather["kind"] == kind]
    if w.empty:
        return {}, {}
    w = w.sort_values("issued_at").drop_duplicates(["city", "valid_time"], keep="last")
    grouped = w.groupby("valid_time")["temp_f"]
    means, counts = grouped.mean(), grouped.count()
    return {ts.value: float(v) for ts, v in means.items()}, {ts.value: int(n) for ts, n in counts.items()}


def _city_forecasts(weather: pd.DataFrame) -> tuple[dict[int, dict[str, float]], dict[int, pd.Timestamp]]:
    """Newest usable forecast per load center and hour; plus the newest issue time."""
    w = weather[weather["kind"] == "forecast"]
    if w.empty:
        return {}, {}
    w = w.sort_values("issued_at").drop_duplicates(["city", "valid_time"], keep="last")
    temps: dict[int, dict[str, float]] = {}
    issued: dict[int, pd.Timestamp] = {}
    for r in w.itertuples(index=False):
        key = r.valid_time.value
        temps.setdefault(key, {})[r.city] = round(float(r.temp_f), 1)
        issued[key] = max(issued.get(key, r.issued_at), r.issued_at)
    return {k: dict(sorted(v.items())) for k, v in temps.items()}, issued
