"""Baseline A next to Baseline B, from two finished run folders.

Reads each folder's backtest.csv, peak_outcomes.csv, scorecard.csv and run.json.
It replays nothing and builds no calibration, so it takes about a second. It
writes two files into ``--out``:

- ab_peaks.csv: one row per official peak, with A's and B's status, decision,
  window and label.
- ab_comparison.csv: one row per month, per summer and for the total, with A's
  and B's curtail days (each final curtail uses one cap day), capped days,
  false-alarm days, hits, hours and net dollars at the base cost and each
  sensitivity cost, plus cap_days_saved (A's curtail days minus B's) and how many
  of A's capped peaks are not capped in B.

Refuses two runs that differ in summers, days, convention, calibration or
facility, and a run whose per-day dollars disagree with its own scorecard.csv.

    .venv/bin/python -m learn.compare learn/runs/baseline-2023-2024 learn/runs/baseline-b-2023-2024
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

from learn.scorecard import day_dollars, net_at
from learn.totals import _true
from sense.config import REPO_ROOT

DEFAULT_OUT = REPO_ROOT / "learn" / "runs" / "ab-2023-2024"
SAME = ("summers", "days", "convention", "calibration", "max_curtail_days_per_month")
STATS = ("curtail_days", "capped_days", "false_alarm_days", "hits", "hits_convention_sensitive", "hours_curtailed")
SCORECARD_CHECKED = ("curtail_days", "false_alarm_days", "hits", "hits_convention_sensitive", "hours_curtailed")


def _window(start, end) -> str | None:
    return None if pd.isna(start) else f"{int(start)}-{int(end)}"


def load_run(folder) -> dict:
    folder = Path(folder)
    meta = json.loads((folder / "run.json").read_text())
    if meta.get("status") != "complete":
        raise ValueError(f"{folder} is not a complete run")
    bt = pd.read_csv(folder / "backtest.csv")
    bt["day"] = pd.to_datetime(bt["day"]).dt.date
    return {"folder": folder, "meta": meta, "bt": bt,
            "peaks": pd.read_csv(folder / "peak_outcomes.csv"), "card": pd.read_csv(folder / "scorecard.csv")}


def _check_comparable(a: dict, b: dict) -> None:
    for key in SAME:
        if a["meta"].get(key) != b["meta"].get(key):
            raise ValueError(f"the runs differ in {key!r}; compare only runs of the same days and setup")
    da, db = a["meta"]["dollars"], b["meta"]["dollars"]
    for key in ("assumptions", "sensitivity_cost_per_mwh"):
        if da[key] != db[key]:
            raise ValueError(f"the runs differ in the facility's {key}")
    if da["facility"].get("sha256") != db["facility"].get("sha256"):
        raise ValueError("the runs were priced with different facility files")


def _priced(run: dict) -> tuple[pd.DataFrame, list[str]]:
    """backtest.csv with net dollars at the base cost and each sensitivity cost, from
    run.json's recorded facility (the numbers that priced its scorecard.csv)."""
    d = run["meta"]["dollars"]
    base = d["assumptions"]
    costs = [float(base["curtail_cost_per_mwh"]), *map(float, d["sensitivity_cost_per_mwh"])]
    bt = run["bt"].copy()
    names = ["net_dollars", *(net_at(c) for c in costs[1:])]
    for name, cost in zip(names, costs):
        priced = day_dollars(bt, {**base, "curtail_cost_per_mwh": cost})
        bt[name] = priced["net_dollars"]
    bt["convention_sensitive_hit"] = priced["convention_sensitive_hit"]
    bt["month"] = [f"{d:%Y-%m}" for d in bt["day"]]
    bt["summer"] = [f"{d.year} summer" for d in bt["day"]]
    return bt, names


def _stats(part: pd.DataFrame, money: list[str]) -> dict:
    curtail = part["decision"] == "curtail"
    out = {
        "curtail_days": int(curtail.sum()),
        "capped_days": int(part["cap_applied"].map(_true).sum()),
        "false_alarm_days": int((part["label"] == "false_alarm").sum()),
        "hits": int((part["label"] == "hit").sum()),
        "hits_convention_sensitive": int(part["convention_sensitive_hit"].sum()),
        "hours_curtailed": int((part["window_end"] - part["window_start"])[curtail].sum()),
    }
    out.update({m: round(float(part[m].sum()), 2) for m in money})
    return out


