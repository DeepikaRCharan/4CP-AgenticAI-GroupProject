"""Step 8 backtest, step 6: leave-one-summer-out calibration of the risk score (opt-in).

The baseline risk score needs ERCOT's morning peak forecast error, its sd and
bias (``sense.risk.calibrate_forecast_error``). Today those are two numbers on
``SenseConfig`` with no record of the data they came from. This module measures
them per summer, keeps where they came from (``Calibration``), and pairs each
summer with the OTHER one: 2024 days are scored with 2023's calibration (a
forward-time test) and 2023 days with 2024's (a retrospective cross-check, since
the calibration summer is later than the day).

The 2025 holdout is never a calibration input: historical data with any row from
2025 on, and any Calibration whose measured days reach 2025, are refused. The
holdout run is a separate, one-time step.

Build the mapping once and pass the SAME object everywhere:

    cals = leave_one_summer_out_calibrations(data, cfg)   # about 2.5 min on data/backtest
    run_backtest(data, fourcp, days, cfg, calibrations=cals)
    replay_day(day, data, cfg, calibrations=cals)
    ReplayData(data, cfg, calibrations=cals)               # PR #11, once it is on this branch
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, fields, replace
from datetime import date
from typing import Any

import pandas as pd

from sense.config import CT, SenseConfig
from sense.risk import calibrate_forecast_error
from sense.schedule import scan_times
from sense.store import SenseData

HOLDOUT_FIRST_YEAR = 2025
"""Summer 2025 is the holdout (data/holdout/): nothing from it, or later, may calibrate."""

JUNE_2025_NUMBERS = (2471, -496)
"""sd and bias (MW, rounded) that sense/README.md documents for a June 2025
calibration run during Sense development. Matching them is a value match only."""

_KEYS = ("sd_mw", "bias_mw", "n_days", "summers", "first_day", "last_day")
_TIME_COLUMNS = ("interval_start", "interval_end", "published_at", "issued_at", "valid_time")


@dataclass(frozen=True)
class Calibration(Mapping):
    """ERCOT's morning peak forecast error (sd, bias) and the days it was measured on.

    ``summers``, ``first_day`` and ``last_day`` come from the days actually
    measured, not from a label. It is also a read-only mapping (``c["sd_mw"]``),
    the shape PR #11's ``ReplayData(calibrations=...)`` reads.
    """

    sd_mw: float
    bias_mw: float
    n_days: int
    summers: tuple[int, ...]
    first_day: date
    last_day: date

    def __post_init__(self) -> None:
        if not self.sd_mw > 0:
            raise ValueError("a calibration needs sd_mw > 0")
        if self.n_days < 2:
            raise ValueError("a calibration needs at least two measured days")
        if not self.summers or list(self.summers) != sorted(set(self.summers)):
            raise ValueError("summers must be non-empty, sorted and distinct")
        if self.first_day > self.last_day:
            raise ValueError("first_day is after last_day")
        if not {self.first_day.year, self.last_day.year} <= set(self.summers):
            raise ValueError("first_day and last_day must fall in the listed summers")

    @property
    def years(self) -> set[int]:
        """Every year the measured days span: the summers, plus first_day to last_day."""
        return set(self.summers) | set(range(self.first_day.year, self.last_day.year + 1))

    def __getitem__(self, key: str) -> Any:
        if key not in _KEYS:
            raise KeyError(key)
        return getattr(self, key)

    def __iter__(self) -> Iterator[str]:
        return iter(_KEYS)

    def __len__(self) -> int:
        return len(_KEYS)


def leave_one_summer_out_calibrations(
    data: SenseData, cfg: SenseConfig, summers: Iterable[int] = (2023, 2024)
) -> dict[int, Calibration]:
    """{summer: Calibration measured on the OTHER summer}, for exactly two summers.

    Each summer is measured once (``calibrate_forecast_error`` on its in-season
    days that have actual load in ``data``), then the two are swapped. Refuses a
    summer from 2025 on and any row from 2025 on in ``data``.
    """
    summers = tuple(sorted(set(summers)))
    if len(summers) != 2:
        raise ValueError("leave-one-summer-out needs exactly two summers")
    late = [s for s in summers if s >= HOLDOUT_FIRST_YEAR]
    if late:
        raise ValueError(
            f"summer {late[0]} is the holdout or later and is never a calibration input; "
            "the holdout run is a separate, one-time step"
        )
    refuse_holdout_rows(data)
    measured = {s: measure_summer(data, cfg, s) for s in summers}  # once per summer
    first, second = summers
    return {first: measured[second], second: measured[first]}


def measure_summer(data: SenseData, cfg: SenseConfig, summer: int) -> Calibration:
    """One summer's forecast error, with the days it was measured on."""
    dates = set(pd.to_datetime(data.actual_load["interval_start"], utc=True).dt.tz_convert(CT).dt.date)
    days = sorted(d for d in dates if d.year == summer and scan_times(d, cfg))
    if not days:
        raise ValueError(f"no in-season actual load for summer {summer}")
    out = calibrate_forecast_error(data, days, cfg)
    used = list(out["table"]["day"])
    return Calibration(
        sd_mw=out["sd_mw"],
        bias_mw=out["bias_mw"],
        n_days=out["n_days"],
        summers=tuple(sorted({d.year for d in used})),
        first_day=min(used),
        last_day=max(used),
    )


