"""Step 8 backtest, step 7: the honesty test.

Claim: nothing published after a day's decision scan (07:00 that day) can change
that day's row of ``run_backtest``.

``honesty_check`` tests it per day D. ``poison_after(data, as_of_D)`` poisons every
row known after D's scan (actual load +50,000 MW, forecasts x2, temperatures
+30 F) and adds invented future revisions of rows the scan can see. D's month's
supplied days up to and including D are replayed in date order on the clean and on
the poisoned data, with the same policy, calibration mapping and cfg. Every later
day's poison comes after all of those scans, so a difference in ANY column of ANY
row, or in D's snapshot, is a leak.

Positive controls (``leak_dataset``) add a valid record that the scan's own rules
make visible; the snapshot must change, or the dataset is a coverage gap.
``label_independence_check`` shows that the official 4CP peak table only labels the
calls: scrambling it may change the label-derived columns, nothing else.

What this proves and what it does not: see ``HONESTY_NOTE`` (also in LIMITATIONS).
It does NOT prove independence of decision logic outside the datasets poisoned (the
policy code, cfg and its thresholds, the official peak table); the label check
covers only the official peak table.
Weather forecasts are poisoned by their EFFECTIVE known time, issued_at plus
cfg.weather_publish_lag_hours, so a forecast issued inside the allowance window
(issued_at <= as_of < issued_at + lag) is poisoned too, and a scan that ignored the
allowance would be caught.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

import pandas as pd

from learn.backtest import BACKTEST_COLUMNS, HONESTY_NOTE, Policy, baseline_policy, decision_time, run_backtest
from learn.calibration import Calibration
from learn.outcome import Convention
from sense.config import CT, SenseConfig
from sense.snapshot import build_snapshot, known_at, latest_version
from sense.store import SenseData
from sense.timeutil import as_ct, day_start, in_window, window_intervals

__all__ = [
    "HONESTY_NOTE", "DATASETS", "poison_after", "leak_dataset", "check_records",
    "honesty_check", "label_independence_check", "scramble_fourcp", "differing_cells",
    "snapshot_diff", "LABEL_DERIVED_COLUMNS", "DECISION_PATH_COLUMNS",
]

ACTUAL_POISON_MW = 50_000.0
FORECAST_FACTOR = 2.0
TEMP_POISON_F = 30.0
INVENTED_DELAY = pd.Timedelta(minutes=61)  # invented future rows: stamped as_of + 61 min
LEAK_LEAD = pd.Timedelta(minutes=1)  # a leak is stamped 1 min before it becomes visible
H = pd.Timedelta(hours=1)

FRAMES = ("actual_load", "load_forecast", "wind", "solar", "weather", "load_15min")
DATASETS = (
    "actual_load", "load_forecast", "wind", "solar", "weather_forecast", "weather_observed", "load_15min",
)
"""Coverage entries. Weather is split: forecasts and observations have different visibility rules."""

VALUE_COLUMNS = {
    "actual_load": ("actual_load_mw",),
    "load_forecast": ("forecast_load_mw",),
    "wind": ("actual_mw", "forecast_mw"),
    "solar": ("actual_mw", "forecast_mw"),
    "weather": ("temp_f",),
    "load_15min": ("actual_load_mw",),
}

LABEL_DERIVED_COLUMNS: dict[str, str] = {
    "label": "classify() of the final call against the official peak table",
    "convention_sensitive": "classify() under both readings of the official peak time",
}
"""run_backtest columns derived from the official 4CP peak labels. Moving an official
peak may change these without changing the decision."""

DECISION_PATH_COLUMNS: dict[str, str] = {
    "day": "the replayed day (row identity), an input",
    "as_of": "the decision scan time, decision_time(day, cfg)",
    "scored": "whether score() could score the snapshot",
    "reason": "the unscored error or the cap's reason, from the scan, policy and cap",
    "decision": "the policy's call after the monthly cap",
    "window_start": "the final call's window",
    "window_end": "the final call's window",
    "peak_probability": "the risk score, from the snapshot and the calibration",
    "baseline_alert": "the risk score's baseline rule",
    "forecast_peak_mw": "the snapshot's forecast for the hours ahead",
    "forecast_peak_hour": "the snapshot's forecast for the hours ahead",
    "month_to_date_peak_mw": "the snapshot's published actuals",
    "notice_applied": "the facility notice check, which blocks a curtail starting too soon after the scan",
    "notice_window_start": "the policy's window the notice check blocked",
    "notice_window_end": "the policy's window the notice check blocked",
    "cap_applied": "the cap, which counts final curtail decisions, not labels",
    "events_used_before": "the cap's running count of final curtails",
    "uncapped_window_start": "the policy's window before the cap",
    "uncapped_window_end": "the policy's window before the cap",
    "cap_count_complete": "which days were supplied",
    "calibration_kind": "the cfg or the calibration mapping",
    "calibration_year": "the cfg or the calibration mapping",
    "calibration_source": "the cfg or the calibration mapping",
}
"""run_backtest columns on the decision path: these must never change when only the
official peak table changes. With LABEL_DERIVED_COLUMNS they partition BACKTEST_COLUMNS."""

SNAPSHOT_FIELDS = (
    "intervals", "forecast_today", "load_15min", "month_to_date_peak_mw",
    "month_to_date_peak_at", "known_through", "flags",
)


# ---------------------------------------------------------------- comparison


def _missing(value: Any) -> bool:
    return value is None or (not isinstance(value, (str, list, dict, tuple)) and bool(pd.isna(value)))


def _same(a: Any, b: Any) -> bool:
    if _missing(a) or _missing(b):
        return _missing(a) and _missing(b)
    return bool(a == b)


def differing_cells(clean: pd.DataFrame, other: pd.DataFrame) -> dict[date, list[str]]:
    """{day: [columns]} where ``other`` differs from ``clean``, over EVERY column of
    every row (missing equals missing)."""
    if list(clean.columns) != list(other.columns) or len(clean) != len(other):
        raise ValueError("the two runs must have the same columns and rows")
    out: dict[date, list[str]] = {}
    for (_, a), (_, b) in zip(clean.iterrows(), other.iterrows()):  # rows keyed by the clean run's day
        cols = [c for c in clean.columns if not _same(a[c], b[c])]
        if cols:
            out[a["day"]] = cols
    return out


def snapshot_diff(a, b) -> list[str]:
    """Snapshot fields that differ."""
    return [f for f in SNAPSHOT_FIELDS if getattr(a, f) != getattr(b, f)]


# ---------------------------------------------------------------- record invariants


def check_records(dataset: str, rows: pd.DataFrame) -> None:
    """Refuse records that break the dataset's own invariants."""

    def bad(why: str) -> None:
        raise ValueError(f"invalid {dataset} record: {why}")

    if rows.empty:
        return
    if dataset in ("actual_load", "load_15min", "load_forecast", "wind", "solar"):
        step = pd.Timedelta(minutes=15 if dataset == "load_15min" else 60)
        if ((rows["interval_end"] - rows["interval_start"]) != step).any():
            bad("an interval is not one step long")
        if rows["published_at"].isna().any():
            bad("a record has no publish time")
    if dataset in ("actual_load", "load_15min"):
        if (rows["published_at"] < rows["interval_end"]).any():
            bad("an actual is published before its interval ends")
        if rows["actual_load_mw"].isna().any():
            bad("a record has no value")
    if dataset in ("load_forecast", "wind", "solar"):
        if (rows["interval_start"] < rows["published_at"]).any():
            bad("a forecast covers an hour that began before it was published")
    if dataset == "load_forecast" and rows["forecast_load_mw"].isna().any():
        bad("a record has no value")
    if dataset in ("wind", "solar") and (rows["actual_mw"].notna() & (rows["interval_end"] > rows["published_at"])).any():
        bad("an actual is given for an hour that had not ended when it was published")
    if dataset == "weather_forecast":
        if (rows["kind"] != "forecast").any():
            bad("not a forecast")
        if (rows["issued_at"] >= rows["valid_time"]).any():
            bad("a forecast is issued at or after the hour it forecasts")
    if dataset == "weather_observed":
        if (rows["kind"] != "observed").any():
            bad("not an observation")
        if (rows["issued_at"] < rows["valid_time"]).any():
            bad("an observation is issued before its hour")


