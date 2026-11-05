"""SYNTHETIC test data shaped like the normalized Sense frames.

These numbers are made up for unit tests only. They follow simple formulas so a
test can predict any value; they are not ERCOT or weather data.
"""

from __future__ import annotations

import math
from datetime import date

import pandas as pd

from sense.config import DEFAULT_LOAD_CENTERS, SenseConfig
from sense.store import SenseData
from sense.timeutil import day_intervals, next_day_start

H = pd.Timedelta(hours=1)
FORECAST_HORIZON = pd.Timedelta(hours=36)
CITIES = [c.name for c in DEFAULT_LOAD_CENTERS]


def actual_mw(ts: pd.Timestamp) -> float:
    """Daily curve peaking at 17:00 local, rising 100 MW a day through the month."""
    hour = ts.hour + ts.minute / 60
    shape = max(0.0, math.sin(math.pi * (hour - 5) / 24))
    return round(50_000 + 30_000 * shape + 100 * ts.day, 1)


def forecast_mw(target: pd.Timestamp, posted: pd.Timestamp) -> float:
    """Over-forecasts by 10 MW per hour of lead time."""
    lead_h = (target - posted) / H
    return round(actual_mw(target) + 10 * lead_h, 1)


def temp_f(ts: pd.Timestamp, city_i: int) -> float:
    return round(80 + 15 * max(0.0, math.sin(math.pi * (ts.hour - 6) / 14)) + city_i, 1)


def make_data(start: date, days: int, cfg: SenseConfig | None = None) -> SenseData:
    hours = [ts for k in range(days) for ts in day_intervals((pd.Timestamp(start) + pd.Timedelta(days=k)).date(), 60)]
    first, last = hours[0], hours[-1] + H

    actual = pd.DataFrame(
        {
            "interval_start": hours,
            "interval_end": [h + H for h in hours],
            # NP6-345 style: the whole operating day is posted at 01:00 the next day
            "published_at": [next_day_start(h.date()) + H for h in hours],
            "actual_load_mw": [actual_mw(h) for h in hours],
        }
    )

    postings = pd.date_range(first - pd.Timedelta(hours=12), last, freq="h")
    lf, wind, solar = [], [], []
    for p in postings:
        posted = p + pd.Timedelta(minutes=30)
        for target in pd.date_range(p, p + FORECAST_HORIZON, freq="h", inclusive="left"):
            lf.append((target, target + H, posted, "E", forecast_mw(target, posted)))
        for target in pd.date_range(p - pd.Timedelta(hours=6), p + FORECAST_HORIZON, freq="h", inclusive="left"):
            done = target + H <= p
            wind.append((target, target + H, posted, 6_000.0 if done else None, 6_100.0))
            solar.append((target, target + H, posted, 20_000.0 if done else None, 20_500.0))

    def frame(rows, cols):
        return pd.DataFrame(rows, columns=cols)

    weather = []
    for i, city in enumerate(CITIES):
        for h in hours:
            weather.append((city, "forecast", h, h - pd.Timedelta(hours=24), temp_f(h, i) + 1, "synthetic"))
            weather.append((city, "observed", h, h, temp_f(h, i), "synthetic"))

    ren_cols = ["interval_start", "interval_end", "published_at", "actual_mw", "forecast_mw"]
    return SenseData(
        actual_load=actual,
        load_forecast=frame(lf, ["interval_start", "interval_end", "published_at", "model", "forecast_load_mw"]),
        wind=frame(wind, ren_cols),
        solar=frame(solar, ren_cols),
        weather=frame(weather, ["city", "kind", "valid_time", "issued_at", "temp_f", "source"]),
    )
