"""Induced incidents for docs/incident_log.md (INC-101 to INC-104).

Each test breaks one thing on purpose and checks the system notices. Run with
``-s`` to see what the system showed; the log quotes that output.
"""

import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pandas as pd

from sense.config import CT
from sense.risk import score
from sense.snapshot import build_snapshot
from sense.tests.test_snapshot import _poison_future

REPO = Path(__file__).resolve().parents[2]


def test_inc101_ercot_stops_posting_forecasts(july, cfg):
    as_of = pd.Timestamp("2025-07-15 12:00", tz=CT)
    cutoff = as_of - pd.Timedelta(hours=5)
    stalled = replace(
        july,
        load_forecast=july.load_forecast[july.load_forecast["published_at"] <= cutoff],
        wind=july.wind[july.wind["published_at"] <= cutoff],
    )
    snap = build_snapshot(as_of, stalled, cfg)
    stale = [f for f in snap.flags if f.kind == "stale"]
    print("\nINC-101 flags:", [(f.dataset, f.detail) for f in stale])
    print("INC-101 forecast issued at:", {r.load_forecast_issued_at.isoformat() for r in snap.forecast_today})
    result = score(snap, cfg)
    print("INC-101 score reasons[-1]:", result.reasons[-1])
    assert {f.dataset for f in stale} == {"load_forecast", "wind"}
    assert all(r.load_forecast_issued_at <= cutoff for r in snap.forecast_today)


def test_inc102_three_hours_of_actual_load_missing(july, cfg):
    gone = [pd.Timestamp(f"2025-07-10 {h}:00", tz=CT) for h in (15, 16, 17)]
    holes = replace(july, actual_load=july.actual_load[~july.actual_load["interval_start"].isin(gone)])
    snap = build_snapshot(pd.Timestamp("2025-07-15 12:00", tz=CT), holes, cfg)
    missing = [f for f in snap.flags if f.kind == "missing"]
    print("\nINC-102 flags:", [(f.interval_start and f.interval_start.isoformat(), f.detail) for f in missing])
    print("INC-102 IntervalRows on 2025-07-10:", sum(r.timestamp.day == 10 for r in snap.intervals), "of 12")
    assert len(missing) == 4  # three hours plus the understated-peak warning
    assert sum(r.timestamp.day == 10 for r in snap.intervals) == 9


def _run_cli(*args, env):
    return subprocess.run(
        [sys.executable, "-m", "sense", *args], cwd=REPO, env=env, capture_output=True, text=True, timeout=60
    )


def _clean_env(tmp_path):
    """No ERCOT variables, and a .env path that does not exist, so a real .env
    on this machine is never read."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("ERCOT_")}
    env.update(SENSE_DATA_DIR=str(tmp_path), SENSE_ENV_FILE=str(tmp_path / "no.env"))
    return env


def test_inc103_pull_with_no_credentials(tmp_path):
    out = _run_cli("pull", "--start", "2025-07-01", "--end", "2025-07-02", env=_clean_env(tmp_path))
    print("\nINC-103 exit:", out.returncode, "| stderr:", out.stderr.strip())
    assert out.returncode == 2
    assert "Missing ERCOT credentials: ERCOT_API_USERNAME, ERCOT_API_PASSWORD" in out.stderr
    assert not list(tmp_path.rglob("*.csv.gz"))  # nothing pulled or written


def test_inc103b_env_example_names_with_dummy_values(tmp_path):
    env = _clean_env(tmp_path)
    env.update(ERCOT_USERNAME="dummy-user-xyz", ERCOT_PASSWORD="dummy-pass-xyz", ERCOT_SUBSCRIPTION_KEY="dummy-key-xyz")
    out = _run_cli("check-env", env=env)
    print("\nINC-103b exit:", out.returncode, "| stderr:", out.stderr.strip())
    assert out.returncode == 2 and "older names that gridstatus does not read" in out.stderr
    assert "dummy" not in out.stderr + out.stdout


def test_inc104_future_data_injected(july, cfg):
    as_of = pd.Timestamp("2025-07-15 07:00", tz=CT)
    clean = build_snapshot(as_of, july, cfg)
    poisoned = build_snapshot(as_of, _poison_future(july, as_of), cfg)
    same = poisoned.model_dump() == clean.model_dump()
    print("\nINC-104 snapshot unchanged after poisoning the future:", same)
    print("INC-104 forecast peak used:", max(r.forecast_load_mw for r in poisoned.forecast_today), "MW")
    assert same