def _check_scorecard(run: dict, by_period: dict[str, dict], money: list[str]) -> None:
    card = run["card"][run["card"]["row"] == "run"].set_index("period")
    missing = [c for c in (*SCORECARD_CHECKED, *money) if c not in card.columns]
    if missing:
        raise ValueError(f"{run['folder']}/scorecard.csv lacks {', '.join(missing)}; rerun learn.run for that folder")
    for period, s in by_period.items():
        for col in (*SCORECARD_CHECKED, *money):
            if float(card.loc[period, col]) != float(s[col]):
                raise ValueError(f"{run['folder']}: {period} {col} is {s[col]} from backtest.csv but "
                                 f"{card.loc[period, col]} in scorecard.csv")


def peak_table(a: dict, b: dict) -> pd.DataFrame:
    cols = ["day", "status", "decision", "window_start", "window_end", "label", "reason"]
    pa, pb = a["peaks"][cols], b["peaks"][cols]
    if list(pa["day"]) != list(pb["day"]):
        raise ValueError("the runs list different official peaks")
    rows = []
    for ra, rb in zip(pa.to_dict("records"), pb.to_dict("records")):
        rows.append({
            "day": ra["day"],
            "A_status": ra["status"], "A_decision": ra["decision"],
            "A_window": _window(ra["window_start"], ra["window_end"]), "A_label": ra["label"],
            "B_status": rb["status"], "B_decision": rb["decision"],
            "B_window": _window(rb["window_start"], rb["window_end"]), "B_label": rb["label"],
            "B_reason": None if pd.isna(rb["reason"]) else rb["reason"],
            "changed": (ra["status"], ra["label"]) != (rb["status"], rb["label"]),
        })
    return pd.DataFrame(rows)


def comparison_table(a: dict, b: dict, peaks: pd.DataFrame) -> pd.DataFrame:
    (ta, money), (tb, _) = _priced(a), _priced(b)
    levels = [("month", sorted(set(ta["month"]))), ("summer", sorted(set(ta["summer"]))), ("total", ["total"])]

    def part(t, level, period):
        return t if level == "total" else t[t[level] == period]

    capped_a = peaks[peaks["A_status"] == "capped"]
    capped_a = capped_a.assign(month=capped_a["day"].astype(str).str[:7],
                               summer=capped_a["day"].astype(str).str[:4] + " summer")
    rows, per = [], {"A": {}, "B": {}}
    for level, periods in levels:
        for period in periods:
            sa, sb = _stats(part(ta, level, period), money), _stats(part(tb, level, period), money)
            if level != "month":
                per["A"][period], per["B"][period] = sa, sb
            in_period = capped_a if level == "total" else capped_a[capped_a[level] == period]
            row = {"level": level, "period": period}
            for k in (*STATS, *money):
                row[f"A_{k}"], row[f"B_{k}"] = sa[k], sb[k]
            row["cap_days_saved"] = sa["curtail_days"] - sb["curtail_days"]
            row["A_capped_peaks"] = len(in_period)
            row["A_capped_peaks_not_capped_in_B"] = int((in_period["B_status"] != "capped").sum())
            rows.append(row)
    _check_scorecard(a, per["A"], money)
    _check_scorecard(b, per["B"], money)
    return pd.DataFrame(rows)


def compare_runs(a_dir, b_dir) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(ab_peaks, ab_comparison) for run folders A and B."""
    a, b = load_run(a_dir), load_run(b_dir)
    _check_comparable(a, b)
    peaks = peak_table(a, b)
    return peaks, comparison_table(a, b, peaks)


def write_comparison(a_dir, b_dir, out) -> tuple[pd.DataFrame, pd.DataFrame]:
    out = Path(out)
    if (out / "run.json").exists():
        raise ValueError(f"{out} is a run folder; write the comparison somewhere else")
    peaks, table = compare_runs(a_dir, b_dir)
    out.mkdir(parents=True, exist_ok=True)
    peaks.to_csv(out / "ab_peaks.csv", index=False, lineterminator="\n")
    table.to_csv(out / "ab_comparison.csv", index=False, lineterminator="\n")
    return peaks, table


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m learn.compare", description=__doc__.split("\n\n")[0])
    p.add_argument("a", help="Baseline A run folder")
    p.add_argument("b", help="Baseline B run folder")
    p.add_argument("--out", default=str(DEFAULT_OUT), help="folder for ab_peaks.csv and ab_comparison.csv")
    args = p.parse_args(argv)
    try:
        peaks, table = write_comparison(args.a, args.b, args.out)
    except (ValueError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(peaks.to_string(index=False))
    print()
    print(table[table["level"] != "month"].T.to_string(header=False))
    print(f"\nwritten to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
