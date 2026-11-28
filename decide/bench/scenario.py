"""Scenario files for the Analyst-Skeptic bench.

A scenario is everything the fake tools may answer for one evaluation case
(learn/eval_cases.csv) at the decision scan, frozen into a JSON file:

- Built only from what was public at the scan (sense.snapshot.build_snapshot).
- Dates are masked. Times are written relative to the operating day ("D0 16:00"
  is 4 p.m. today, "D-1 05:50" is 5:50 a.m. yesterday); tools give the month and
  whether today is a weekday, never the date or year, so a model cannot look the
  day up in what it remembers about ERCOT.
- No answers. The expected decision stays in learn/eval_cases.csv.
- ``context`` has the orchestrator's ScanContext fields (FakeTools.scan_context()
  adds notice_hours from facility.json); ``risk_record`` is the scan's record
  without its timestamp.

``meta`` holds the real date and the calibration used. Tools never return it;
it is there for grading and for rebuilding the file.
"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import replace
from datetime import date
from pathlib import Path

import pandas as pd

from sense.config import CT, REPO_ROOT, SenseConfig
from sense.fourcp import load_4cp
from sense.risk import score
from sense.snapshot import build_snapshot, latest_version
from sense.store import SenseData
from sense.timeutil import in_window

BENCH_DIR = Path(__file__).resolve().parent
SCENARIO_DIR = BENCH_DIR / "scenarios"
CASES_PATH = REPO_ROOT / "learn" / "eval_cases.csv"
BUILDER_VERSION = 2


# ---------------------------------------------------------------- masking


def mask(ts, today: date) -> str | None:
    """'D0 16:00' for 4 p.m. on the operating day, 'D-1 05:50' for the day before."""
    if ts is None or (not isinstance(ts, str) and pd.isna(ts)):
        return None
    t = pd.Timestamp(ts).tz_convert(CT)
    offset = (t.date() - today).days
    return f"D{offset:+d} {t:%H:%M}" if offset else f"D0 {t:%H:%M}"


# A date and time as Sense writes them in free text: "2023-06-27 01:30 CDT",
# ISO "2023-06-27T06:55:00-05:00", or with " UTC". A bare date is handled after.
_DATETIME = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?(?: (?:CDT|CST|UTC))?"
)
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")


def mask_text(text: str, today: date) -> str:
    """Free text (a data flag's detail) with every date and time written like mask():
    Sense's stale-forecast flag says "newest published 2023-06-27 01:30 CDT", which
    would give the day away. A time with no offset is US Central unless marked UTC."""

    def stamp(m: re.Match) -> str:
        s, utc = m.group(0), m.group(0).endswith(" UTC")
        s = re.sub(r" (?:CDT|CST|UTC)$", "", s)
        ts = pd.Timestamp(s)
        if ts.tzinfo is None:
            ts = ts.tz_localize("UTC") if utc else ts.tz_localize(CT, ambiguous=True, nonexistent="shift_forward")
        return mask(ts, today)

    def day_only(m: re.Match) -> str:
        offset = (date.fromisoformat(m.group(0)) - today).days
        return f"D{offset:+d}" if offset else "D0"

    return _DATE.sub(day_only, _DATETIME.sub(stamp, text))


def day_type(day: date) -> str:
    return "weekend" if pd.Timestamp(day).dayofweek >= 5 else "weekday"


def scan_time(day: date, hour: int) -> pd.Timestamp:
    """Local clock time on ``day`` (not midnight + N hours, which drifts on DST days)."""
    return pd.Timestamp(day.year, day.month, day.day, hour).tz_localize(CT)


# ---------------------------------------------------------------- per-day features


def morning_features(data: SenseData, days: list[date], cfg: SenseConfig, hour: int) -> pd.DataFrame:
    """For each day: what the scan at ``hour`` knew (forecast peak, month-to-date
    peak) and what happened (actual in-window peak). Used for similar days and
    for calibration. Rows where the scan had no forecast are dropped."""
    actual = latest_version(data.actual_load, "actual_load_mw")
    actual = actual[in_window(actual["interval_start"], cfg)]
    rows = []
    for day in days:
        as_of = scan_time(day, hour)
        snap = build_snapshot(as_of, data, cfg)
        same = actual[actual["interval_start"].dt.date == day]
        if not snap.forecast_today or same.empty:
            continue
        top = max(snap.forecast_today, key=lambda r: r.forecast_load_mw)
        peak_row = same.loc[same["actual_load_mw"].idxmax()]
        rows.append(
            {
                "day": day,
                "forecast_peak_mw": top.forecast_load_mw,
                "forecast_peak_hour": pd.Timestamp(top.timestamp).hour,
                "month_to_date_peak_mw": snap.month_to_date_peak_mw,
                "actual_peak_mw": float(peak_row["actual_load_mw"]),
                "actual_peak_hour": peak_row["interval_start"].hour,
            }
        )
    df = pd.DataFrame(rows)
    df["error_mw"] = df["actual_peak_mw"] - df["forecast_peak_mw"]
    return df


def calibration(features: pd.DataFrame, years: int | list[int]) -> dict:
    """sd and bias of ERCOT's morning peak forecast error over one summer, or
    pooled over several. ``summer`` is set for one summer, ``summers`` always."""
    pool = [years] if isinstance(years, int) else sorted(years)
    sel = features[pd.to_datetime(features["day"]).dt.year.isin(pool)]
    if len(sel) < 2:
        raise ValueError(f"not enough days to calibrate on {pool}")
    out = {"summers": pool, "sd_mw": float(sel["error_mw"].std(ddof=1)), "bias_mw": float(sel["error_mw"].mean()), "n_days": len(sel)}
    return {"summer": pool[0], **out} if len(pool) == 1 else out


# ---------------------------------------------------------------- build


def _official_4cp(fourcp: pd.DataFrame, as_of: pd.Timestamp) -> dict[tuple[int, int], date]:
    """4CP days ERCOT had published by as_of (results come out each November)."""
    published = pd.to_datetime(fourcp["source_published_at"], utc=True)
    known = fourcp[published <= as_of]
    return {(r.year, r.month): r.interval_time_published.date() for r in known.itertuples()}


def build_scenario(
    case: dict,
    data: SenseData,
    features: pd.DataFrame,
    calib: dict,
    cfg: SenseConfig,
    hour: int = 7,
) -> dict:
    """One scenario file's content for one eval case row."""
    day = date.fromisoformat(case["day"])
    as_of = scan_time(day, hour)
    scored_cfg = replace(cfg, forecast_error_sd_mw=calib["sd_mw"], forecast_error_bias_mw=calib["bias_mw"])
    snap = build_snapshot(as_of, data, scored_cfg)
    result = score(snap, scored_cfg)

    # DataFlag shape. interval_start stays empty so no real time leaks; a flagged
    # hour is given masked in the detail instead, and any date in the detail
    # itself is masked too.
    flags = [
        {
            "kind": f.kind,
            "dataset": f.dataset,
            "interval_start": None,
            "detail": mask_text(f.detail, day)
            if f.interval_start is None
            else f"{mask_text(f.detail, day)} (hour {mask(f.interval_start, day)})",
        }
        for f in snap.flags
    ]
    intervals = [
        {
            "hour": mask(r.timestamp, day),
            "actual_load_mw": round(r.actual_load_mw, 1),
            "forecast_load_mw": round(r.forecast_load_mw, 1),
            "forecast_issued": mask(r.forecast_issued_at, day),
            "wind_mw": round(r.wind_mw, 1),
            "solar_mw": round(r.solar_mw, 1),
            "net_load_mw": round(r.net_load_mw, 1),
            "temp_f": round(r.temp_f, 1),
            "month_to_date_peak_mw": round(r.month_to_date_peak_mw, 1),
        }
        for r in snap.intervals
    ]
    forecast = [
        {
            "hour": mask(r.timestamp, day),
            "load_mw": round(r.forecast_load_mw, 1),
            "load_issued": mask(r.load_forecast_issued_at, day),
            "wind_mw": None if r.wind_forecast_mw is None else round(r.wind_forecast_mw, 1),
            "solar_mw": None if r.solar_forecast_mw is None else round(r.solar_forecast_mw, 1),
            "net_load_mw": None if r.net_load_forecast_mw is None else round(r.net_load_forecast_mw, 1),
        }
        for r in snap.forecast_today
    ]
    weather = [
        {"hour": mask(r.timestamp, day), "temp_f_by_city": r.temp_forecast_f, "issued": mask(r.temp_forecast_issued_at, day)}
        for r in snap.forecast_today
    ]

    # Similar-day candidates: in-season days before today, as their own 07:00
    # scan saw them, with outcomes that were public by now.
    known_4cp = _official_4cp(load_4cp(), as_of)
    today_f = features[features["day"] == day]
    candidates = []
    for r in features[features["day"] < day].itertuples(index=False):
        key = (r.day.year, r.day.month)
        if key in known_4cp:
            was_4cp: bool | str = known_4cp[key] == r.day
        else:
            was_4cp = "not published yet"
        m = r.month_to_date_peak_mw
        candidates.append(
            {
                "day": f"D{(r.day - day).days:+d}",
                "month": pd.Timestamp(r.day).month_name(),
                "day_type": day_type(r.day),
                "forecast_peak_mw": round(r.forecast_peak_mw, 1),
                "month_to_date_peak_mw": None if pd.isna(m) else round(m, 1),
                "margin_pct": None if pd.isna(m) else round((r.forecast_peak_mw - m) / m * 100, 2),
                "actual_peak_mw": round(r.actual_peak_mw, 1),
                "actual_peak_hour": f"{r.actual_peak_hour:02d}:00",
                "beat_month_peak": bool(pd.isna(m) or r.actual_peak_mw > m),
                "official_4cp": was_4cp,
            }
        )

    rec = result.record
    m = snap.month_to_date_peak_mw
    F = result.features["forecast_peak_mw"]
    return {
        "case_id": case["case_id"],
        "scan": {
            "label": f"D0 {hour:02d}:00",
            "current_hour": hour,
            "month": pd.Timestamp(day).month_name(),
            "day_type": day_type(day),
        },
        # The scan's risk record without its timestamp (the scan is scan.label).
        "risk_record": {
            "peak_probability": round(rec.peak_probability, 4),
            "likely_window": rec.likely_window.model_dump(),
            "top_drivers": rec.top_drivers,
            "baseline_alert": rec.baseline_alert,
        },
        # ScanContext fields except notice_hours, which FakeTools.scan_context()
        # takes from facility.json. Each bench case starts fresh.
        "context": {
            "curtailment_used": {"month_hours": 0.0, "summer_hours": 0.0},
            "earlier_calls_today": [],
            "data_flags": flags,
        },
        "tools": {
            "get_month_peak": {
                "month_to_date_peak_mw": None if m is None else round(m, 1),
                "at": mask(snap.month_to_date_peak_at, day),
                "completed_days_this_month": len({i["hour"].split()[0] for i in intervals}),
            },
            "get_intervals": intervals,
            "get_forecast": forecast,
            "get_weather": weather,
            "get_risk_score": {
                "peak_probability": round(rec.peak_probability, 4),
                "likely_window": rec.likely_window.model_dump(),
                "top_drivers": rec.top_drivers,
                "baseline_alert": rec.baseline_alert,
                "method": result.method,
                "forecast_error_sd_mw": round(calib["sd_mw"], 1),
                "forecast_error_bias_mw": round(calib["bias_mw"], 1),
                "calibrated_on": "a different summer from this one",
                "data_flags": flags,
            },
            "similar_day_candidates": candidates,
            "today": {
                "day_type": day_type(day),
                "forecast_peak_mw": round(F, 1),
                "margin_pct": None if m is None else round((F - m) / m * 100, 2),
            },
        },
        "meta": {
            "day": day.isoformat(),
            "as_of": as_of.isoformat(),
            "calibration": calib,
            "built_from": "data/backtest",
            "builder_version": BUILDER_VERSION,
            "has_forecast_today": not today_f.empty,
        },
    }


def load_cases(path: Path = CASES_PATH) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def load_scenario(case_id: str, directory: Path = SCENARIO_DIR) -> dict:
    return json.loads((directory / f"{case_id}.json").read_text(encoding="utf-8"))


def build_all(
    data_dir: Path = REPO_ROOT / "data" / "backtest",
    out_dir: Path = SCENARIO_DIR,
    hour: int = 7,
    cfg: SenseConfig | None = None,
) -> list[Path]:
    """Rebuild every scenario. Each case is scored with the forecast error measured
    on the OTHER summer, so no case is scored with numbers from its own summer."""
    cfg = cfg or SenseConfig()
    data = SenseData.load(data_dir)
    cases = load_cases()
    years = sorted({date.fromisoformat(c["day"]).year for c in cases})
    seasons = {
        y: [d.date() for d in pd.date_range(f"{y}-06-01", f"{y}-10-01", freq="D", inclusive="left")]
        for y in sorted(set(years) | {2023, 2024})
    }
    features = morning_features(data, [d for ds in seasons.values() for d in ds], cfg, hour)
    calib = {y: calibration(features, y) for y in seasons}
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for case in cases:
        year = date.fromisoformat(case["day"]).year
        other = [y for y in calib if y != year]
        if not other:
            raise ValueError(f"no other summer to calibrate {case['case_id']} on")
        sc = build_scenario(case, data, features, calib[other[0]], cfg, hour)
        path = out_dir / f"{case['case_id']}.json"
        path.write_text(json.dumps(sc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        written.append(path)
    return written


if __name__ == "__main__":  # python -m decide.bench.scenario
    for p in build_all():
        print(p.relative_to(REPO_ROOT), f"{p.stat().st_size:,} bytes")
