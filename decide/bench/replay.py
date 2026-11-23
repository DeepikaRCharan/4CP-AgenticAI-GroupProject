"""Replay toolbox: the bench's fake tools for ANY summer day and scan hour.

The nine committed scenarios cover only the eval cases. A full-summer backtest of
the agents needs a toolbox for every day the trigger wakes them, at whatever scan
hour that is. ``ReplayData`` builds one on the fly, with the same guarantees as a
scenario file: point-in-time (``build_snapshot`` at the scan), dates masked, no
answers, and a forecast-error calibration that never uses the day's own summer
(2023 uses 2024: a retrospective check, since 2024 is later).

    replay = ReplayData.load()                      # data/backtest (2023-2024)
    tools = replay.toolbox(date(2024, 8, 20), hour=9)
    tools = replay.toolbox_at(result.record.timestamp)  # from a RiskResult in learn/backtest.py

Same numbers as the backtest: give ``ReplayData`` the SenseData and the
calibrations the backtest uses, so the agents' risk record has the backtest row's
peak_probability (and the data is loaded once):

    replay = ReplayData(data, cfg, calibrations=cals)   # the same data, cfg and {year: calibration}

Holdout runs: load the backtest and holdout data together, so 2025 scans can see
2023-2024 as history, but calibrate on 2023-2024 only:

    replay = ReplayData.load(["data/backtest", "data/holdout"], calibration_summers=[2023, 2024])

Building ``ReplayData`` takes about a minute for two summers (it computes each
day's 07:00 view once, for similar days and calibration). After that, each
toolbox takes well under a second.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterable, Mapping
from dataclasses import fields
from datetime import date
from pathlib import Path

import pandas as pd

from decide.bench.scenario import build_scenario, calibration, morning_features
from decide.bench.tools import FakeTools
from sense.config import CT, REPO_ROOT, SenseConfig
from sense.store import SenseData
from sense.timeutil import in_window

REPLAY_CASE_ID = "replay"


def combine(*parts: SenseData) -> SenseData:
    """Several SenseData sets as one (for example backtest + holdout)."""
    out = {}
    for f in fields(SenseData):
        frames = [getattr(p, f.name) for p in parts if getattr(p, f.name) is not None]
        out[f.name] = (
            pd.concat(frames, ignore_index=True).drop_duplicates().reset_index(drop=True) if frames else None
        )
    return SenseData(**out)


class ReplayData:
    """Builds a point-in-time, date-masked FakeTools for any in-season day."""

    def __init__(
        self,
        data: SenseData,
        cfg: SenseConfig | None = None,
        *,
        days: Iterable[date] | None = None,
        calibration_summers: Iterable[int] | None = None,
        calibrations: Mapping[int, Mapping] | None = None,
        feature_hour: int = 7,
    ):
        """
        - days: days whose 07:00 view is precomputed (similar-day history and
          calibration). Default: every in-season day with actual load in ``data``.
        - calibration_summers: summers a calibration may use. Default: all in data.
          A day is never calibrated on its own summer.
        - calibrations: fixed {year: calibration} to use instead of computing one,
          e.g. the backtest's leave-one-summer-out mapping, so both score a day
          the same way. Each needs ``sd_mw`` and ``bias_mw``; one whose
          ``summers`` include the day's own summer is refused.
        """
        self.data = data
        self.cfg = cfg or SenseConfig()
        if days is None:
            starts = data.actual_load["interval_start"]
            starts = starts[in_window(starts, self.cfg)]
            days = starts.dt.date.unique()
        self.days = sorted(days)
        self.features = morning_features(data, self.days, self.cfg, feature_hour)
        self.summers = sorted({d.year for d in self.features["day"]})
        allowed = self.summers if calibration_summers is None else sorted(calibration_summers)
        self.calibration_summers = allowed
        self._calibrations: dict[int, dict] = {int(y): dict(c) for y, c in (calibrations or {}).items()}

    @classmethod
    def load(cls, data_dirs: Path | str | Iterable[Path | str] = REPO_ROOT / "data" / "backtest", **kwargs) -> ReplayData:
        dirs = [data_dirs] if isinstance(data_dirs, (str, Path)) else list(data_dirs)
        parts = [SenseData.load(Path(d) if Path(d).is_absolute() else REPO_ROOT / d) for d in dirs]
        return cls(parts[0] if len(parts) == 1 else combine(*parts), **kwargs)

    # ------------------------------------------------------------ calibration

    def calibration_for(self, year: int) -> dict:
        """Forecast error for scoring days in ``year``: pooled over the allowed
        summers other than ``year``, or the one passed in ``calibrations``."""
        if year not in self._calibrations:
            others = [y for y in self.calibration_summers if y != year and y in self.summers]
            if not others:
                raise ValueError(
                    f"no summer other than {year} to calibrate on; load another summer "
                    "or pass calibrations={year: ...}"
                )
            self._calibrations[year] = calibration(self.features, others)
        calib = self._calibrations[year]
        if year in set(calib.get("summers", ())):
            raise ValueError(f"the calibration for {year} was measured on {year} itself")
        return calib

    # ------------------------------------------------------------ toolboxes

    def scenario(self, day: date, hour: int = 7) -> dict:
        """The scenario for one scan, in the same format as decide/bench/scenarios/."""
        if day.month not in self.cfg.season_months:
            raise ValueError(f"{day} is outside the season")
        if not self.cfg.window_start_hour <= hour < self.cfg.window_end_hour:
            raise ValueError(f"scan hour {hour} is outside the scan window")
        if day not in set(self.days):
            raise ValueError(f"no data loaded for {day}")
        calib = self.calibration_for(day.year)
        return build_scenario({"case_id": REPLAY_CASE_ID, "day": day.isoformat()}, self.data, self.features, calib, self.cfg, hour)

    def toolbox(
        self,
        day: date,
        hour: int = 7,
        facility: dict | None = None,
        *,
        events_used_this_month: int = 0,
        earlier_calls_today: list | None = None,
    ) -> FakeTools:
        """A fresh FakeTools (a Toolbox) for one scan. Make one per agent run.

        The backtest's state so far, for the facility's monthly cap:
        - events_used_this_month: curtailment days already used this month.
        - earlier_calls_today: calls from earlier scans today; a curtail among
          them makes a new window today a revision, not another event."""
        sc = self.scenario(day, hour)
        kwargs = {} if facility is None else {"facility": facility}
        return FakeTools(
            sc, events_used_this_month=events_used_this_month, earlier_calls_today=earlier_calls_today, **kwargs
        )

    def toolbox_at(self, as_of, facility: dict | None = None, **state) -> FakeTools:
        """Same, from a scan timestamp such as ``RiskResult.record.timestamp``.
        ``state``: events_used_this_month and earlier_calls_today, as for toolbox()."""
        ts = pd.Timestamp(as_of)
        if ts.tzinfo is None:
            raise ValueError("as_of needs a time zone")
        ts = ts.tz_convert(CT)
        if ts.minute or ts.second:
            raise ValueError(f"{ts} is not an on-the-hour scan")
        return self.toolbox(ts.date(), ts.hour, facility, **state)


def main(argv=None) -> None:  # python -m decide.bench.replay --day 2024-08-20 --hour 9
    p = argparse.ArgumentParser(description="Show what the agents' tools would return for one replayed scan.")
    p.add_argument("--day", required=True)
    p.add_argument("--hour", type=int, default=7)
    p.add_argument("--data", nargs="+", default=["data/backtest"])
    args = p.parse_args(argv)
    replay = ReplayData.load(args.data)
    tools = replay.toolbox(date.fromisoformat(args.day), args.hour)
    sc = tools.scenario
    print(json.dumps({"scan": sc["scan"], "risk_record": sc["risk_record"], "calibration": sc["meta"]["calibration"]}, indent=1))
    for name in ("get_month_peak", "get_forecast", "find_similar_days"):
        print(f"\n{name}: {tools.call(name, {})[:400]}")


if __name__ == "__main__":
    main()
