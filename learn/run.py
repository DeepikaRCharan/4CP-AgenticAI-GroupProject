"""Step 8 backtest, step 8: the full baseline run, its files and a terminal report.

    python -m learn.run                                   # data/backtest, summers 2023 and 2024
    python -m learn.run --out learn/runs/my-run --overwrite --with-honesty 4

Every day is scored with the leave-one-summer-out calibration mapping
(learn.calibration), built once and passed unchanged to run_backtest; the legacy
cfg path is refused, and so is any 2025 day or any 2025 row in the data (the
holdout run is a separate, one-time step). No network, no API calls, no keys, no
environment variables. One folder per run: backtest.csv, totals.csv,
scorecard.csv, peak_outcomes.csv, false_alarms.csv, eval_cases.csv and run.json
(written last). The facility (decide/bench/facility.json) is read here and only
here, and passed to learn.scorecard; run.json records its sha256.

The folder is built in a sibling ``.<name>.writing`` and swapped in at the end: an
earlier run is first renamed to ``.<name>.previous``, the new run renamed into
place, and only then the earlier run removed. If the swap fails the earlier run is
put back. Leftover ``.writing`` or ``.previous`` folders are never deleted
automatically; a run is refused until they are inspected.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import platform
import shlex
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd
import pydantic

from decide.bench.tools import FACILITY_PATH, cost_sensitivity_facilities, load_facility
from learn.backtest import (
    DOLLAR_NOTE, LIMITATIONS, MAX_CURTAIL_DAYS_PER_MONTH, Policy, _peaks_by_month, baseline_b_policy, baseline_policy,
    run_backtest,
)
from learn.calibration import HOLDOUT_FIRST_YEAR, Calibration, check_calibration, leave_one_summer_out_calibrations, refuse_holdout_rows
from learn.outcome import Convention
from learn.reconcile import classify
from learn.scorecard import FACILITY_FIELDS, check_facility, incomplete_warnings, perfect_foresight, scorecard
from learn.totals import _missing, _peak_days, _true, summarize
from schemas.window import TimeWindow
from sense.config import REPO_ROOT, SenseConfig
from sense.fourcp import load_4cp
from sense.schedule import scan_times
from sense.store import SenseData

RUN_KIND = "learn-backtest-run"
SCHEMA = 1
OUTPUT_FILES = ("backtest.csv", "totals.csv", "scorecard.csv", "peak_outcomes.csv", "false_alarms.csv", "eval_cases.csv")
RUN_JSON = "run.json"
MARKER = "run.incomplete"
KNOWN_FILES = (*OUTPUT_FILES, RUN_JSON, MARKER)
DEFAULT_DATA = REPO_ROOT / "data" / "backtest"
DEFAULT_OUT = REPO_ROOT / "learn" / "runs" / "baseline-2023-2024"
DEFAULT_OUT_B = REPO_ROOT / "learn" / "runs" / "baseline-b-2023-2024"
DAY1_CHOICES = {"run": (baseline_policy, DEFAULT_OUT), "skip": (baseline_b_policy, DEFAULT_OUT_B)}
"""--day1: "run" is Baseline A (the default), "skip" is Baseline B (no action on day 1)."""
DEFAULT_SUMMERS = (2023, 2024)
EVAL_CASES = REPO_ROOT / "learn" / "eval_cases.csv"
COST = "no API calls, $0"

PEAK_STATUSES = ("hit", "unscored_peak", "notice_blocked", "capped", "curtail_wrong_window", "not_curtailed")
"""One status per official peak day supplied, in this precedence. All but "hit" are misses."""
MISS_STATUSES = PEAK_STATUSES[1:]

PEAK_COLUMNS = [
    "day", "status", "decision", "window_start", "window_end", "label", "convention_sensitive",
    "peak_probability", "baseline_alert", "forecast_peak_mw", "forecast_peak_hour", "month_to_date_peak_mw",
    "notice_applied", "notice_window_start", "notice_window_end",
    "cap_applied", "uncapped_window_start", "uncapped_window_end", "blocked_window_would_hit",
    "calibration_source", "reason",
]
FALSE_ALARM_COLUMNS = [
    "day", "decision", "window_start", "window_end", "peak_probability", "forecast_peak_mw",
    "forecast_peak_hour", "month_to_date_peak_mw", "calibration_source",
]
EVAL_COLUMNS = [
    "case_id", "day", "type", "expected_decision", "decision", "window_start", "window_end",
    "required_hours", "window_ok", "agree", "label", "note",
]


class RunRefused(ValueError):
    """The run was refused before anything ran; the message says why."""


class SwapError(RuntimeError):
    """The final swap failed. ``state`` is "restored" (the output folder is exactly as
    before; the new run is left in the temp folder) or "rollback_failed" (nothing was
    deleted; the message names the backup and temp folders)."""

    def __init__(self, state: str, message: str):
        super().__init__(message)
        self.state = state


# ---------------------------------------------------------------- inputs


def season_days(summers: Iterable[int], cfg: SenseConfig) -> list[date]:
    """Every in-season day of ``summers`` (the days scan_times gives scans for)."""
    out = []
    for year in sorted(set(summers)):
        for ts in pd.date_range(f"{year}-01-01", f"{year}-12-31", freq="D"):
            if scan_times(ts.date(), cfg):
                out.append(ts.date())
    return out


def check_inputs(data: SenseData, days: list[date], calibrations: Mapping[int, Calibration] | None) -> list[int]:
    """Refuse a run without a leave-one-summer-out mapping, with a 2025 day, with any
    2025 row in the data, or with a calibration measured outside the evaluated
    summers. Returns the evaluated summers."""
    if calibrations is None:
        raise RunRefused("a leave-one-summer-out calibration mapping is required; this run never uses the legacy cfg path")
    late = sorted(d for d in days if d.year >= HOLDOUT_FIRST_YEAR)
    if late:
        raise RunRefused(f"{late[0]} is in the {late[0].year} holdout; the holdout run is a separate, one-time step")
    try:
        refuse_holdout_rows(data)
    except ValueError as exc:
        raise RunRefused(f"the data holds holdout rows: {exc}") from None
    summers = sorted({d.year for d in days})
    for year in summers:
        try:
            cal = check_calibration(calibrations.get(year), year)
        except ValueError as exc:
            raise RunRefused(str(exc)) from None
        outside = sorted(set(cal.years) - set(summers))
        if outside:
            raise RunRefused(
                f"the calibration for summer {year} was measured on {outside}, outside the evaluated summers {summers}"
            )
    return summers


def check_provenance(provenance: Mapping[str, Mapping], summers: Iterable[int]) -> None:
    """Every summer, first_day and last_day in run.json's calibration provenance lies
    in the evaluated summers."""
    allowed = set(summers)
    for key, p in provenance.items():
        years = set(p["summers"]) | {date.fromisoformat(p["first_day"]).year, date.fromisoformat(p["last_day"]).year}
        if not years <= allowed:
            raise RunRefused(f"calibration provenance for summer {key} lies outside {sorted(allowed)}: {sorted(years)}")


def check_manifest(data_dir: Path) -> dict | None:
    """Verify data_dir/MANIFEST.csv (bytes and sha256 of each listed file), if there is one."""
    manifest = data_dir / "MANIFEST.csv"
    if not manifest.is_file():
        return None
    with manifest.open(newline="") as f:
        rows = list(csv.DictReader(f))
    bad = []
    for r in rows:
        p = data_dir / r["path"]
        raw = p.read_bytes() if p.is_file() else b""
        if len(raw) != int(r["bytes"]) or hashlib.sha256(raw).hexdigest() != r["sha256"]:
            bad.append(r["path"])
    if bad:
        raise RunRefused(f"{len(bad)} file(s) differ from MANIFEST.csv, first: {bad[0]}")
    return {"file": "MANIFEST.csv", "files_checked": len(rows), "mismatches": 0}


# ---------------------------------------------------------------- outcomes


def peak_status(rec: Mapping) -> str:
    """The single status of one official peak day, in PEAK_STATUSES precedence."""
    if rec["label"] == "hit":
        return "hit"
    if not _true(rec["scored"]):
        return "unscored_peak"
    if _true(rec["notice_applied"]):
        return "notice_blocked"
    if _true(rec["cap_applied"]):
        return "capped"
    if rec["decision"] == "curtail":
        if rec["label"] != "miss":
            raise ValueError(f"{rec['day']}: a curtail on the peak day is labelled {rec['label']!r}")
        return "curtail_wrong_window"
    return "not_curtailed"


def peak_outcomes(df: pd.DataFrame, fourcp: pd.DataFrame, cfg: SenseConfig, convention: Convention) -> pd.DataFrame:
    """One row per official peak day among the days in ``df``, with its single status.
    A notice-blocked or capped peak also says whether the blocked window would have
    covered the peak (learn.reconcile.classify, same convention)."""
    if df.empty:
        return pd.DataFrame(columns=PEAK_COLUMNS)
    years = sorted({d.year for d in df["day"]})
    peak_days = _peak_days(fourcp, years, cfg)
    published = _peaks_by_month(fourcp)
    rows = []
    for rec in df.to_dict("records"):
        day = rec["day"]
        if peak_days.get((day.year, day.month)) != day:
            continue
        status = peak_status(rec)
        would_hit = None
        cols = {"notice_blocked": ("notice_window_start", "notice_window_end"),
                "capped": ("uncapped_window_start", "uncapped_window_end")}.get(status)
        if cols and not _missing(rec[cols[0]]):
            blocked = TimeWindow(start_hour=int(rec[cols[0]]), end_hour=int(rec[cols[1]]))
            would_hit = classify("curtail", blocked, day, published[(day.year, day.month)], convention).label == "hit"
        rows.append({**{c: rec.get(c) for c in PEAK_COLUMNS if c in rec}, "day": day, "status": status,
                     "blocked_window_would_hit": would_hit})
    return pd.DataFrame(rows, columns=PEAK_COLUMNS)


def false_alarms(df: pd.DataFrame) -> pd.DataFrame:
    """Curtails on days that are not the month's official peak (label false_alarm)."""
    sel = df[df["label"] == "false_alarm"] if not df.empty else df
    return sel[FALSE_ALARM_COLUMNS].reset_index(drop=True) if not sel.empty else pd.DataFrame(columns=FALSE_ALARM_COLUMNS)


