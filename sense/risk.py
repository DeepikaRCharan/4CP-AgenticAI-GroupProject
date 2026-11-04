"""Risk features and a transparent baseline risk score (Blueprint step 3).

The score answers one question: given ERCOT's own forecast, how likely is today's
in-window peak to beat the highest hour seen so far this month?

    p = Phi((F + bias - M) / sd)

- F: highest ERCOT load forecast for the in-window hours still ahead today
- M: month-to-date peak from published actuals
- sd, bias: spread and mean of ERCOT's daily peak forecast error (actual - forecast),
  measured on past summers by ``calibrate_forecast_error``. Nothing is assumed.
- Phi: the standard normal CDF

Beating the month-to-date peak is necessary, not sufficient, for setting the month's
4CP: a hotter day can still come later. The ML model (later PR) is meant to improve
on this; this rule is the baseline the agents and the evaluation compare against.

The baseline alert is the plain rule ``F >= M - baseline_margin_mw``.
"""

from __future__ import annotations

import math
from datetime import date

import pandas as pd

from schemas import RiskRecord, TimeWindow
from sense.config import CT, SenseConfig
from sense.models import RiskResult, Snapshot
from sense.store import SenseData
from sense.timeutil import in_window


class NotScorableError(RuntimeError):
    """The snapshot lacks what the score needs (for example, no load forecast)."""


class NotCalibratedError(RuntimeError):
    """forecast_error_sd_mw is not set. Run calibrate_forecast_error first."""


