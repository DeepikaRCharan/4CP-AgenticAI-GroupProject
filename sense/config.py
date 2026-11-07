"""Sense-stage settings.

Nothing here is hard-coded into the pipeline: every field has a default and can be
overridden with an environment variable named ``SENSE_<FIELD>`` (for example
``SENSE_WINDOW_START_HOUR=6``), or by passing a ``SenseConfig`` directly.

Defaults that are judgment calls rather than facts are marked TEAM DECISION and are
listed in the PR for the team to confirm.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, fields, replace
from pathlib import Path
from zoneinfo import ZoneInfo

from schemas.window import SCAN_WINDOW_END_HOUR, SCAN_WINDOW_START_HOUR

CT = ZoneInfo("America/Chicago")  # Central Prevailing Time (CST/CDT)
REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class LoadCenter:
    """A Texas load center used for temperature."""

    name: str
    lat: float
    lon: float
    nws_station: str  # ICAO station id for live NWS observations


DEFAULT_LOAD_CENTERS: tuple[LoadCenter, ...] = (
    LoadCenter("Dallas", 32.7767, -96.7970, "KDAL"),
    LoadCenter("Houston", 29.7604, -95.3698, "KHOU"),
    LoadCenter("Austin", 30.2672, -97.7431, "KAUS"),
    LoadCenter("San Antonio", 29.4241, -98.4936, "KSAT"),
)


@dataclass(frozen=True)
class SenseConfig:
    # --- Season and window (Blueprint: hourly, 7 a.m.-7 p.m. US Central, June-Sept)
    season_months: tuple[int, ...] = (6, 7, 8, 9)
    # The window defaults come from schemas.window, which also bounds TimeWindow.
    # Overrides outside those bounds (e.g. 0-24 in the DST tests) are for data
    # handling only: snapshots, scan times, coverage. They are not for producing
    # windows, because score() would build a TimeWindow the schema rejects.
    window_start_hour: int = SCAN_WINDOW_START_HOUR  # first local hour kept
    window_end_hour: int = SCAN_WINDOW_END_HOUR  # exclusive

    # --- Schedule
    scan_every_minutes: int = 60  # Blueprint: hourly scans
    # TEAM DECISION: 4CP is set on 15-minute intervals, so live mode also keeps
    # ERCOT's 15-minute system load. History is hourly only (see PR).
    resolution_minutes: int = 15

    # --- Weather
    load_centers: tuple[LoadCenter, ...] = DEFAULT_LOAD_CENTERS
    # GFS is the one Open-Meteo model whose archived forecasts reach back to
    # March 2021, so every backtest summer uses the same model.
    open_meteo_model: str = "gfs_global"
    # Open-Meteo stamps "previous_day1" values as predicted 24 h before valid time
    # but does not publish when each run became downloadable. TEAM DECISION:
    # conservative allowance before a weather forecast counts as known.
    weather_publish_lag_hours: float = 6.0
    nws_user_agent: str = "4CP-Peak-Alert-Agent (class project)"

    # --- Data-quality thresholds (TEAM DECISION; used only to raise flags)
    stale_forecast_hours: float = 3.0  # ERCOT posts forecasts hourly
    actual_load_overdue_hours: float = 30.0  # NP6-345 posts once, the next day
    renewables_actual_overdue_hours: float = 3.0  # NP4-732/737 post hourly

    # --- Risk score
    # Standard deviation (MW) of ERCOT's daily peak forecast error, measured by
    # sense.risk.calibrate_forecast_error() on past summers. None = not calibrated.
    forecast_error_sd_mw: float | None = None
    forecast_error_bias_mw: float = 0.0
    # Baseline rule fires when the forecast peak is within this many MW of the
    # month-to-date peak. 0 = only when the forecast meets or beats it.
    baseline_margin_mw: float = 0.0

    # --- Storage (data/ is git-ignored: data/raw/ and data/processed/)
    data_dir: Path = REPO_ROOT / "data"

    def __post_init__(self) -> None:
        if not 0 <= self.window_start_hour < self.window_end_hour <= 24:
            raise ValueError("need 0 <= window_start_hour < window_end_hour <= 24")
        if self.resolution_minutes <= 0 or 60 % self.resolution_minutes:
            raise ValueError("resolution_minutes must divide 60")
        if self.scan_every_minutes <= 0:
            raise ValueError("scan_every_minutes must be positive")
        if not self.season_months or not set(self.season_months) <= set(range(1, 13)):
            raise ValueError("season_months must be month numbers 1-12")

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def processed_dir(self) -> Path:
        return self.data_dir / "processed"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, **overrides) -> SenseConfig:
        """Defaults, then SENSE_* environment variables, then keyword overrides."""
        env = os.environ if env is None else env
        values: dict = {}
        for f in fields(cls):
            raw = env.get(f"SENSE_{f.name.upper()}")
            if raw is None or f.name == "load_centers":
                continue
            values[f.name] = _parse(f.name, raw)
        return replace(cls(), **{**values, **overrides})


def _parse(name: str, raw: str):
    raw = raw.strip()
    if name == "season_months":
        return tuple(int(x) for x in raw.split(",") if x.strip())
    if name == "data_dir":
        return Path(raw)
    if name in {"open_meteo_model", "nws_user_agent"}:
        return raw
    if name == "forecast_error_sd_mw":
        return None if raw.lower() in {"", "none"} else float(raw)
    if name.endswith(("_hour", "_minutes")):
        return int(raw)
    return float(raw)