# ---------------------------------------------------------------- record builders


def _month_start(as_of: pd.Timestamp) -> pd.Timestamp:
    return day_start(as_of.date().replace(day=1))


def _hours_ahead(as_of: pd.Timestamp, cfg: SenseConfig, not_before: pd.Timestamp, strict: bool = False) -> pd.DatetimeIndex:
    """Today's in-window hours the scan forecasts, starting at or after ``not_before``."""
    return pd.DatetimeIndex(
        [ts for ts in window_intervals(as_of.date(), cfg, 60)
         if ts + H > as_of and (ts > not_before if strict else ts >= not_before)]
    )


def _actual_revision(known, stamp, as_of, cfg, today_only=False) -> pd.DataFrame:
    """Poisoned re-postings, stamped ``stamp``, of completed in-window intervals the
    scan sees (this month; today only for 15-minute load)."""
    until = min(stamp, as_of)
    start = day_start(as_of.date()) if today_only else _month_start(as_of)
    base = latest_version(known, "actual_load_mw")
    if base.empty:
        return base
    base = base[(base["interval_start"] >= start) & (base["interval_end"] <= until) & in_window(base["interval_start"], cfg)]
    return base.assign(published_at=stamp, actual_load_mw=base["actual_load_mw"] + ACTUAL_POISON_MW)