def required_hours(case: Mapping) -> list[int]:
    """Hours a curtail window must cover for an eval case: must_include_hour_end, plus
    must_include_hour_start when hour_depends_on_convention is true. None for no_action."""
    if case["expected_decision"] != "curtail":
        return []
    hours = {int(case["must_include_hour_end"])}
    if str(case.get("hour_depends_on_convention", "")).strip().lower() == "true":
        hours.add(int(case["must_include_hour_start"]))
    return sorted(hours)


def _covers(rec: Mapping, hours: list[int]) -> bool:
    if _missing(rec["window_start"]) or _missing(rec["window_end"]):
        return False
    start, end = int(rec["window_start"]), int(rec["window_end"])
    return all(start <= h < end for h in hours)


def eval_cases(df: pd.DataFrame, path: Path = EVAL_CASES) -> pd.DataFrame:
    """The evaluation cases against the baseline's calls from this run.
    curtail cases: agree only if the decision is curtail AND the final window covers
    every required hour (window_ok, False for any other decision, as in grade_call).
    no_action cases: no_action or stand_by agrees."""
    with Path(path).open(newline="") as f:
        cases = list(csv.DictReader(f))
    by_day = {rec["day"]: rec for rec in df.to_dict("records")}
    rows = []
    for c in cases:
        day = date.fromisoformat(c["day"])
        hours = required_hours(c)
        rec = by_day.get(day)
        row = {"case_id": c["case_id"], "day": day, "type": c["type"], "expected_decision": c["expected_decision"],
               "decision": None, "window_start": None, "window_end": None,
               "required_hours": ", ".join(map(str, hours)), "window_ok": None, "agree": None, "label": None, "note": ""}
        if rec is None:
            row["note"] = "day not in this run"
        elif not _true(rec["scored"]):
            row.update(agree=False, note=f"unscored: {rec['reason']}")
        else:
            decision = rec["decision"]
            row.update(decision=decision, label=rec["label"], window_start=rec["window_start"], window_end=rec["window_end"])
            if c["expected_decision"] == "curtail":
                ok = decision == "curtail" and _covers(rec, hours)
                row.update(window_ok=ok, agree=ok)
                if decision == "curtail" and not ok:
                    row["note"] = f"window misses required hour(s) {row['required_hours']}"
            else:
                stand_by_ok = decision == "stand_by"
                row.update(agree=decision == "no_action" or stand_by_ok,
                           note="stand_by accepted on a no_action case" if stand_by_ok else "")
        rows.append(row)
    return pd.DataFrame(rows, columns=EVAL_COLUMNS)


