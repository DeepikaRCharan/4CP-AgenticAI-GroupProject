"""Command line for the Sense stage. Run ``python -m sense --help``."""

from __future__ import annotations

import argparse
import json
import logging
import sys

import pandas as pd

from sense.config import CT, SenseConfig


def _day(s: str) -> pd.Timestamp:
    return pd.Timestamp(s).tz_localize(CT) if pd.Timestamp(s).tzinfo is None else pd.Timestamp(s).tz_convert(CT)


def _as_of(s: str) -> pd.Timestamp:
    ts = pd.Timestamp(s)
    if ts.tzinfo is None:
        raise SystemExit("--as-of needs a UTC offset, e.g. 2025-07-30T07:00-05:00")
    return ts.tz_convert(CT)


def cmd_check_env(args, cfg):
    from sense.credentials import ERCOT_ENV_VARS, check_ercot_credentials, load_env_file

    load_env_file()
    check_ercot_credentials()
    print("ERCOT credentials present:", ", ".join(ERCOT_ENV_VARS), "(values not shown)")


def cmd_pull(args, cfg):
    from sense.ercot import pull_ercot
    from sense.quality import coverage_report, print_report

    start, end = _day(args.start), _day(args.end)
    frames = pull_ercot(start, end, cfg)
    print_report(coverage_report(frames, start, end, cfg))


def cmd_probe(args, cfg):
    """How far back the ERCOT archive goes: try one day of each dataset."""
    from sense.ercot import (
        SOLAR_FORECAST_COLUMN,
        WIND_FORECAST_COLUMN,
        fetch_actual_load,
        make_client,
        normalize_actual_load,
        normalize_load_forecast,
        normalize_renewables,
    )

    api = make_client()
    day = _day(args.date)
    nxt = day + pd.Timedelta(days=1)
    tries = {
        "actual_load": lambda: normalize_actual_load(fetch_actual_load(api, day, nxt)),
        "load_forecast": lambda: normalize_load_forecast(api.get_load_forecast_by_model(day, end=nxt)),
        "wind": lambda: normalize_renewables(api.get_wind_actual_and_forecast_hourly(day, end=nxt), WIND_FORECAST_COLUMN),
        "solar": lambda: normalize_renewables(api.get_solar_actual_and_forecast_hourly(day, end=nxt), SOLAR_FORECAST_COLUMN),
    }
    for name, fn in tries.items():
        try:
            df = fn()
            print(f"{name:14s} OK   rows={len(df):>7} published {df['published_at'].min()} .. {df['published_at'].max()}")
        except Exception as exc:  # report every dataset, not just the first failure
            print(f"{name:14s} FAIL {type(exc).__name__}: {str(exc)[:160]}")


def cmd_weather(args, cfg):
    from sense.weather import pull_weather

    df = pull_weather(_day(args.start), _day(args.end), mode=args.mode, cfg=cfg)
    print(df.groupby(["city", "kind"]).agg(rows=("temp_f", "size"), first=("valid_time", "min"), last=("valid_time", "max")))


def cmd_fourcp(args, cfg):
    from sense.fourcp import fetch_official_4cp, write_csv

    print(write_csv(fetch_official_4cp(args.years)))


def cmd_snapshot(args, cfg):
    from sense.snapshot import build_snapshot

    snap = build_snapshot(_as_of(args.as_of), cfg=cfg)
    summary = {
        "as_of": snap.as_of.isoformat(),
        "intervals": len(snap.intervals),
        "forecast_hours_ahead": len(snap.forecast_today),
        "month_to_date_peak_mw": snap.month_to_date_peak_mw,
        "month_to_date_peak_at": snap.month_to_date_peak_at and snap.month_to_date_peak_at.isoformat(),
        "flags": [f.model_dump(mode="json") for f in snap.flags],
    }
    print(json.dumps(summary, indent=2))


def cmd_score(args, cfg):
    from sense.risk import score
    from sense.snapshot import build_snapshot

    result = score(build_snapshot(_as_of(args.as_of), cfg=cfg), cfg)
    print(json.dumps(result.model_dump(mode="json"), indent=2, ensure_ascii=False))


def cmd_calibrate(args, cfg):
    from sense.risk import calibrate_forecast_error
    from sense.store import SenseData

    days = [d.date() for d in pd.date_range(args.start, args.end, freq="D", inclusive="left")]
    out = calibrate_forecast_error(SenseData.load(cfg.processed_dir), days, cfg)
    print(out["table"].to_string(index=False))
    print(f"\nsd_mw={out['sd_mw']:.0f} bias_mw={out['bias_mw']:.0f} n_days={out['n_days']}")
    print(f"Set SENSE_FORECAST_ERROR_SD_MW={out['sd_mw']:.0f} SENSE_FORECAST_ERROR_BIAS_MW={out['bias_mw']:.0f}")


def cmd_scan(args, cfg):
    from sense.schedule import run_live_loop, run_scan

    if args.loop:
        run_live_loop(cfg)
        return
    snap, result = run_scan(cfg=cfg, mode="live")
    print(json.dumps(result.model_dump(mode="json") if result else {"scored": False, "flags": len(snap.flags)}, indent=2))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m sense", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check-env", help="check ERCOT credential names are set (never prints values)")
    s = sub.add_parser("pull", help="pull ERCOT data for [start, end) and print a coverage report")
    s.add_argument("--start", required=True)
    s.add_argument("--end", required=True)
    s = sub.add_parser("probe", help="test whether the ERCOT archive has a given day")
    s.add_argument("--date", required=True)
    s = sub.add_parser("weather", help="pull load-center temperatures for [start, end)")
    s.add_argument("--start", required=True)
    s.add_argument("--end", required=True)
    s.add_argument("--mode", choices=["historical", "live"], default="historical")
    s = sub.add_parser("fourcp", help="refresh sense/reference/ercot_4cp_intervals.csv")
    s.add_argument("--years", type=int, nargs="+", default=[2023, 2024, 2025])
    for name in ("snapshot", "score"):
        s = sub.add_parser(name, help=f"{name} as of a time (needs processed data)")
        s.add_argument("--as-of", required=True)
    s = sub.add_parser("calibrate", help="measure ERCOT peak forecast error over [start, end)")
    s.add_argument("--start", required=True)
    s.add_argument("--end", required=True)
    s = sub.add_parser("scan", help="live: pull now and score (or --loop on the schedule)")
    s.add_argument("--loop", action="store_true")

    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    cfg = SenseConfig.from_env()
    handler = globals()[f"cmd_{args.cmd.replace('-', '_')}"]
    from sense.credentials import MissingCredentialsError

    try:
        handler(args, cfg)
    except MissingCredentialsError as exc:  # message names variables, never values
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
