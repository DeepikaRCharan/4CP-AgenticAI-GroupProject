"""Temperature at the load centers, forecast and observed, with issue times.

Historical (replay/backtest), Open-Meteo, no key:
- Forecast: Previous Runs API, ``temperature_2m_previous_day1`` = the value the
  model predicted 24 h before the valid time, so ``issued_at = valid_time - 24 h``.
  GFS is used for every year because it is archived back to March 2021.
- Observed: Historical Weather API (reanalysis). ``issued_at = valid_time``: a
  station reading is known in real time even though the archive copy is later.

Live, NWS (api.weather.gov), no key:
- Forecast: the hourly gridpoint forecast; ``issued_at`` = its ``updateTime``.
- Observed: the nearest airport station; ``issued_at`` = observation time.

All requests to Open-Meteo use UTC. Asking it for America/Chicago applies one fixed
offset to the whole response (today's), which shifts summer hours by one (see
docs/incident_log.md, INC-002).
"""

from __future__ import annotations

from datetime import date
from typing import Literal

import pandas as pd
import requests

from sense.config import CT, LoadCenter, SenseConfig
from sense.store import dataset_path, save_frame

OPEN_METEO_PREVIOUS_RUNS = "https://previous-runs-api.open-meteo.com/v1/forecast"
OPEN_METEO_ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
NWS_BASE = "https://api.weather.gov"
FORECAST_VAR = "temperature_2m_previous_day1"
FORECAST_LEAD = pd.Timedelta(hours=24)
TIMEOUT = (10, 30)

COLUMNS = ["city", "kind", "valid_time", "issued_at", "temp_f", "source"]


# ---------------------------------------------------------------- parse (pure)


def parse_open_meteo(payload: dict, city: str, kind: str, variable: str) -> pd.DataFrame:
    """Open-Meteo hourly JSON (requested in UTC) -> rows in Central time."""
    if payload.get("utc_offset_seconds", 0) != 0:
        raise ValueError("Open-Meteo response is not in UTC; request timezone=GMT")
    hourly = payload["hourly"]
    valid = pd.to_datetime(pd.Series(hourly["time"]), utc=True).dt.tz_convert(CT)
    temps = pd.to_numeric(pd.Series(hourly[variable]), errors="coerce")
    issued = valid - FORECAST_LEAD if kind == "forecast" else valid
    df = pd.DataFrame(
        {
            "city": city,
            "kind": kind,
            "valid_time": valid,
            "issued_at": issued,
            "temp_f": temps,
            "source": f"open-meteo:{variable}",
        }
    )
    return df.dropna(subset=["temp_f"]).reset_index(drop=True)


def parse_nws_forecast(payload: dict, city: str) -> pd.DataFrame:
    """NWS /gridpoints/.../forecast/hourly JSON -> forecast rows."""
    props = payload["properties"]
    issued = pd.Timestamp(props.get("updateTime") or props["generatedAt"]).tz_convert(CT)
    rows = []
    for period in props["periods"]:
        temp = period.get("temperature")
        if isinstance(temp, dict):  # newer payloads wrap the value
            temp = temp.get("value")
        if temp is None:
            continue
        unit = period.get("temperatureUnit", "F")
        rows.append(
            {
                "city": city,
                "kind": "forecast",
                "valid_time": pd.Timestamp(period["startTime"]).tz_convert(CT),
                "issued_at": issued,
                "temp_f": float(temp) if unit == "F" else float(temp) * 9 / 5 + 32,
                "source": "nws:forecastHourly",
            }
        )
    return pd.DataFrame(rows, columns=COLUMNS)


def parse_nws_observations(payload: dict, city: str) -> pd.DataFrame:
    """NWS /stations/{id}/observations JSON -> one observed row per hour.

    Routine readings land a few minutes before the hour, so each is assigned to
    the nearest hour; ``issued_at`` keeps the real reading time.
    """
    rows = []
    for feature in payload.get("features", []):
        props = feature["properties"]
        value = (props.get("temperature") or {}).get("value")
        if value is None:
            continue
        observed = pd.Timestamp(props["timestamp"]).tz_convert(CT)
        rows.append(
            {
                "city": city,
                "kind": "observed",
                "valid_time": observed.round("h"),
                "issued_at": observed,
                "temp_f": float(value) * 9 / 5 + 32,
                "source": f"nws:{props.get('station', '').rsplit('/', 1)[-1]}",
            }
        )
    df = pd.DataFrame(rows, columns=COLUMNS)
    if df.empty:
        return df
    return (
        df.sort_values("issued_at")
        .drop_duplicates(["city", "valid_time"], keep="last")
        .reset_index(drop=True)
    )


