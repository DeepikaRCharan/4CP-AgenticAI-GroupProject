"""Capture the real-data fixture for test_score_on_a_known_4cp_day.

Run once after the July 2025 pull (needs data/processed/ from `python -m sense pull`
and `python -m sense weather`):

    .venv/bin/python -m sense.tests.capture_real_fixture --sd-mw <sd> --bias-mw <bias>

Use sd and bias from `python -m sense calibrate` on days BEFORE 2025-07-30 (June 2025),
so the fixture only uses what was knowable that morning.

It keeps only the rows a 07:00 snapshot on 2025-07-30 actually uses, checks that
the slice gives exactly the same snapshot as the full data, and writes the score
it produced to expected.json. The test then guards that result.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from pathlib import Path

import pandas as pd

from sense.config import CT, SenseConfig
from sense.risk import score
from sense.snapshot import build_snapshot, known_at, latest_version
from sense.store import SenseData, save_frame
from sense.timeutil import in_window

AS_OF = pd.Timestamp("2025-07-30 07:00", tz=CT)
OUT = Path(__file__).parent / "fixtures" / "real_ercot_2025-07"
SIZE_LIMIT = 1_000_000


def _slice(data: SenseData, cfg: SenseConfig) -> SenseData:
    k = known_at(data, AS_OF, cfg)
    start = pd.Timestamp("2025-07-01", tz=CT)

    def keep(df, col="interval_start"):
        return df[(df[col] >= start) & in_window(df[col], cfg)]

    k = replace(k, actual_load=keep(k.actual_load), load_forecast=keep(k.load_forecast),
                wind=keep(k.wind), solar=keep(k.solar), weather=keep(k.weather, "valid_time"))
    lf = k.load_forecast
    before_hour = latest_version(lf[lf["published_at"] <= lf["interval_start"]], "forecast_load_mw")
    newest = latest_version(lf, "forecast_load_mw")

    def renew(df):
        return pd.concat([latest_version(df, "actual_mw"), latest_version(df, "forecast_mw")]).drop_duplicates()

    return SenseData(
        actual_load=k.actual_load,
        load_forecast=pd.concat([before_hour, newest]).drop_duplicates(),
        wind=renew(k.wind),
        solar=renew(k.solar),
        weather=k.weather,
    )


def main(argv=None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--sd-mw", type=float, required=True, help="forecast error sd from `python -m sense calibrate`")
    p.add_argument("--bias-mw", type=float, required=True, help="forecast error bias from `python -m sense calibrate`")
    p.add_argument("--calibrated-on", default="", help="the days sd and bias came from, for the record")
    args = p.parse_args(argv)
    cfg = replace(SenseConfig.from_env(), forecast_error_sd_mw=args.sd_mw, forecast_error_bias_mw=args.bias_mw)

    full = SenseData.load(cfg.processed_dir)
    small = _slice(full, cfg)
    if build_snapshot(AS_OF, small, cfg).model_dump() != build_snapshot(AS_OF, full, cfg).model_dump():
        raise SystemExit("slice does not reproduce the full snapshot; not writing the fixture")

    for name in ("actual_load", "load_forecast", "wind", "solar", "weather"):
        save_frame(getattr(small, name), OUT / name / f"{name}_2025-07-30T07.csv.gz")
    result = score(build_snapshot(AS_OF, small, cfg), cfg)
    expected = {
        "as_of": AS_OF.isoformat(),
        "forecast_error_sd_mw": args.sd_mw,
        "forecast_error_bias_mw": args.bias_mw,
        "calibrated_on": args.calibrated_on,
        "peak_probability": result.record.peak_probability,
        "baseline_alert": result.record.baseline_alert,
        "likely_window": result.record.likely_window.model_dump(),
        "top_drivers": result.record.top_drivers,
    }
    (OUT / "expected.json").write_text(json.dumps(expected, indent=2, ensure_ascii=False))
    size = sum(f.stat().st_size for f in OUT.rglob("*") if f.is_file())
    print(json.dumps(expected, indent=2, ensure_ascii=False))
    print(f"fixture size: {size:,} bytes")
    if size > SIZE_LIMIT:
        raise SystemExit("fixture is over 1 MB; trim it before committing")


if __name__ == "__main__":
    main()