def refuse_holdout_rows(data: SenseData) -> None:
    """Refuse historical data with any row stamped in 2025 or later (US Central)."""
    for f in fields(SenseData):
        df = getattr(data, f.name)
        if df is None or df.empty:
            continue
        for col in _TIME_COLUMNS:
            if col in df.columns:
                years = pd.to_datetime(df[col], utc=True).dt.tz_convert(CT).dt.year
                if (years >= HOLDOUT_FIRST_YEAR).any():
                    raise ValueError(
                        f"{f.name}.{col} has rows from {HOLDOUT_FIRST_YEAR} or later; "
                        "holdout data is never a calibration input"
                    )


def check_calibration(cal: Any, summer: int) -> Calibration:
    """The calibration for scoring days of ``summer``, refused unless its provenance
    shows it came from neither the holdout nor ``summer`` itself."""
    if not isinstance(cal, Calibration):
        raise ValueError(
            f"the calibration for summer {summer} carries no provenance; "
            "build it with leave_one_summer_out_calibrations"
        )
    years = sorted(cal.years)
    if years[-1] >= HOLDOUT_FIRST_YEAR:
        raise ValueError(
            f"the calibration for summer {summer} was computed from {years}, which includes "
            f"{HOLDOUT_FIRST_YEAR} or later; holdout data is never a calibration input"
        )
    if summer in cal.years:
        raise ValueError(
            f"the calibration for summer {summer} was computed from {years}, "
            f"which includes summer {summer} itself"
        )
    return cal


@dataclass(frozen=True)
class ScoringCalibration:
    """How one day is scored: the cfg to score with, and the row labels."""

    cfg: SenseConfig
    kind: str  # "config", "forward" or "retrospective"
    year: int | None
    source: str


def scoring_calibration(
    day: date, cfg: SenseConfig, calibrations: Mapping[int, Calibration] | None
) -> ScoringCalibration:
    """With ``calibrations=None``: ``cfg`` itself, kind "config" (today's behaviour).
    With a mapping: ``cfg`` with the checked calibration for the day's summer."""
    if calibrations is None:
        return ScoringCalibration(cfg, "config", None, config_calibration_source(cfg))
    if day.year >= HOLDOUT_FIRST_YEAR:
        raise ValueError(
            f"{day} is in the {day.year} holdout; the holdout run is a separate, one-time "
            "step and does not take a leave-one-summer-out mapping"
        )
    if day.year not in calibrations:
        raise ValueError(f"the calibration mapping has no entry for summer {day.year}")
    cal = check_calibration(calibrations[day.year], day.year)
    kind = "forward" if max(cal.years) < day.year else "retrospective"
    year = cal.summers[0] if len(cal.summers) == 1 else None
    name = f"summer {year}" if year is not None else "summers " + ", ".join(map(str, cal.summers))
    scored = replace(cfg, forecast_error_sd_mw=cal.sd_mw, forecast_error_bias_mw=cal.bias_mw)
    return ScoringCalibration(scored, kind, year, f"{name} (leave-one-summer-out)")


def config_calibration_source(cfg: SenseConfig) -> str:
    """What a config-mode row was scored with. SenseConfig does not record which
    data its sd and bias came from, so the source is "unknown". If the values equal
    the June 2025 numbers documented in sense/README.md, that is said as a value
    match only, not as verified provenance."""
    sd, bias = cfg.forecast_error_sd_mw, cfg.forecast_error_bias_mw
    if sd is None:
        return "config: not calibrated (forecast_error_sd_mw is None); not a forward-time evaluation"
    text = (
        f"config: sd {sd:,.0f} MW, bias {bias:,.0f} MW; SenseConfig does not record "
        "which data these came from (unknown)"
    )
    if (round(sd), round(bias)) == JUNE_2025_NUMBERS:
        text += (
            "; the values equal the June 2025 numbers documented in sense/README.md "
            "(a value match, not verified provenance); if they came from June 2025, "
            "they are later than every 2023-2024 day"
        )
    return text + "; not a forward-time evaluation"