# ---------------------------------------------------------------- fetch (network)


def _get(session: requests.Session, url: str, params: dict | None = None, ua: str = "") -> dict:
    headers = {"User-Agent": ua, "Accept": "application/geo+json, application/json"}
    resp = session.get(url, params=params, headers=headers, timeout=TIMEOUT)
    resp.raise_for_status()
    return resp.json()


def _open_meteo_params(center: LoadCenter, start: date, end_inclusive: date) -> dict:
    return {
        "latitude": center.lat,
        "longitude": center.lon,
        "temperature_unit": "fahrenheit",
        "timezone": "GMT",
        "start_date": start.isoformat(),
        "end_date": end_inclusive.isoformat(),
    }


def fetch_historical(center: LoadCenter, start: date, end: date, cfg: SenseConfig, session) -> pd.DataFrame:
    # Pad one day on each side: the UTC day boundary is not the Central one.
    first, last = start - pd.Timedelta(days=1), end
    base = _open_meteo_params(center, first, last)
    forecast = _get(
        session,
        OPEN_METEO_PREVIOUS_RUNS,
        {**base, "hourly": FORECAST_VAR, "models": cfg.open_meteo_model},
    )
    observed = _get(session, OPEN_METEO_ARCHIVE, {**base, "hourly": "temperature_2m"})
    return pd.concat(
        [
            parse_open_meteo(forecast, center.name, "forecast", FORECAST_VAR),
            parse_open_meteo(observed, center.name, "observed", "temperature_2m"),
        ],
        ignore_index=True,
    )


def fetch_live(center: LoadCenter, start: pd.Timestamp, end: pd.Timestamp, cfg: SenseConfig, session) -> pd.DataFrame:
    ua = cfg.nws_user_agent
    point = _get(session, f"{NWS_BASE}/points/{center.lat:.4f},{center.lon:.4f}", ua=ua)
    forecast = _get(session, point["properties"]["forecastHourly"], ua=ua)
    obs = _get(
        session,
        f"{NWS_BASE}/stations/{center.nws_station}/observations",
        {"start": start.tz_convert("UTC").isoformat(), "end": end.tz_convert("UTC").isoformat()},
        ua=ua,
    )
    return pd.concat(
        [parse_nws_forecast(forecast, center.name), parse_nws_observations(obs, center.name)],
        ignore_index=True,
    )


def pull_weather(
    start: date | pd.Timestamp,
    end: date | pd.Timestamp,
    mode: Literal["live", "historical"] = "historical",
    cfg: SenseConfig | None = None,
    session: requests.Session | None = None,
    save: bool = True,
) -> pd.DataFrame:
    """Hourly temperature rows for every load center over [start, end).

    Columns: city, kind ("forecast" | "observed"), valid_time, issued_at, temp_f,
    source. Times are Central. A forecast row is only usable at as_of when
    ``issued_at + weather_publish_lag_hours <= as_of`` (enforced in build_snapshot).
    """
    cfg = cfg or SenseConfig.from_env()
    session = session or requests.Session()
    start_ts, end_ts = _day(start), _day(end)
    parts = []
    for center in cfg.load_centers:
        if mode == "historical":
            df = fetch_historical(center, start_ts.date(), end_ts.date(), cfg, session)
        elif mode == "live":
            df = fetch_live(center, start_ts, end_ts, cfg, session)
        else:
            raise ValueError("mode must be 'live' or 'historical'")
        parts.append(df)
    out = pd.concat(parts, ignore_index=True)
    out = out[(out["valid_time"] >= start_ts) & (out["valid_time"] < end_ts)]
    out = out.sort_values(["city", "kind", "valid_time", "issued_at"]).reset_index(drop=True)
    if save:
        save_frame(out, dataset_path(cfg.processed_dir, "weather", start_ts, end_ts))
    return out


def _day(value) -> pd.Timestamp:
    ts = pd.Timestamp(value)
    if ts.tzinfo is None:
        return ts.normalize().tz_localize(CT)
    return ts.tz_convert(CT)