# ---------------------------------------------------------------- dollars


def facility_source(path: Path = FACILITY_PATH) -> dict:
    """Where the facility came from: the file, repo-relative, and its sha256."""
    return {"file": _display(path), "sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest()}


def _plain(value):
    """A JSON-ready scalar: None for a missing value, numpy scalars unwrapped."""
    if _missing(value):
        return None
    return value.item() if hasattr(value, "item") else value


def dollars_summary(card: pd.DataFrame, pf: pd.DataFrame, facility: Mapping, sensitivity: Sequence[Mapping],
                    source: dict, warnings: list[str]) -> dict:
    """run.json's "dollars" block: the facility's source and values, the rule, the
    perfect-foresight windows, the scorecard rows and any incomplete-period warning."""
    return {
        "facility": source,
        "assumptions": {k: facility[k] for k in FACILITY_FIELDS},
        "sensitivity_cost_per_mwh": [alt["curtail_cost_per_mwh"] for alt in sensitivity],
        "rules": DOLLAR_NOTE,
        "perfect_foresight_windows": [
            {"day": str(r["day"]),
             "window": None if _missing(r["window_start"]) else f"{int(r['window_start'])}-{int(r['window_end'])}",
             "hours": int(r["hours"])}
            for r in pf.to_dict("records")
        ],
        "scorecard": [{k: _plain(v) for k, v in rec.items()} for rec in card.to_dict("records")],
        "complete": not warnings,
        "warnings": list(warnings),
    }


# ---------------------------------------------------------------- output folder


def _tmp_path(out: Path) -> Path:
    return out.parent / f".{out.name}.writing"


def _prev_path(out: Path) -> Path:
    return out.parent / f".{out.name}.previous"


def check_out_dir(out) -> Path:
    """The absolute output path (symlinks never followed), refused if it or any parent
    is a symlink, if it is the repo root, the home folder, the current folder, data/,
    learn/, a parent of the repo, or inside data/backtest or data/holdout."""
    p = Path(os.path.abspath(out))
    for q in [p, *p.parents]:
        if q.is_symlink():
            raise RunRefused(f"the output path contains a symlink ({q}); symlinks are never followed")
    forbidden = [REPO_ROOT, Path(os.path.abspath(Path.home())), Path(os.path.abspath(os.getcwd())),
                 REPO_ROOT / "data", REPO_ROOT / "learn"]
    if p in forbidden or REPO_ROOT.is_relative_to(p):
        raise RunRefused(f"refusing to write a run into {p}")
    for committed in (REPO_ROOT / "data" / "backtest", REPO_ROOT / "data" / "holdout"):
        if p.is_relative_to(committed):
            raise RunRefused(f"refusing to write a run inside committed data ({committed.relative_to(REPO_ROOT)})")
    if p.exists() and not p.is_dir():
        raise RunRefused(f"{p.name} exists and is not a folder")
    return p


def inspect_folder(p: Path) -> str:
    """'absent', 'empty', 'run' (a recognized complete run) or 'partial' (a recognized
    partial run). Anything else is refused, naming the problem file."""
    if not os.path.lexists(p):
        return "absent"
    entries = sorted(p.iterdir())
    if not entries:
        return "empty"
    for e in entries:
        if e.name not in KNOWN_FILES or e.is_symlink() or not e.is_file():
            raise RunRefused(f"{p.name} holds {e.name!r}, which is not a file a run writes; refusing to touch it")
    names = {e.name for e in entries}
    if RUN_JSON in names:
        meta = _read_json(p / RUN_JSON)
        if meta.get("kind") != RUN_KIND or meta.get("schema") != SCHEMA or meta.get("status") != "complete":
            raise RunRefused(f"{p.name}/run.json is not a recognized {RUN_KIND} (schema {SCHEMA}) run")
        return "run"
    if MARKER in names:
        if _read_json(p / MARKER).get("kind") != RUN_KIND:
            raise RunRefused(f"{p.name}/{MARKER} is not a recognized partial run")
        return "partial"
    raise RunRefused(f"{p.name} holds run files but neither run.json nor {MARKER}; refusing to touch it")


def preflight(out, overwrite: bool) -> tuple[Path, str]:
    """All output-folder checks, run before any data is loaded or calibrated: the path
    rules, an existing run or partial run without --overwrite, unknown files, and
    leftover .<name>.writing or .<name>.previous folders (never deleted here)."""
    p = check_out_dir(out)
    prior = inspect_folder(p)
    if prior in ("run", "partial") and not overwrite:
        kind = "complete" if prior == "run" else "partial"
        raise RunRefused(f"{p.name} already holds a {kind} run; pass --overwrite to replace it")
    for side in (_tmp_path(p), _prev_path(p)):
        if os.path.lexists(side):
            raise RunRefused(
                f"{_display(side)} is left over from an earlier run and may be the only good copy; "
                "inspect it and remove it by hand before running again"
            )
    return p, prior


def _read_json(p: Path) -> dict:
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {}


def _delete_known(p: Path) -> None:
    """Delete ONLY the known run file names inside ``p`` (never a tree)."""
    for name in KNOWN_FILES:
        f = p / name
        if f.is_file() and not f.is_symlink():
            f.unlink()


def _remove_previous(prev: Path) -> None:
    """Remove the earlier run after the new one is in place: known files, then rmdir."""
    _delete_known(prev)
    os.rmdir(prev)


class RunFolder:
    """Writes one run into ``.<name>.writing``, then swaps it in (see ``install``)."""

    def __init__(self, out, overwrite: bool):
        self.out, self.prior = preflight(out, overwrite)
        self.tmp, self.prev = _tmp_path(self.out), _prev_path(self.out)
        self.out.parent.mkdir(parents=True, exist_ok=True)
        self.tmp.mkdir()
        self.hashes: dict[str, str] = {}

    def write(self, name: str, data: bytes) -> None:
        if name not in OUTPUT_FILES:
            raise ValueError(f"{name} is not a run output file")
        (self.tmp / name).write_bytes(data)
        self.hashes[name] = hashlib.sha256(data).hexdigest()

    def write_run_json(self, run_json: dict) -> None:
        part = self.tmp / f"{RUN_JSON}.part"
        part.write_text(json.dumps(run_json, indent=1, sort_keys=True, default=str) + "\n")
        os.replace(part, self.tmp / RUN_JSON)  # run.json appears complete or not at all

    def fail(self, exc: BaseException) -> bool:
        """The compute phase failed. Touches ONLY the temp folder and refuses any other
        path. If --out was absent or empty, the temp folder becomes a recognized
        partial run (returns True; the caller installs it). Otherwise its known files
        are removed and it is rmdir'ed, leaving the earlier run untouched (False)."""
        tmp = Path(os.path.abspath(self.tmp))
        if tmp == self.out or tmp.parent != self.out.parent or tmp.name != f".{self.out.name}.writing":
            raise ValueError(f"fail() only touches the temp folder; refusing {_display(tmp)}")
        for stray in tmp.glob(f"{RUN_JSON}*"):
            if stray.is_file() and not stray.is_symlink():
                stray.unlink()
        if self.prior in ("absent", "empty"):
            marker = {"kind": RUN_KIND, "schema": SCHEMA, "status": "incomplete",
                      "error_type": type(exc).__name__, "message": _clean(str(exc))}
            (tmp / MARKER).write_text(json.dumps(marker, indent=1) + "\n")
            return True
        _delete_known(tmp)
        os.rmdir(tmp)
        return False

    def install(self) -> str:
        """Swap the temp folder in. 1) an existing --out is renamed to .<name>.previous;
        2) the temp folder is renamed to --out; 3) if 2 fails, .previous is renamed
        back (SwapError "restored"); if that fails too, nothing is deleted (SwapError
        "rollback_failed"); 4) only after 2 succeeds, .previous is removed. Returns
        "installed", or "installed_cleanup_failed" if that last removal failed (the new
        run is valid; the leftover .previous blocks future runs until inspected)."""
        had_old = os.path.lexists(self.out)
        if had_old:
            try:
                os.rename(self.out, self.prev)
            except OSError as exc:
                raise SwapError("restored", f"could not move the earlier run aside ({exc}); nothing changed; "
                                            f"the new run is in {_display(self.tmp)}") from exc
        try:
            os.rename(self.tmp, self.out)
        except OSError as exc:
            if had_old:
                try:
                    os.rename(self.prev, self.out)
                except OSError as exc2:
                    raise SwapError("rollback_failed", f"the new run could not be put in place ({exc}) and the earlier "
                                    f"run could not be put back ({exc2}); nothing was deleted: the earlier run is in "
                                    f"{_display(self.prev)} and the new run in {_display(self.tmp)}") from exc2
            raise SwapError("restored", f"the new run could not be put in place ({exc}); the output folder is as "
                                        f"before; the new run is left in {_display(self.tmp)}") from exc
        if had_old:
            try:
                _remove_previous(self.prev)
            except OSError:
                return "installed_cleanup_failed"
        return "installed"


# ---------------------------------------------------------------- the run


@dataclass
class RunResult:
    out_dir: Path
    backtest: pd.DataFrame
    totals: pd.DataFrame
    peaks: pd.DataFrame
    false_alarms: pd.DataFrame
    eval_cases: pd.DataFrame
    run_json: dict
    report: str
    install_state: str  # "installed" or "installed_cleanup_failed"
    previous_path: Path
    scorecard: pd.DataFrame


def _clean(text: str) -> str:
    """Repo paths written relative to the repo, the home folder as ~."""
    return text.replace(str(REPO_ROOT) + os.sep, "").replace(str(REPO_ROOT), ".").replace(str(Path.home()), "~")


def _display(p) -> str:
    p = Path(os.path.abspath(p))
    return p.relative_to(REPO_ROOT).as_posix() if p.is_relative_to(REPO_ROOT) else _clean(str(p))


def _csv(df: pd.DataFrame) -> bytes:
    buf = io.StringIO()
    df.to_csv(buf, index=False, lineterminator="\n")
    return buf.getvalue().encode()


def _git_run(*args: str) -> str | None:
    try:
        return subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def git_state(exclude: Iterable[Path] = ()) -> dict:
    """Commit hash and whether the working tree is dirty, ignoring the run's own
    output folders (``exclude``). Read-only; call it before the temp folder exists."""
    specs = [f":(exclude){Path(os.path.abspath(p)).relative_to(REPO_ROOT).as_posix()}"
             for p in exclude if Path(os.path.abspath(p)).is_relative_to(REPO_ROOT)]
    status = _git_run("status", "--porcelain", "--untracked-files=all", "--", ".", *specs)
    return {"commit": _git_run("rev-parse", "HEAD"), "dirty": None if status is None else bool(status)}


def _replay(data, fourcp, days, cfg, policy, convention, calibrations, log) -> pd.DataFrame:
    """run_backtest one month at a time, for progress. Identical to one run over all
    days: the cap and cap_count_complete only look within a month."""
    months: dict[tuple[int, int], list[date]] = {}
    for d in sorted(days):
        months.setdefault((d.year, d.month), []).append(d)
    parts = []
    for (y, m), month_days in months.items():
        t = time.monotonic()
        parts.append(run_backtest(data, fourcp, month_days, cfg, convention=convention, policy=policy, calibrations=calibrations))
        log(f"  {y}-{m:02d}: {len(month_days)} days replayed in {time.monotonic() - t:.0f} s")
    return pd.concat(parts, ignore_index=True)


def run_full_backtest(
    data: SenseData,
    fourcp: pd.DataFrame,
    days: Iterable[date],
    cfg: SenseConfig,
    calibrations: Mapping[int, Calibration] | None,
    out_dir,
    *,
    policy: Policy = baseline_policy,
    convention: Convention = "end",
    honesty_days: Iterable[date] | None = None,
    overwrite: bool = False,
    eval_cases_path: Path = EVAL_CASES,
    command: str = "learn.run.run_full_backtest",
    data_dir=None,
    manifest: dict | None = None,
    log: Callable[[str], None] = print,
    facility: Mapping | None = None,
    sensitivity: Sequence[Mapping] | None = None,
) -> RunResult:
    """Replay ``days`` with the SAME leave-one-summer-out mapping, write one run
    folder, swap it in, and return the tables and the terminal report.

    ``facility=None`` (the default) reads decide/bench/facility.json and its cost
    sensitivity facilities and records the file's sha256. A facility passed in
    needs its ``sensitivity`` facilities too, and is recorded as passed in."""
    start = time.monotonic()
    days = sorted(days)
    summers = check_inputs(data, days, calibrations)
    if facility is None:
        if sensitivity is not None:
            raise RunRefused("sensitivity facilities were passed without a facility")
        facility, sensitivity, source = load_facility(), cost_sensitivity_facilities(), facility_source()
    elif sensitivity is None:
        raise RunRefused("a facility passed in needs its sensitivity facilities too")
    else:
        source = {"file": None, "sha256": None, "note": "passed in by the caller, not read from facility.json"}
    try:
        for f in (facility, *sensitivity):
            check_facility(f)
    except ValueError as exc:
        raise RunRefused(f"facility refused: {exc}") from None
    out_abs = Path(os.path.abspath(out_dir))
    git = git_state([out_abs, _tmp_path(out_abs), _prev_path(out_abs)])  # before the temp folder exists
    folder = RunFolder(out_dir, overwrite)
    try:  # ---- compute phase: failures go through fail() (temp folder only)
        log(f"replaying {len(days)} days with the leave-one-summer-out mapping")
        bt = _replay(data, fourcp, days, cfg, policy, convention, calibrations, log)
        folder.write("backtest.csv", _csv(bt))
        totals = summarize(bt, fourcp, cfg)
        folder.write("totals.csv", _csv(totals))
        card = scorecard(bt, fourcp, cfg, convention, facility, sensitivity)
        folder.write("scorecard.csv", _csv(card))
        warnings = incomplete_warnings(card)
        dollars = dollars_summary(card, perfect_foresight(fourcp, summers, cfg), facility, sensitivity, source, warnings)
        peaks = peak_outcomes(bt, fourcp, cfg, convention)
        folder.write("peak_outcomes.csv", _csv(peaks))
        alarms = false_alarms(bt)
        folder.write("false_alarms.csv", _csv(alarms))
        cases = eval_cases(bt, eval_cases_path)
        folder.write("eval_cases.csv", _csv(cases))
        honesty = None
        if honesty_days:
            from learn.honesty import honesty_check

            sample = sorted(honesty_days)
            log(f"honesty check on {len(sample)} days")
            h = honesty_check(data, fourcp, days, cfg, test_days=sample, policy=policy,
                              calibrations=calibrations, convention=convention)
            honesty = {"days": [str(d) for d in sample], "status": h.status, "summary": h.summary,
                       "coverage": h.coverage.to_dict("records")}
        provenance = {
            str(y): {"sd_mw": c.sd_mw, "bias_mw": c.bias_mw, "n_days": c.n_days, "summers": list(c.summers),
                     "first_day": c.first_day.isoformat(), "last_day": c.last_day.isoformat(),
                     "kind": "forward" if max(c.years) < y else "retrospective"}
            for y, c in sorted(calibrations.items()) if y in summers
        }
        check_provenance(provenance, summers)
        counts = Counter(peaks["status"])
        unscored = bt[~bt["scored"].astype(bool)]
        run_json = {
            "kind": RUN_KIND, "schema": SCHEMA, "status": "complete",
            "command": _clean(command),
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "git": git,
            "versions": {"python": platform.python_version(), "pandas": pd.__version__, "pydantic": pydantic.VERSION},
            "data_dir": None if data_dir is None else _display(data_dir),
            "manifest": manifest,
            "summers": summers,
            "days": {"count": len(days), "first": str(days[0]), "last": str(days[-1])},
            "convention": convention,
            "max_curtail_days_per_month": MAX_CURTAIL_DAYS_PER_MONTH,
            "policy": getattr(policy, "__name__", type(policy).__name__),
            "calibration": provenance,
            "calibration_kind_counts": dict(Counter(bt["calibration_kind"])),
            "limitations": list(LIMITATIONS),
            "rows": {
                "total": len(bt), "scored": int(bt["scored"].astype(bool).sum()), "unscored": len(unscored),
                "unscored_by_reason": dict(Counter(str(r).split(":")[0] for r in unscored["reason"])),
            },
            "peak_outcomes": {"official_peaks_supplied": len(peaks), **{s: int(counts.get(s, 0)) for s in PEAK_STATUSES}},
            "false_alarm_days": len(alarms),
            "notice_applied_days": int((bt["notice_applied"] == True).sum()),  # noqa: E712
            "cap_applied_days": int(bt["cap_applied"].astype(bool).sum()),
            "convention_sensitive_days": int((bt["convention_sensitive"] == True).sum()),  # noqa: E712
            "dollars": dollars,
            "honesty": honesty,
            "files": dict(sorted(folder.hashes.items())),
            "cost": COST,
            "runtime_seconds": round(time.monotonic() - start, 1),
        }
        folder.write_run_json(run_json)
    except BaseException as exc:
        if folder.fail(exc):  # True: the temp folder is now a partial run
            try:
                folder.install()
                log(f"run failed ({type(exc).__name__}); partial run left in {_display(folder.out)} with {MARKER}")
            except SwapError as swap:
                log(f"run failed ({type(exc).__name__}); the partial run stays in {_display(folder.tmp)}: {swap}")
        raise
    # ---- swap phase: a SwapError propagates unchanged (no fail(), no marker, nothing deleted)
    state = folder.install()
    report = terminal_report(totals, peaks, alarms, cases, bt, card, warnings)
    return RunResult(folder.out, bt, totals, peaks, alarms, cases, run_json, report, state, folder.prev, card)


# ---------------------------------------------------------------- terminal report


def _usd(value) -> str:
    return "" if _missing(value) else f"{value:,.0f}"


def _count(value) -> str:
    return "" if _missing(value) else str(int(value))


def _dollar_lines(card: pd.DataFrame, warnings: Iterable[str]) -> list[str]:
    alts = [c for c in card.columns if c.startswith("net_at_")]
    head = (f"{'period':<13}{'row':<19}{'hits':>5}{'hours':>6}{'avoided':>10}{'cost':>9}{'net':>10}"
            + "".join(f"{'@$' + c[len('net_at_'):]:>10}" for c in alts) + f"{'lost savings':>14}")
    lines = ["", "DOLLARS (net = charges avoided - curtailment cost; lost savings are not subtracted)", "",
             head, "-" * len(head)]
    for _, r in card.iterrows():
        lines.append(
            f"{r['period']:<13}{r['row']:<19}{_count(r['hits']):>5}{_count(r['hours_curtailed']):>6}"
            f"{_usd(r['charges_avoided']):>10}{_usd(r['curtail_cost']):>9}{_usd(r['net_dollars']):>10}"
            + "".join(f"{_usd(r[c]):>10}" for c in alts) + f"{_usd(r['lost_savings']):>14}"
        )
        if r["row"] == "regret":
            lines.append("")
    lines += [f"WARNING: {w}" for w in warnings]
    return lines


def terminal_report(totals: pd.DataFrame, peaks: pd.DataFrame, alarms: pd.DataFrame, cases: pd.DataFrame, bt: pd.DataFrame,
                    card: pd.DataFrame | None = None, warnings: Iterable[str] = ()) -> str:
    lines = ["", "BASELINE BACKTEST (leave-one-summer-out calibration)", ""]
    status_by_month = {(d.year, d.month): s for d, s in zip(peaks["day"], peaks["status"])}
    alarm_months = Counter((d.year, d.month) for d in alarms["day"])
    head = (f"{'period':<13}{'days':>5}{'scored':>7}{'unsc.':>6}  {'official peak':<22}"
            f"{'f.alarms':>9}{'curtail':>8}{'capped':>7}{'hours':>6}")
    lines += [head, "-" * len(head)]
    for _, r in totals.iterrows():
        if r["level"] == "month":
            y, m = int(r["period"][:4]), int(r["period"][5:7])
            peak = status_by_month.get((y, m), "peak day not supplied")
            fa = alarm_months.get((y, m), 0)
        else:
            y = int(r["period"][:4])
            st = Counter(s for (yy, _), s in status_by_month.items() if yy == y)
            peak = f"{st.get('hit', 0)} hit / {sum(st[s] for s in MISS_STATUSES)} missed"
            fa = sum(n for (yy, _), n in alarm_months.items() if yy == y)
        lines.append(
            f"{r['period']:<13}{r['days_supplied']:>5}{r['days_scored']:>7}{r['days_unscored']:>6}  {peak:<22}"
            f"{fa:>9}{r['curtail_days']:>8}{r['capped_days']:>7}{r['hours_curtailed']:>6}"
        )
        if r["level"] == "summer":
            lines.append("")
    misses = peaks[peaks["status"].isin(MISS_STATUSES)]
    lines += ["MISSES (official peak days not hit)", ""]
    if misses.empty:
        lines.append("  none")
    for _, r in misses.iterrows():
        window = "-" if _missing(r["window_start"]) else f"{int(r['window_start'])}-{int(r['window_end'])}"
        p = "-" if _missing(r["peak_probability"]) else f"{r['peak_probability']:.2f}"
        extra = ""
        if r["status"] == "notice_blocked" and not _missing(r["notice_window_start"]):
            would = "have hit" if r["blocked_window_would_hit"] else "not have hit"
            extra = f"; notice blocked window {int(r['notice_window_start'])}-{int(r['notice_window_end'])}, which would {would}"
        if r["status"] == "capped" and not _missing(r["uncapped_window_start"]):
            would = "have hit" if r["blocked_window_would_hit"] else "not have hit"
            extra = f"; blocked window {int(r['uncapped_window_start'])}-{int(r['uncapped_window_end'])} would {would}"
        if r["status"] == "unscored_peak":
            extra = f"; {r['reason']}"
        lines.append(f"  {r['day']}  {r['status']:<21} decision {r['decision'] or '-'}, window {window}, p {p}{extra}")
    lines += ["", "EVALUATION CASES", ""]
    for _, r in cases.iterrows():
        agree = "-" if _missing(r["agree"]) else ("yes" if r["agree"] else "no")
        window = "-" if _missing(r["window_start"]) else f"{int(r['window_start'])}-{int(r['window_end'])}"
        lines.append(
            f"  {r['case_id']}  {r['day']}  {r['type']:<10} expected {r['expected_decision']:<10} "
            f"got {str(r['decision'] or '-'):<10} window {window:<6} hours {r['required_hours'] or '-':<7} "
            f"agree {agree:<4} {r['label'] or ''} {r['note']}".rstrip()
        )
    if card is not None and not card.empty:
        lines += _dollar_lines(card, warnings)
    n_sens = int((bt["convention_sensitive"] == True).sum())  # noqa: E712
    n_notice = int((bt["notice_applied"] == True).sum())  # noqa: E712
    lines += ["", f"notice-blocked days: {n_notice}", f"convention-sensitive days: {n_sens}", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------- command line


def pick_honesty_days(days: list[date], peaks: Iterable[date], n: int) -> list[date]:
    """n sample days spread across the summers: the first in-season day, the first
    official peak day, then evenly spaced days."""
    days = sorted(days)
    chosen = [days[0]] + [d for d in sorted(peaks) if d in set(days)][:1]
    step = max(len(days) // max(n, 1), 1)
    for d in days[::step]:
        if len(chosen) >= n:
            break
        if d not in chosen:
            chosen.append(d)
    return sorted(set(chosen[:n]))


def _path(arg: str) -> Path:
    return Path(os.path.abspath(arg))


def day1_choice(day1: str, out: str | None) -> tuple[Policy, str]:
    """The policy for --day1 and the run folder: --out if given, else that choice's default."""
    policy, default_out = DAY1_CHOICES[day1]
    return policy, str(default_out) if out is None else out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m learn.run", description=__doc__.split("\n\n")[0])
    p.add_argument("--data", default=str(DEFAULT_DATA), help="processed data folder (default: data/backtest)")
    p.add_argument("--summers", type=int, nargs="+", default=list(DEFAULT_SUMMERS), help="exactly two summers (default: 2023 2024)")
    p.add_argument("--out", default=None,
                   help="run folder (default: learn/runs/baseline-2023-2024, or learn/runs/baseline-b-2023-2024 with --day1 skip)")
    p.add_argument("--day1", choices=sorted(DAY1_CHOICES), default="run",
                   help="day 1 of each month: run the baseline rule (Baseline A, default) or skip it with no_action (Baseline B)")
    p.add_argument("--overwrite", action="store_true", help="replace a recognized earlier run in --out")
    p.add_argument("--convention", choices=["end", "start"], default="end", help="reading of ERCOT's 4CP time (default: end)")
    p.add_argument("--with-honesty", type=int, default=0, metavar="N", help="also run the honesty check on N sample days (adds minutes)")
    raw = sys.argv[1:] if argv is None else list(argv)
    args = p.parse_args(raw)
    policy, out = day1_choice(args.day1, args.out)
    started = time.monotonic()
    try:
        cfg = SenseConfig()  # defaults only: no environment variables are read
        summers = sorted(set(args.summers))
        if any(s >= HOLDOUT_FIRST_YEAR for s in summers):
            raise RunRefused("the 2025 holdout is never evaluated here; the holdout run is a separate, one-time step")
        if len(summers) != 2:
            raise RunRefused("leave-one-summer-out needs exactly two summers")
        data_dir = _path(args.data)
        preflight(out, args.overwrite)  # full folder checks BEFORE loading data or calibrating
        manifest = check_manifest(data_dir)
        print(f"loading {_display(data_dir)}")
        data = SenseData.load(data_dir)
        try:
            refuse_holdout_rows(data)
        except ValueError as exc:
            raise RunRefused(f"the data holds holdout rows: {exc}") from None
        days = season_days(summers, cfg)
        print("building the leave-one-summer-out calibration mapping (about 2.5 min)")
        t = time.monotonic()
        try:
            cals = leave_one_summer_out_calibrations(data, cfg, summers)
        except ValueError as exc:
            raise RunRefused(f"calibration refused: {exc}") from None
        print(f"  mapping built in {time.monotonic() - t:.0f} s")
        fourcp = load_4cp()
        honesty_days = None
        if args.with_honesty:
            peak_days = list(_peak_days(fourcp, summers, cfg).values())
            honesty_days = pick_honesty_days(days, peak_days, args.with_honesty)
        result = run_full_backtest(
            data, fourcp, days, cfg, cals, out, policy=policy, convention=args.convention, honesty_days=honesty_days,
            overwrite=args.overwrite, command=" ".join(["python -m learn.run", *map(shlex.quote, raw)]),
            data_dir=data_dir, manifest=manifest,
        )
    except RunRefused as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except SwapError as exc:  # report only: the folders are left exactly as the error describes
        print(f"error: the final swap failed ({exc.state}): {exc}", file=sys.stderr)
        return 3
    print(result.report)
    print(f"run written to {_display(result.out_dir)}; total runtime {time.monotonic() - started:.0f} s")
    if result.install_state == "installed_cleanup_failed":
        print(
            f"WARNING: the new run in {_display(result.out_dir)} is valid and complete, but the earlier run "
            f"could not be removed from {_display(result.previous_path)}. Future runs will be refused until "
            "it is inspected and removed by hand."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
