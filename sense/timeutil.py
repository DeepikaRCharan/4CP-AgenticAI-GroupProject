"""Timezone helpers. Every timestamp in Sense is timezone-aware Central time.

Comparisons are made on absolute instants, so the repeated 1 a.m. hour in
November and the missing 2 a.m. hour in March are handled without special cases.
"""

from __future__ import annotations

from datetime import date, datetime

import numpy as np
import pandas as pd

from sense.config import CT, SenseConfig


def as_ct(ts: datetime | pd.Timestamp | str) -> pd.Timestamp:
    """One timestamp to Central time. Naive input is rejected, not guessed."""
    out = pd.Timestamp(ts)
    if out.tzinfo is None:
        raise ValueError(f"timestamp {ts!r} has no timezone")
    return out.tz_convert(CT)


def series_to_ct(values: pd.Series) -> pd.Series:
    """A column of aware timestamps (any zone, or ISO strings with offsets) to CT."""
    if isinstance(values.dtype, pd.DatetimeTZDtype):
        return values.dt.tz_convert(CT)
    if pd.api.types.is_datetime64_any_dtype(values.dtype):
        raise ValueError("naive timestamps: localize them before calling series_to_ct")
    # ISO8601, not a format guessed from the first value: ERCOT publish times mix
    # "07:30:01-05:00" and "05:50:00.724000-05:00" in one file (INC-011).
    return pd.to_datetime(values, utc=True, format="ISO8601").dt.tz_convert(CT)


def day_start(day: date) -> pd.Timestamp:
    """Local midnight. US DST changes happen at 2 a.m., so midnight always exists."""
    return pd.Timestamp(day.year, day.month, day.day).tz_localize(CT)


def next_day_start(day: date) -> pd.Timestamp:
    return day_start((day_start(day) + pd.Timedelta(hours=36)).date())


def day_intervals(day: date, freq_minutes: int) -> pd.DatetimeIndex:
    """All interval starts in one local day: 23 h in March, 25 h in November."""
    return pd.date_range(
        day_start(day), next_day_start(day), freq=f"{freq_minutes}min", inclusive="left"
    )


def in_window(ts: pd.Series | pd.DatetimeIndex, cfg: SenseConfig) -> np.ndarray:
    """Boolean array: True where the interval starts inside the season and window."""
    local = pd.DatetimeIndex(ts).tz_convert(CT)
    return np.asarray(
        local.month.isin(cfg.season_months)
        & (local.hour >= cfg.window_start_hour)
        & (local.hour < cfg.window_end_hour)
    )


def window_intervals(day: date, cfg: SenseConfig, freq_minutes: int = 60) -> pd.DatetimeIndex:
    """Interval starts inside the window on one day (empty outside the season)."""
    idx = day_intervals(day, freq_minutes)
    return idx[in_window(idx, cfg)]
