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
from sense.store import dataset_path, save_frame
from sense.timeutil import day_start, series_to_ct

log = logging.getLogger(__name__)

WIND_FORECAST_COLUMN = "STWPF SYSTEM WIDE"  # short-term wind power forecast
SOLAR_FORECAST_COLUMN = "STPPF SYSTEM WIDE"  # short-term PV power forecast
ACTUAL_COLUMN = "GEN SYSTEM WIDE"


# ---------------------------------------------------------------- client


def make_client():
    """An authenticated gridstatus ErcotAPI. Credentials come only from the environment."""
    load_env_file()
    check_ercot_credentials()
    # Not exported from the gridstatus package root (see INC-006).
    from gridstatus.ercot_api.ercot_api import ErcotAPI

    return ErcotAPI()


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
            "actual_mw": pd.to_numeric(raw[ACTUAL_COLUMN], errors="coerce"),
            "forecast_mw": pd.to_numeric(raw[forecast_column], errors="coerce"),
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
) -> dict[str, pd.DataFrame]:
    """Load, load forecast, wind and solar for [start, end), with publish times.

    Returns normalized frames keyed ``actual_load``, ``load_forecast``, ``wind``,
    ``solar``. Raw and normalized copies go to data/raw/ and data/processed/.
    """
    cfg = cfg or SenseConfig.from_env()
    start_ts, end_ts = _as_day_start(start), _as_day_start(end)
    api = api or make_client()

    raw = {
        "actual_load": fetch_actual_load(api, start_ts, end_ts),
        "load_forecast": api.get_load_forecast_by_model(start_ts, end=end_ts),
        "wind": api.get_wind_actual_and_forecast_hourly(start_ts, end=end_ts),
        "solar": api.get_solar_actual_and_forecast_hourly(start_ts, end=end_ts),
    }
    frames = {
        "actual_load": normalize_actual_load(raw["actual_load"]),
        "load_forecast": normalize_load_forecast(raw["load_forecast"]),
        "wind": normalize_renewables(raw["wind"], WIND_FORECAST_COLUMN),
        "solar": normalize_renewables(raw["solar"], SOLAR_FORECAST_COLUMN),
    }
    if save:
        for name in frames:
            save_frame(raw[name], dataset_path(cfg.raw_dir, name, start_ts, end_ts))
            save_frame(frames[name], dataset_path(cfg.processed_dir, name, start_ts, end_ts))
    return frames


def _as_day_start(value: date | pd.Timestamp) -> pd.Timestamp:
    if isinstance(value, pd.Timestamp) and value.tzinfo is not None:
        return value.tz_convert(CT)
    return day_start(pd.Timestamp(value).date())
