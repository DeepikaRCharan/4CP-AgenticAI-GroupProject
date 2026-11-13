"""Step 8 backtest: replay summer days and score the baseline rule's calls.

This module grows in small steps. Step 1 is ``baseline_policy``: it turns one
scan's RiskResult into the day's call. Step 2 is ``replay_day``: it runs one
day's decision scan on data loaded once and returns the call plus the day's
details. Later steps add the loop over days, scoring with
``learn.reconcile.classify`` and the monthly and summer totals.

Unscorable days: if the scan produced no RiskResult (missing data, or the risk
model is not calibrated), the day gets ``scored=False`` and a reason. It has no
decision, it is left out of the hit / miss / false_alarm / correct_pass totals,
and it is counted separately. Whether such operational failures should count as
misses is a separate, open decision.

Limitations of this first baseline backtest (``LIMITATIONS`` is written into
every run's output):
- The facility's curtailment notice (assumed 2 hours) is NOT enforced. A window
  that starts less than 2 hours after the scan is scored as if the facility
  could act on it. Enforce this before calculating any simulated dollar savings.
"""

from __future__ import annotations

from datetime import date, datetime

import pandas as pd
from pydantic import BaseModel, model_validator

from learn.outcome import Decision
from schemas import RiskResult
from schemas.window import TimeWindow
from sense.config import SenseConfig
from sense.risk import NotCalibratedError, NotScorableError, score
from sense.schedule import scan_times
from sense.snapshot import build_snapshot
from sense.store import SenseData

LIMITATIONS: tuple[str, ...] = (
    "Facility notice (assumed 2 hours) is not enforced: a curtail window starting "
    "less than 2 hours after the scan is scored as feasible. It must be enforced "
    "before any simulated dollar savings are calculated.",
)


class DayCall(BaseModel):
    """One day's call from a policy, or the reason there is none.

    - scored=True: ``decision`` is set; ``window`` is set only for "curtail".
    - scored=False: no decision and no window, and ``reason`` says why. Such a day
      must not be passed to ``classify`` or counted in the outcome totals.
    """

    scored: bool
    decision: Decision | None = None
    window: TimeWindow | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def _consistent(self) -> "DayCall":
        if not self.scored:
            if self.decision is not None or self.window is not None:
                raise ValueError("an unscored day has no decision or window")
            if not self.reason:
                raise ValueError("an unscored day needs a reason")
            return self
        if self.decision is None:
            raise ValueError("a scored day needs a decision")
        if self.decision == "curtail" and self.window is None:
            raise ValueError("a curtail call needs a window")
        if self.decision != "curtail" and self.window is not None:
            raise ValueError("only a curtail call has a window")
        return self


def baseline_policy(result: RiskResult | None, unscored_reason: str | None = None) -> DayCall:
    """The baseline rule's call for one scan.

    - Baseline alert fires: "curtail" over the risk model's ``likely_window``.
    - Alert does not fire: "no_action".
    - No result (``result is None``): unscored, with ``unscored_reason``. It is not
      treated as "no_action".

    The 2-hour facility notice is not checked here; see ``LIMITATIONS``.
    """
    if result is None:
        if not unscored_reason:
            raise ValueError("an unscored day needs a reason")
        return DayCall(scored=False, reason=unscored_reason)
    if unscored_reason is not None:
        raise ValueError("unscored_reason is only for a missing result")
    record = result.record
    if record.baseline_alert:
        return DayCall(scored=True, decision="curtail", window=record.likely_window)
    return DayCall(scored=True, decision="no_action")


class DayReplay(BaseModel):
    """One replayed day: the call, plus the numbers behind it for the output table.

    ``peak_probability`` and ``baseline_alert`` come from the risk score and are
    None on an unscored day. The forecast peak and the month-to-date peak come
    from the snapshot, so they are filled in whenever the snapshot has them, even
    on an unscored day (for example, a NotCalibratedError day still has a forecast).
    """

    day: date
    as_of: datetime
    call: DayCall
    peak_probability: float | None = None
    baseline_alert: bool | None = None
    forecast_peak_mw: float | None = None
    forecast_peak_hour: int | None = None
    month_to_date_peak_mw: float | None = None


def decision_time(day: date, cfg: SenseConfig, decision_hour: int | None = None) -> pd.Timestamp:
    """The scan the day's call is made at: the first scan (7 a.m.) by default,
    or the on-the-hour scan at ``decision_hour``."""
    times = scan_times(day, cfg)
    if not times:
        raise ValueError(f"{day} is outside the season; it has no scans")
    if decision_hour is None:
        return times[0]
    for ts in times:
        if ts.hour == decision_hour and ts.minute == 0:
            return ts
    raise ValueError(f"no scan at {decision_hour:02d}:00 on {day}")


def replay_day(
    day: date,
    data: SenseData,
    cfg: SenseConfig,
    decision_hour: int | None = None,
) -> DayReplay:
    """Replay one day's decision scan on ``data`` (loaded once by the caller) and
    turn it into the baseline call.

    Same steps as ``sense.schedule.run_scan`` in replay mode, without reloading
    files each day: ``build_snapshot`` cuts ``data`` to what was public at
    ``as_of``, so nothing after the simulated "now" is used. If ``score`` raises
    NotScorableError or NotCalibratedError, the day is unscored and the error is
    the reason.
    """
    as_of = decision_time(day, cfg, decision_hour)
    snap = build_snapshot(as_of, data, cfg)

    forecast_peak = max(snap.forecast_today, key=lambda r: r.forecast_load_mw, default=None)
    details = {
        "day": day,
        "as_of": as_of,
        "forecast_peak_mw": None if forecast_peak is None else forecast_peak.forecast_load_mw,
        "forecast_peak_hour": None if forecast_peak is None else pd.Timestamp(forecast_peak.timestamp).hour,
        "month_to_date_peak_mw": snap.month_to_date_peak_mw,
    }

    try:
        result = score(snap, cfg)
    except (NotScorableError, NotCalibratedError) as exc:
        return DayReplay(call=baseline_policy(None, f"{type(exc).__name__}: {exc}"), **details)

    return DayReplay(
        call=baseline_policy(result),
        peak_probability=result.record.peak_probability,
        baseline_alert=result.record.baseline_alert,
        **details,
    )
