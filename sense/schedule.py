"""When Sense scans, and one scan end to end.

Scans run every ``scan_every_minutes`` inside the daily window, in season only.
All of it comes from SenseConfig, so the team can change it without code edits.
The orchestrator (step 4) decides what to do with each RiskRecord.
"""

from __future__ import annotations

import logging
import time
from datetime import date

import pandas as pd

from sense.config import CT, SenseConfig
from sense.models import RiskResult, Snapshot
from sense.timeutil import as_ct, day_start, next_day_start

log = logging.getLogger(__name__)


def scan_times(day: date, cfg: SenseConfig) -> list[pd.Timestamp]:
    """Scan times on one day: window start, then every scan_every_minutes, while
    still inside the window. Empty outside the season."""
    if day.month not in cfg.season_months:
        return []
    first = _wall_clock(day, cfg.window_start_hour)
    last = next_day_start(day) if cfg.window_end_hour == 24 else _wall_clock(day, cfg.window_end_hour)
    step = pd.Timedelta(minutes=cfg.scan_every_minutes)
    out, ts = [], first
    while ts < last:
        out.append(ts)
        ts += step
    return out


def _wall_clock(day: date, hour: int) -> pd.Timestamp:
    """Local clock time on ``day`` (not midnight + N hours, which drifts on DST days)."""
    return pd.Timestamp(day.year, day.month, day.day, hour).tz_localize(
        CT, ambiguous=False, nonexistent="shift_forward"
    )


def next_scan_after(now, cfg: SenseConfig, horizon_days: int = 400) -> pd.Timestamp:
    now = as_ct(now)
    for offset in range(horizon_days):
        day = (now + pd.Timedelta(days=offset)).date()
        for ts in scan_times(day, cfg):
            if ts > now:
                return ts
    raise RuntimeError("no scan time in the next year; check season_months")


def run_scan(as_of=None, cfg: SenseConfig | None = None, mode: str = "replay") -> tuple[Snapshot, RiskResult | None]:
    """One scan. ``replay`` reads data/processed as of ``as_of``; ``live`` first pulls
    the latest ERCOT and NWS data for today, then scores now."""
    from sense.risk import NotCalibratedError, NotScorableError, score
    from sense.snapshot import build_snapshot

    cfg = cfg or SenseConfig.from_env()
    if mode == "live":
        from sense.ercot import fetch_load_15min_live, normalize_load_15min, pull_ercot
        from sense.store import dataset_path, save_frame
        from sense.weather import pull_weather

        now = pd.Timestamp.now(tz=CT)
        today = day_start(now.date())
        pull_ercot(today - pd.Timedelta(days=2), today + pd.Timedelta(days=1), cfg)
        pull_weather(today, today + pd.Timedelta(days=1), mode="live", cfg=cfg)
        if cfg.resolution_minutes < 60:
            raw = fetch_load_15min_live(today, now)
            save_frame(normalize_load_15min(raw, now), dataset_path(cfg.processed_dir, "load_15min", today, now))
        as_of = now
    elif as_of is None:
        raise ValueError("replay mode needs as_of")

    snap = build_snapshot(as_of, cfg=cfg)
    try:
        result = score(snap, cfg)
    except (NotScorableError, NotCalibratedError) as exc:
        log.warning("not scored: %s", exc)
        result = None
    return snap, result


def run_live_loop(cfg: SenseConfig | None = None) -> None:  # pragma: no cover - long-running
    cfg = cfg or SenseConfig.from_env()
    while True:
        nxt = next_scan_after(pd.Timestamp.now(tz=CT), cfg)
        log.info("next scan at %s", nxt)
        time.sleep(max(0.0, (nxt - pd.Timestamp.now(tz=CT)).total_seconds()))
        run_scan(cfg=cfg, mode="live")