def _forecast_posting(known, stamp, as_of, cfg, value: str) -> pd.DataFrame:
    """A poisoned posting, stamped ``stamp``, for today's hours ahead that start at or after it."""
    base = latest_version(known, value)
    if base.empty:
        return base
    base = base[base["interval_start"].isin(_hours_ahead(as_of, cfg, stamp))]
    rows = base.assign(published_at=stamp, **{value: base[value] * FORECAST_FACTOR})
    return rows.assign(actual_mw=float("nan")) if "actual_mw" in rows.columns else rows


def _weather_forecast_issue(known, stamp, as_of, cfg) -> pd.DataFrame:
    """Poisoned temperature forecasts issued at ``stamp`` for today's hours ahead after it."""
    w = known[(known["kind"] == "forecast") & known["valid_time"].isin(_hours_ahead(as_of, cfg, stamp, strict=True))]
    w = w.sort_values("issued_at").drop_duplicates(["city", "valid_time"], keep="last")
    return w.assign(issued_at=stamp, temp_f=w["temp_f"] + TEMP_POISON_F)


def _weather_observation_reissue(known, stamp, as_of, cfg) -> pd.DataFrame:
    """Poisoned re-issues, at ``stamp``, of this month's completed in-window observations."""
    until = min(stamp, as_of)
    w = known[
        (known["kind"] == "observed") & (known["valid_time"] >= _month_start(as_of))
        & (known["valid_time"] <= until) & in_window(known["valid_time"], cfg)
    ]
    w = w.sort_values("issued_at").drop_duplicates(["city", "valid_time"], keep="last")
    return w.assign(issued_at=stamp, temp_f=w["temp_f"] + TEMP_POISON_F)


# ---------------------------------------------------------------- poison_after


def known_time(frame: str, df: pd.DataFrame, cfg: SenseConfig) -> pd.Series:
    """When each row became known, from its own stamps and cfg's publish allowance
    (independent of build_snapshot's known_at):
    ERCOT rows: published_at; weather forecasts: issued_at + weather_publish_lag_hours
    (their effective known time); weather observations: the later of issued_at and
    valid_time."""
    if frame != "weather":
        return df["published_at"]
    lag = pd.Timedelta(hours=cfg.weather_publish_lag_hours)
    effective = df["issued_at"] + lag
    late_obs = (df["kind"] == "observed") & (df["valid_time"] > df["issued_at"])
    out = df["issued_at"].where(~late_obs, df["valid_time"])
    return out.where(df["kind"] != "forecast", effective)


def _poisoned(col: str, s: pd.Series) -> pd.Series:
    if col == "temp_f":
        return s + TEMP_POISON_F
    if col.startswith("forecast"):
        return s * FORECAST_FACTOR
    return s + ACTUAL_POISON_MW


@dataclass(frozen=True)
class Poisoned:
    data: SenseData
    poisoned_rows: int  # existing rows poisoned plus invented future rows


