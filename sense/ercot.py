"""Pull ERCOT load, load forecast, wind and solar, keeping every publish time.

Sources (all through gridstatus):
- Actual system load, hourly: NP6-345-CD, published once a day for the day before.
  The archive gives each file's post time, which becomes ``published_at``.
- Load forecast, hourly: NP3-565-CD, a new 7-day forecast every hour. Only the
  model ERCOT flags as "in use" is kept.
- Wind and solar, hourly: NP4-732-CD / NP4-737-CD. Each hourly posting carries
  actuals for past hours and forecasts (STWPF / STPPF) for the hours ahead.
- 15-minute system load: ERCOT MIS report 12340. Live only: ERCOT keeps these files
  for only a few days, and the API archive does not have them.

Normalized frames are what ``build_snapshot`` reads; raw gridstatus output is saved
alongside for auditing.
"""

from __future__ import annotations

import logging
from datetime import date

import pandas as pd

from sense.config import CT, SenseConfig
from sense.credentials import check_ercot_credentials, load_env_file
from sense.store import dataset_path, load_frame, save_frame
from sense.timeutil import day_start, series_to_ct

log = logging.getLogger(__name__)

WIND_FORECAST_COLUMN = "STWPF SYSTEM WIDE"  # short-term wind power forecast
SOLAR_FORECAST_COLUMN = "STPPF SYSTEM WIDE"  # short-term PV power forecast
ACTUAL_COLUMN = "GEN SYSTEM WIDE"


# ---------------------------------------------------------------- client


def make_client(batch_size: int = 48, sleep_seconds: float = 2.0, max_retries: int = 6):
    """An authenticated gridstatus ErcotAPI. Credentials come only from the environment.

    ``batch_size`` is how many archive files go in one download request. The
    gridstatus default (1,000) asks for a whole month of hourly forecasts in one
    zip, which ERCOT times out on (INC-007); 48 is two days of hourly postings.

    ``sleep_seconds`` is the pause between downloads and the first retry wait,
    doubling each retry. gridstatus's 0.2 s gave up on ERCOT's rate limit (HTTP 429)
    within 1.5 s (INC-008); 2 s with 6 retries waits up to about 2 minutes.
    """
    load_env_file()
    check_ercot_credentials()
    # Not exported from the gridstatus package root (see INC-006).
    from gridstatus.ercot_api.ercot_api import ErcotAPI

    return ErcotAPI(batch_size=batch_size, sleep_seconds=sleep_seconds, max_retries=max_retries)


# ---------------------------------------------------------------- normalize (pure)


def normalize_load_forecast(raw: pd.DataFrame) -> pd.DataFrame:
    """gridstatus get_load_forecast_by_model output -> one in-use forecast per posting."""
    df = raw[raw["In Use Flag"].astype(bool)] if "In Use Flag" in raw else raw
    out = pd.DataFrame(
        {
            "interval_start": series_to_ct(df["Interval Start"]),
            "interval_end": series_to_ct(df["Interval End"]),
            "published_at": series_to_ct(df["Publish Time"]),
            "model": df["Model"].astype(str),
            "forecast_load_mw": pd.to_numeric(df["System Total"], errors="coerce"),
        }
    )
    return _tidy(out)


def normalize_renewables(raw: pd.DataFrame, forecast_column: str) -> pd.DataFrame:
    """gridstatus wind/solar hourly output -> actual_mw (past hours), forecast_mw."""
    out = pd.DataFrame(
        {
            "interval_start": series_to_ct(raw["Interval Start"]),
            "interval_end": series_to_ct(raw["Interval End"]),
            "published_at": series_to_ct(raw["Publish Time"]),
            "actual_mw": _one_column(raw, ACTUAL_COLUMN),
            "forecast_mw": _one_column(raw, forecast_column),
        }
    )
    return _tidy(out)


def normalize_actual_load(raw: pd.DataFrame) -> pd.DataFrame:
    """Parsed NP6-345 rows -> hourly ERCOT system load with its publish time."""
    total = next(c for c in ("System Total", "TOTAL", "Total") if c in raw.columns)
    out = pd.DataFrame(
        {
            "interval_start": series_to_ct(raw["Interval Start"]),
            "interval_end": series_to_ct(raw["Interval End"]),
            "published_at": series_to_ct(raw["Publish Time"]),
            "actual_load_mw": pd.to_numeric(raw[total], errors="coerce"),
        }
    )
    return _tidy(out)


def normalize_load_15min(raw: pd.DataFrame, fetched_at: pd.Timestamp) -> pd.DataFrame:
    """gridstatus get_system_wide_actual_load output. ``published_at`` is when we
    fetched it: an honest upper bound on when it was known."""
    out = pd.DataFrame(
        {
            "interval_start": series_to_ct(raw["Interval Start"]),
            "interval_end": series_to_ct(raw["Interval End"]),
            "published_at": fetched_at.tz_convert(CT),
            "actual_load_mw": pd.to_numeric(raw["Demand"], errors="coerce"),
        }
    )
    return _tidy(out)