def _phi(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _mw(x: float) -> str:
    return f"{x:,.0f} MW"


def compute_features(snapshot: Snapshot) -> dict:
    """Plain numbers the score and the agents can both read."""
    rows = snapshot.forecast_today
    if not rows:
        raise NotScorableError("no load forecast for the hours ahead")
    peak = max(rows, key=lambda r: r.forecast_load_mw)
    net_rows = [r for r in rows if r.net_load_forecast_mw is not None]
    net_peak = max(net_rows, key=lambda r: r.net_load_forecast_mw) if net_rows else None
    temps = peak.temp_forecast_f
    m = snapshot.month_to_date_peak_mw
    as_of = pd.Timestamp(snapshot.as_of)
    return {
        "as_of": as_of.isoformat(),
        "month_to_date_peak_mw": m,
        "month_to_date_peak_at": None
        if snapshot.month_to_date_peak_at is None
        else pd.Timestamp(snapshot.month_to_date_peak_at).isoformat(),
        "forecast_peak_mw": peak.forecast_load_mw,
        "forecast_peak_hour": pd.Timestamp(peak.timestamp).hour,
        "forecast_issued_at": pd.Timestamp(peak.load_forecast_issued_at).isoformat(),
        "margin_mw": None if m is None else peak.forecast_load_mw - m,
        "margin_pct": None if m is None else (peak.forecast_load_mw - m) / m,
        "wind_at_peak_mw": peak.wind_forecast_mw,
        "solar_at_peak_mw": peak.solar_forecast_mw,
        "net_load_peak_mw": None if net_peak is None else net_peak.net_load_forecast_mw,
        "net_load_peak_hour": None if net_peak is None else pd.Timestamp(net_peak.timestamp).hour,
        "mean_temp_at_peak_f": None if not temps else sum(temps.values()) / len(temps),
        "temps_at_peak_f": ", ".join(f"{c} {t:.0f}°F" for c, t in temps.items()) or None,
        "weekday": as_of.day_name(),
        "is_weekend": as_of.dayofweek >= 5,
        "hours_ahead": len(rows),
        "flag_count": len(snapshot.flags),
    }


def _likely_window(snapshot: Snapshot, peak_mw: float, sd: float | None) -> TimeWindow:
    """Contiguous hours around the forecast peak that are within one forecast error
    of it (just the peak hour when no error estimate exists)."""
    rows = sorted(snapshot.forecast_today, key=lambda r: r.timestamp)
    i = max(range(len(rows)), key=lambda k: rows[k].forecast_load_mw)
    floor = peak_mw - (sd or 0.0)
    lo = hi = i
    while lo > 0 and rows[lo - 1].forecast_load_mw >= floor:
        lo -= 1
    while hi + 1 < len(rows) and rows[hi + 1].forecast_load_mw >= floor:
        hi += 1
    start = pd.Timestamp(rows[lo].timestamp).hour
    return TimeWindow(start_hour=start, end_hour=pd.Timestamp(rows[hi].timestamp).hour + 1)


def score(snapshot: Snapshot, cfg: SenseConfig | None = None) -> RiskResult:
    """RiskRecord for one scan, with the reasons behind it."""
    cfg = cfg or SenseConfig.from_env()
    f = compute_features(snapshot)
    F, M = f["forecast_peak_mw"], f["month_to_date_peak_mw"]
    sd, bias = cfg.forecast_error_sd_mw, cfg.forecast_error_bias_mw
    hh = f"{f['forecast_peak_hour']:02d}:00"

    if M is None:
        p = 1.0
        why = "No month-to-date peak is published yet, so today's peak would be the month's highest so far."
        method = "no-month-peak"
    else:
        if sd is None or sd <= 0:
            raise NotCalibratedError(
                "forecast_error_sd_mw is not set; run sense.risk.calibrate_forecast_error "
                "on past summers and set SENSE_FORECAST_ERROR_SD_MW"
            )
        z = (F + bias - M) / sd
        p = _phi(z)
        why = (
            f"P(today's peak > month-to-date peak) = Phi(({_mw(F)} + {_mw(bias)} bias - {_mw(M)}) "
            f"/ {_mw(sd)}) = Phi({z:+.2f}) = {p:.0%}."
        )
        method = "normal-forecast-error"
    alert = M is None or F >= M - cfg.baseline_margin_mw

    drivers = [
        f"Forecast peak {_mw(F)} at {hh} vs month-to-date peak {_mw(M)} "
        f"({f['margin_mw']:+,.0f} MW, {f['margin_pct']:+.1%})"
        if M is not None
        else f"No month-to-date peak yet; forecast peak {_mw(F)} at {hh}",
        f"Forecast net load peak {_mw(f['net_load_peak_mw'])} at {f['net_load_peak_hour']:02d}:00 "
        f"(wind {_mw(f['wind_at_peak_mw'])}, solar {_mw(f['solar_at_peak_mw'])} at the load peak)"
        if f["net_load_peak_mw"] is not None
        else "Wind or solar forecast not available; net load unknown",
        f"Temperature forecast at {hh}: {f['temps_at_peak_f']}"
        if f["temps_at_peak_f"]
        else "No temperature forecast known yet for the load centers",
    ]
    reasons = [
        why,
        f"Baseline rule {'fires' if alert else 'does not fire'}: forecast peak "
        + (f"{'≥' if alert else '<'} month-to-date peak - {_mw(cfg.baseline_margin_mw)} margin."
           if M is not None else "has nothing to beat yet."),
        f"{f['weekday']}{' (weekend: 4CP peaks rarely fall on weekends)' if f['is_weekend'] else ''}.",
        f"Load forecast issued {f['forecast_issued_at']}; {f['flag_count']} data-quality flag(s) in the snapshot.",
    ]
    record = RiskRecord(
        timestamp=snapshot.as_of,
        peak_probability=p,
        likely_window=_likely_window(snapshot, F, sd),
        top_drivers=drivers,
        baseline_alert=alert,
    )
    return RiskResult(record=record, method=method, features=f, reasons=reasons)


def calibrate_forecast_error(
    data: SenseData,
    days: list[date],
    cfg: SenseConfig | None = None,
    scan_hour: int | None = None,
) -> dict:
    """Measure ERCOT's daily peak forecast error on past days (use training summers,
    not the summer you will test on).

    For each day: F = forecast peak known at the morning scan; A = the day's actual
    in-window peak (hindsight). Returns sd and bias of A - F, and the per-day table.
    """
    from sense.snapshot import build_snapshot, latest_version

    cfg = cfg or SenseConfig.from_env()
    hour = cfg.window_start_hour if scan_hour is None else scan_hour
    actual = latest_version(data.actual_load, "actual_load_mw")
    actual = actual[in_window(actual["interval_start"], cfg)]
    rows = []
    for day in days:
        as_of = pd.Timestamp(day.year, day.month, day.day, hour).tz_localize(CT)
        snap = build_snapshot(as_of, data, cfg)
        same_day = actual[actual["interval_start"].dt.date == day]
        if not snap.forecast_today or same_day.empty:
            continue
        F = max(r.forecast_load_mw for r in snap.forecast_today)
        A = float(same_day["actual_load_mw"].max())
        rows.append({"day": day, "forecast_peak_mw": F, "actual_peak_mw": A, "error_mw": A - F})
    table = pd.DataFrame(rows)
    if len(table) < 2:
        raise ValueError("need at least two days with both a forecast and actuals")
    return {
        "sd_mw": float(table["error_mw"].std(ddof=1)),
        "bias_mw": float(table["error_mw"].mean()),
        "n_days": len(table),
        "table": table,
    }