def poison_after(data: SenseData, as_of, cfg: SenseConfig) -> Poisoned:
    """A copy of ``data`` in which every row known after ``as_of`` is poisoned, plus
    invented future revisions (stamped as_of + 61 min) of rows the scan can see, and
    a temperature forecast issued 1 min before as_of (inside the publish allowance,
    so known only at as_of + lag - 1 min). Known time is ``known_time`` (weather
    forecasts by their effective time). Rows known at or before ``as_of`` are
    untouched; ``data`` is not modified."""
    as_of = as_ct(as_of)
    known = known_at(data, as_of, cfg)
    stamp = as_of + INVENTED_DELAY
    frames: dict[str, pd.DataFrame | None] = {}
    count = 0
    for name in FRAMES:
        df = getattr(data, name)
        if df is None:
            frames[name] = None
            continue
        out = df.copy()
        after = (known_time(name, df, cfg) > as_of).to_numpy()
        for col in VALUE_COLUMNS[name]:
            out.loc[after, col] = _poisoned(col, df.loc[after, col]).to_numpy()
        seen = getattr(known, name)
        if name == "actual_load":
            parts = [("actual_load", _actual_revision(seen, stamp, as_of, cfg))]
        elif name == "load_15min":
            parts = [("load_15min", _actual_revision(seen, stamp, as_of, cfg, today_only=True))]
        elif name == "load_forecast":
            parts = [(name, _forecast_posting(seen, stamp, as_of, cfg, "forecast_load_mw"))]
        elif name in ("wind", "solar"):
            parts = [(name, _forecast_posting(seen, stamp, as_of, cfg, "forecast_mw"))]
        else:
            parts = [
                ("weather_forecast", _weather_forecast_issue(seen, stamp, as_of, cfg)),
                # issued inside the allowance window: valid, but effectively known after as_of
                ("weather_forecast", _weather_forecast_issue(seen, as_of - LEAK_LEAD, as_of, cfg)),
                ("weather_observed", _weather_observation_reissue(seen, stamp, as_of, cfg)),
            ]
        invented = [rows for _, rows in parts if not rows.empty]
        for ds, rows in parts:
            check_records(ds, rows)
        count += int(after.sum()) + sum(len(r) for r in invented)
        frames[name] = pd.concat([out, *invented], ignore_index=True) if invented else out
    return Poisoned(SenseData(**frames), count)


# ---------------------------------------------------------------- leak controls


@dataclass(frozen=True)
class Leak:
    dataset: str
    data: SenseData | None  # None when no valid, visible leak can be built
    reason: str | None


def leak_dataset(data: SenseData, as_of, dataset: str, cfg: SenseConfig) -> Leak:
    """``data`` plus a valid, visible, poisoned record set for one dataset: re-postings
    stamped just before they become visible under build_snapshot's own rules."""
    if dataset not in DATASETS:
        raise ValueError(f"unknown dataset {dataset!r}")
    as_of = as_ct(as_of)
    frame = "weather" if dataset.startswith("weather") else dataset
    df = getattr(data, frame)
    if df is None or df.empty:
        return Leak(dataset, None, "dataset not in the data" + (" (live mode only)" if dataset == "load_15min" else ""))
    known = getattr(known_at(data, as_of, cfg), frame)
    lead = as_of - LEAK_LEAD
    if dataset == "actual_load":
        rows, why = _actual_revision(known, lead, as_of, cfg), "no completed in-window hour this month before the scan"
    elif dataset == "load_15min":
        rows, why = _actual_revision(known, lead, as_of, cfg, today_only=True), "no completed 15-minute interval today before the scan"
    elif dataset == "load_forecast":
        rows, why = _forecast_posting(known, lead, as_of, cfg, "forecast_load_mw"), "no load forecast known for the hours ahead"
    elif dataset in ("wind", "solar"):
        rows, why = _forecast_posting(known, lead, as_of, cfg, "forecast_mw"), f"no {dataset} forecast known for the hours ahead"
    elif dataset == "weather_forecast":
        issued = as_of - pd.Timedelta(hours=cfg.weather_publish_lag_hours) - LEAK_LEAD
        rows, why = _weather_forecast_issue(known, issued, as_of, cfg), "no temperature forecast known for the hours ahead"
    else:
        rows, why = _weather_observation_reissue(known, lead, as_of, cfg), "no completed in-window hour this month before the scan"
    if rows.empty:
        return Leak(dataset, None, f"leak not constructible: {why}")
    check_records(dataset, rows)
    leaked = replace(data, **{frame: pd.concat([df, rows], ignore_index=True)})
    if len(getattr(known_at(leaked, as_of, cfg), frame)) != len(known) + len(rows):
        return Leak(dataset, None, "leak not constructible: build_snapshot's rules would not keep it")
    return Leak(dataset, leaked, None)


# ---------------------------------------------------------------- honesty_check


@dataclass
class HonestyReport:
    days: pd.DataFrame
    coverage: pd.DataFrame
    coverage_complete: bool
    status: str
    summary: str