def _one_column(raw: pd.DataFrame, name: str) -> pd.Series:
    """A numeric column that may appear twice under one name.

    ERCOT renamed the wind report's columns on 2024-09-26 (INC-010) and gridstatus
    maps old and new names to the same label, so a pull spanning the change has
    two same-named columns, each filled only on its side of the change. Merge them;
    refuse if both hold different values for the same row instead of picking one.
    """
    col = raw[name]
    if isinstance(col, pd.Series):
        return pd.to_numeric(col, errors="coerce")
    copies = col.apply(pd.to_numeric, errors="coerce")
    filled = copies.notna().sum(axis=1)
    clash = (filled > 1) & (copies.max(axis=1) != copies.min(axis=1))
    if clash.any():
        raise ValueError(f"{int(clash.sum())} rows have conflicting values in duplicate column {name!r}")
    return copies.bfill(axis=1).iloc[:, 0]


def _tidy(df: pd.DataFrame) -> pd.DataFrame:
    return df.sort_values(["interval_start", "published_at"]).reset_index(drop=True)


# ---------------------------------------------------------------- fetch (network)


def _localize_post_times(post: pd.Series) -> pd.Series:
    """ERCOT post times are naive local times. On the November fall-back day an
    ambiguous 1 a.m. post time is read as the later (CST) instant, which can only
    make data look newer than it was, never older."""
    return pd.to_datetime(post).dt.tz_localize(
        "US/Central", ambiguous=False, nonexistent="shift_forward"
    )


def fetch_actual_load(api, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    """NP6-345-CD for operating days [start, end), with each file's post time."""
    from gridstatus import Ercot
    from gridstatus.ercot_api.ercot_api import ACTUAL_SYSTEM_LOAD_BY_WEATHER_ZONE_ENDPOINT

    # The archive is filtered by post date, which runs one day after the operating day.
    data = api.get_historical_data(
        endpoint=ACTUAL_SYSTEM_LOAD_BY_WEATHER_ZONE_ENDPOINT,
        start_date=start + pd.Timedelta(days=1),
        end_date=end + pd.Timedelta(days=1),
        add_post_datetime=True,
    )
    data = Ercot().parse_doc(data.rename(columns={"OperatingDay": "DeliveryDate"}))
    data["Publish Time"] = _localize_post_times(data["postDatetime"])
    data = data.rename(columns={"TOTAL": "System Total", "Total": "System Total"})
    keep = (data["Interval Start"] >= start) & (data["Interval Start"] < end)
    return data[keep].reset_index(drop=True)


def fetch_load_15min_live(start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    """ERCOT's 15-minute system load (no login). Only the last few days exist."""
    from gridstatus import Ercot

    return Ercot().get_system_wide_actual_load(start, end=end)


def pull_ercot(
    start: date | pd.Timestamp,
    end: date | pd.Timestamp,
    cfg: SenseConfig | None = None,
    api=None,
    save: bool = True,
    chunk_days: int = 7,
    resume: bool = True,
) -> dict[str, pd.DataFrame]:
    """Load, load forecast, wind and solar for [start, end), with publish times.

    Returns normalized frames keyed ``actual_load``, ``load_forecast``, ``wind``,
    ``solar``. Pulls ``chunk_days`` at a time and saves raw and normalized copies
    of each chunk to data/raw/ and data/processed/. With ``resume``, chunks
    already saved are read back instead of downloaded again.
    """
    cfg = cfg or SenseConfig.from_env()
    start_ts, end_ts = _as_day_start(start), _as_day_start(end)
    api = api or make_client()

    parts: dict[str, list[pd.DataFrame]] = {name: [] for name in DATASETS}
    for lo, hi in _chunks(start_ts, end_ts, chunk_days):
        done = {n: dataset_path(cfg.processed_dir, n, lo, hi) for n in DATASETS}
        if save and resume and all(p.exists() for p in done.values()):
            log.info("already pulled %s to %s; reusing", lo.date(), hi.date())
            for name, path in done.items():
                parts[name].append(load_frame(path))
            continue
        log.info("pulling ERCOT %s to %s", lo.date(), hi.date())
        raw = {
            "actual_load": fetch_actual_load(api, lo, hi),
            "load_forecast": api.get_load_forecast_by_model(lo, end=hi),
            "wind": api.get_wind_actual_and_forecast_hourly(lo, end=hi),
            "solar": api.get_solar_actual_and_forecast_hourly(lo, end=hi),
        }
        frames = {
            "actual_load": normalize_actual_load(raw["actual_load"]),
            "load_forecast": normalize_load_forecast(raw["load_forecast"]),
            "wind": normalize_renewables(raw["wind"], WIND_FORECAST_COLUMN),
            "solar": normalize_renewables(raw["solar"], SOLAR_FORECAST_COLUMN),
        }
        for name in DATASETS:
            if save:  # saved per chunk, so a later failure keeps earlier weeks
                save_frame(raw[name], dataset_path(cfg.raw_dir, name, lo, hi))
                save_frame(frames[name], done[name])
            parts[name].append(frames[name])
    return {name: pd.concat(dfs, ignore_index=True) for name, dfs in parts.items()}


DATASETS = ("actual_load", "load_forecast", "wind", "solar")


def _chunks(start: pd.Timestamp, end: pd.Timestamp, days: int):
    lo = start
    while lo < end:
        hi = min(_as_day_start((lo + pd.Timedelta(days=days, hours=12)).date()), end)
        yield lo, hi
        lo = hi


def _as_day_start(value: date | pd.Timestamp) -> pd.Timestamp:
    if isinstance(value, pd.Timestamp) and value.tzinfo is not None:
        return value.tz_convert(CT)
    return day_start(pd.Timestamp(value).date())
