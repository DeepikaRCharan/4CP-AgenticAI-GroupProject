"""Step 8 backtest: replay summer days and score the baseline rule's calls.

This module grows in small steps. Step 1 is ``baseline_policy``: it turns one
scan's RiskResult into the day's call. Later steps add the replay loop, scoring
with ``learn.reconcile.classify`` and the monthly and summer totals.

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

from pydantic import BaseModel, model_validator

from learn.outcome import Decision
from schemas import RiskResult
from schemas.window import TimeWindow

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