def _present(data: SenseData, dataset: str) -> bool:
    if dataset.startswith("weather"):
        kind = "forecast" if dataset == "weather_forecast" else "observed"
        return bool((data.weather["kind"] == kind).any())
    df = getattr(data, dataset)
    return df is not None and not df.empty


def honesty_check(
    data: SenseData,
    fourcp: pd.DataFrame,
    days: Iterable[date],
    cfg: SenseConfig,
    *,
    test_days: Iterable[date] | None = None,
    policy: Policy = baseline_policy,
    calibrations: Mapping[int, Calibration] | None = None,
    decision_hour: int | None = None,
    convention: Convention = "end",
) -> HonestyReport:
    """The honesty test on ``test_days`` (default: every supplied day).

    Each tested day D is replayed with the supplied days of its month up to D, in
    date order, so the cap history is the same in the clean and poisoned runs. The
    SAME calibration mapping (built once, from clean data) goes to every run; nothing
    recalibrates. Three separate results: per day, per dataset coverage, run status.
    """
    days = list(days)
    tested = sorted(days if test_days is None else test_days)
    if not set(tested) <= set(days):
        raise ValueError("test_days must be among the supplied days")
    run = dict(decision_hour=decision_hour, convention=convention, policy=policy, calibrations=calibrations)
    day_rows, leaks = [], []
    for day in tested:
        as_of = decision_time(day, cfg, decision_hour)
        prefix = sorted(d for d in days if (d.year, d.month) == (day.year, day.month) and d <= day)
        poisoned = poison_after(data, as_of, cfg)
        cells = differing_cells(
            run_backtest(data, fourcp, prefix, cfg, **run), run_backtest(poisoned.data, fourcp, prefix, cfg, **run)
        )
        clean_snap = build_snapshot(as_of, data, cfg)
        snap_fields = snapshot_diff(clean_snap, build_snapshot(as_of, poisoned.data, cfg))
        clean_day = None
        leak_changed: dict[str, list[str]] = {}
        for ds in DATASETS:
            leak = leak_dataset(data, as_of, ds, cfg)
            entry = {"dataset": ds, "read_by_scan": _present(data, ds), "constructible": leak.data is not None,
                     "reason": leak.reason, "snapshot_changed": False, "row_columns": []}
            if leak.data is not None:
                entry["snapshot_changed"] = bool(snapshot_diff(clean_snap, build_snapshot(as_of, leak.data, cfg)))
                if not entry["snapshot_changed"]:
                    entry["reason"] = "control ineffective: the leak changed nothing the snapshot keeps"
                else:  # information only: which output columns this leak reaches, day alone
                    clean_day = clean_day if clean_day is not None else run_backtest(data, fourcp, [day], cfg, **run)
                    leaked_day = run_backtest(leak.data, fourcp, [day], cfg, **run)
                    entry["row_columns"] = differing_cells(clean_day, leaked_day).get(day, [])
                    if entry["row_columns"]:
                        leak_changed[ds] = entry["row_columns"]
            leaks.append(entry)
        day_rows.append({
            "day": day,
            "as_of": as_of,
            "poisoned_rows": poisoned.poisoned_rows,
            "snapshot_unchanged": not snap_fields,
            "snapshot_differing_fields": snap_fields,
            "row_unchanged": not cells,
            "earlier_rows_unchanged": not any(d != day for d in cells),
            "differing_columns": {d.isoformat(): cols for d, cols in cells.items()},
            "row_leak_changed": leak_changed,
        })
    per_day = pd.DataFrame(day_rows)
    coverage = _coverage(leaks)
    unproven = [r["dataset"] for _, r in coverage.iterrows() if not r["status"].startswith("proven")]
    complete = not unproven
    failed = per_day[~(per_day["row_unchanged"] & per_day["snapshot_unchanged"])]
    if not failed.empty:
        status = "fail"
    else:
        status = "pass: coverage complete" if complete else f"pass: coverage incomplete (unproven: {', '.join(unproven)})"
    n = len(per_day)
    summary = (
        f"row unchanged on {int(per_day['row_unchanged'].sum())} of {n} days; "
        f"snapshot unchanged on {int(per_day['snapshot_unchanged'].sum())} of {n} days; "
        f"{len(DATASETS) - len(unproven)} of {len(DATASETS)} datasets proven; "
        f"unproven: {', '.join(unproven) or 'none'}"
    )
    if not failed.empty:
        where = "; ".join(
            f"{r['day']}: rows {r['differing_columns'] or '-'} snapshot {r['snapshot_differing_fields'] or '-'}"
            for _, r in failed.iterrows()
        )
        summary += f"; FAIL on {where}"
    return HonestyReport(per_day, coverage, complete, status, summary)


