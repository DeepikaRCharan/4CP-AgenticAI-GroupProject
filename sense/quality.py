"""Coverage report for a pull: row counts, time span, gaps, duplicates, late data.

Unlike build_snapshot (which sees only what was known at as_of), this looks at a
pull with hindsight, so it can tell "never published" (missing) from "published
after the expected delay" (late).
"""

from __future__ import annotations

import pandas as pd

from sense.config import SenseConfig
from sense.timeutil import day_intervals

_VALUE = {
    "actual_load": "actual_load_mw",
    "load_forecast": "forecast_load_mw",
    "wind": "forecast_mw",
    "solar": "forecast_mw",
    "load_15min": "actual_load_mw",
}


def _hours(start: pd.Timestamp, end: pd.Timestamp) -> pd.DatetimeIndex:
    days = pd.date_range(start.normalize(), end.normalize(), freq="D", inclusive="left")
    return pd.DatetimeIndex([ts for d in days for ts in day_intervals(d.date(), 60)])


def _spans(stamps: list[pd.Timestamp]) -> list[str]:
    """Collapse consecutive missing hours into readable ranges."""
    out, run = [], []
    for ts in stamps:
        if run and ts - run[-1] != pd.Timedelta(hours=1):
            out.append(run)
            run = []
        run.append(ts)
    if run:
        out.append(run)
    fmt = "%Y-%m-%d %H:%M %Z"
    return [r[0].strftime(fmt) if len(r) == 1 else f"{r[0]:{fmt}} → {r[-1]:{fmt}} ({len(r)} h)" for r in out]


def coverage_report(
    frames: dict[str, pd.DataFrame],
    start: pd.Timestamp,
    end: pd.Timestamp,
    cfg: SenseConfig | None = None,
) -> dict[str, dict]:
    cfg = cfg or SenseConfig.from_env()
    hours = _hours(start, end)
    report = {}
    for name, df in frames.items():
        if df is None or df.empty:
            report[name] = {"rows": 0}
            continue
        value = _VALUE.get(name)
        keys = ["interval_start", "published_at"] + (["model"] if "model" in df else [])
        entry = {
            "rows": len(df),
            "interval_start_min": df["interval_start"].min(),
            "interval_start_max": df["interval_start"].max(),
            "published_min": df["published_at"].min(),
            "published_max": df["published_at"].max(),
            "duplicate_rows": int(df.duplicated(keys).sum()),
        }
        targets = df[(df["interval_start"] >= start) & (df["interval_start"] < end)]
        if name == "actual_load":
            have = set(targets["interval_start"])
            entry["missing_hours"] = _spans([h for h in hours if h not in have])
            first = targets.groupby("interval_start")["published_at"].min()
            delay = first - (first.index + pd.Timedelta(hours=1)).to_series(index=first.index)
            late = delay[delay > pd.Timedelta(hours=cfg.actual_load_overdue_hours)]
            entry["late_hours"] = len(late)
            entry["publish_delay_hours_median"] = round(delay.median().total_seconds() / 3600, 1)
            entry["publish_delay_hours_max"] = round(delay.max().total_seconds() / 3600, 1)
        else:
            postings = set(df["published_at"].dt.floor("h"))
            entry["postings"] = len(set(df["published_at"]))
            entry["missing_posting_hours"] = _spans([h for h in hours if h not in postings])
            with_value = set(targets.loc[targets[value].notna(), "interval_start"]) if value else set()
            entry["target_hours_without_forecast"] = _spans([h for h in hours if h not in with_value])
            if name in ("wind", "solar"):
                with_actual = set(targets.loc[targets["actual_mw"].notna(), "interval_start"])
                entry["target_hours_without_actual"] = _spans([h for h in hours if h not in with_actual])
            if name == "load_forecast":
                entry["models_in_use"] = sorted(df["model"].unique())
        report[name] = entry
    return report


def print_report(report: dict[str, dict]) -> None:
    for name, entry in report.items():
        print(f"\n== {name}")
        for key, value in entry.items():
            if isinstance(value, list) and len(value) > 8:
                print(f"  {key}: {len(value)} spans, first: {value[:8]}")
            else:
                print(f"  {key}: {value}")