def _coverage(leaks: list[dict]) -> pd.DataFrame:
    rows = []
    for ds in DATASETS:
        es = [e for e in leaks if e["dataset"] == ds]
        read = any(e["read_by_scan"] for e in es)
        constructible = any(e["constructible"] for e in es)
        changed = any(e["snapshot_changed"] for e in es)
        reach = sorted({c for e in es for c in e["row_columns"]})
        reasons = sorted({e["reason"] for e in es if e["reason"]})
        if not read:
            status = f"unproven: {reasons[0] if reasons else 'dataset not in the data'}"
        elif not constructible:
            status = f"unproven: {'; '.join(reasons)}"
        elif not changed:
            status = f"unproven: {'; '.join(r for r in reasons if r.startswith('control ineffective'))}"
        else:
            status = "proven" if reach else "proven at snapshot level only"
        rows.append({
            "dataset": ds, "read_by_scan": read, "leak_constructible": constructible,
            "snapshot_changed": changed,
            "row_level_reach": ", ".join(reach) if reach else ("snapshot level only" if changed else ""),
            "status": status,
        })
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- official 4CP labels


@dataclass(frozen=True)
class LabelIndependence:
    status: str  # "pass", "fail" or "ineffective"
    label_changed_days: list[date]
    decision_columns_changed: dict[date, list[str]]
    detail: str


def scramble_fourcp(fourcp: pd.DataFrame, days: Iterable[date]) -> pd.DataFrame:
    """Same table shape; each month's official peak moved to a different supplied day
    of that month, at the same clock time. A month with no other supplied day keeps it."""
    by_month: dict[tuple[int, int], list[date]] = {}
    for d in days:
        by_month.setdefault((d.year, d.month), []).append(d)
    out = fourcp.copy()
    for i, row in out.iterrows():
        published = pd.Timestamp(row["interval_time_published"]).tz_convert(CT)
        others = sorted(d for d in by_month.get((int(row["year"]), int(row["month"])), []) if d != published.date())
        if others:
            target = others[0]
            out.at[i, "interval_time_published"] = pd.Timestamp(
                target.year, target.month, target.day, published.hour, published.minute
            ).tz_localize(CT)
    return out


def label_independence_check(
    data: SenseData,
    fourcp: pd.DataFrame,
    days: Iterable[date],
    cfg: SenseConfig,
    calibrations: Mapping[int, Calibration] | None = None,
    *,
    policy: Policy = baseline_policy,
    decision_hour: int | None = None,
    convention: Convention = "end",
) -> LabelIndependence:
    """Run with the real and a scrambled official peak table. Only the
    LABEL_DERIVED_COLUMNS may differ; every DECISION_PATH_COLUMNS column is compared,
    and the labels must change somewhere (else the check is ineffective). A column
    in neither group is refused, so a new column must be classified first. Covers
    only the official peak table."""
    days = list(days)
    run = dict(decision_hour=decision_hour, convention=convention, policy=policy, calibrations=calibrations)
    real = run_backtest(data, fourcp, days, cfg, **run)
    unclassified = [c for c in real.columns if c not in LABEL_DERIVED_COLUMNS and c not in DECISION_PATH_COLUMNS]
    if unclassified:
        raise ValueError(f"unclassified backtest column(s): {', '.join(unclassified)}")
    scrambled = run_backtest(data, scramble_fourcp(fourcp, days), days, cfg, **run)
    cells = differing_cells(real, scrambled)
    decision = {d: [c for c in cols if c in DECISION_PATH_COLUMNS] for d, cols in cells.items()}
    decision = {d: cols for d, cols in decision.items() if cols}
    labels = sorted(d for d, cols in cells.items() if "label" in cols)
    if decision:
        where = "; ".join(f"{d}: {', '.join(c)}" for d, c in decision.items())
        return LabelIndependence("fail", labels, decision, f"the decision path reads the official peak table ({where})")
    if not labels:
        return LabelIndependence("ineffective", labels, decision, "the scrambled table changed no label")
    return LabelIndependence("pass", labels, decision, f"labels changed on {len(labels)} day(s); nothing else changed")
