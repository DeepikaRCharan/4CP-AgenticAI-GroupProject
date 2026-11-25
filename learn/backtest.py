"""Step 8 backtest: replay summer days and score the baseline rule's calls.

This module grows in small steps. Step 1 is ``baseline_policy``: it turns one
scan's RiskResult into the day's call. Step 2 is ``replay_day``: it runs one
day's decision scan on data loaded once and returns the call plus the day's
details. Step 3 is ``run_backtest``: it replays a list of days, gets each day's
call from a policy (``baseline_policy`` by default), and scores scored days
with ``learn.reconcile.classify`` against the month's official 4CP interval.
Step 4 enforces the facility's monthly cap in ``run_backtest``, for every
policy: a curtail call made when ``MAX_CURTAIL_DAYS_PER_MONTH`` curtail days are
already used this month becomes "stand_by". Step 5 (``learn.totals``) adds the
monthly and summer totals. Step 6 adds leave-one-summer-out calibration as an
opt-in (``calibrations=``, built by ``learn.calibration``); the default keeps
scoring with the sd and bias in ``cfg``. Step 9a enforces the facility's
notice (``NOTICE_HOURS``) as a hard check in ``run_backtest``, before the cap.
Step 9b (``learn.scorecard``) prices the labelled calls in dollars; see
``DOLLAR_NOTE``.

Unscorable days: if the scan produced no RiskResult (missing data, or the risk
model is not calibrated), the day gets ``scored=False`` and a reason. It has no
decision, it is left out of the hit / miss / false_alarm / correct_pass totals,
and it is counted separately. Whether such operational failures should count as
misses is a separate, open decision.

Limitations of this baseline backtest (``LIMITATIONS`` is written into
every run's output):
- The facility's curtailment notice (2 hours, ``NOTICE_HOURS``) is enforced as a
  hard check: a curtail call whose window starts less than 2 hours after the
  decision scan is replaced by stand_by (``notice_applied``) before the monthly
  cap, so it never uses a curtail day. The checker never edits a call, it only
  blocks it. Dollar scoring is included: see ``DOLLAR_NOTE``.
- The monthly cap (3 curtail days) IS enforced, counting curtail days in date
  order. The running count includes only curtailments on the days supplied, so
  it may underestimate the real monthly usage. Policies can react to
  events_used, so decisions on partial inputs (such as the nine evaluation
  cases) are hypothetical and may differ from a full-season run. Treat them as
  hypothetical until a full-season run confirms them. ``cap_count_complete``
  says, for each row, whether the count before it is complete.
- Calibration: see ``CALIBRATION_NOTE``. Rows scored with cfg's sd and bias
  (calibration_kind "config") are not leave-one-summer-out and are not
  forward-time evaluations; 2023 days in a leave-one-summer-out run are a
  retrospective check, not a forward-time test.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime

import pandas as pd
from pydantic import BaseModel, model_validator

from learn.calibration import Calibration, scoring_calibration
from learn.outcome import Convention, Decision
from learn.reconcile import classify
from schemas import RiskResult
from schemas.window import TimeWindow
from sense.config import CT, SenseConfig
from sense.risk import NotCalibratedError, NotScorableError, score
from sense.schedule import scan_times
from sense.snapshot import build_snapshot
from sense.store import SenseData

MAX_CURTAIL_DAYS_PER_MONTH = 3
"""Facility assumption: at most this many curtail days per calendar month.
A hard check in ``run_backtest``; one curtail day is one day, whatever its window."""

NOTICE_HOURS = 2
"""Facility assumption: a curtailment needs this many whole hours' notice. A hard
check in ``run_backtest``, run before the cap. The same arithmetic as the
orchestrator's draft check (decide/checks.py, #15:
start_hour >= current_hour + notice_hours) and docs/code_checks.md; that check
refuses an agent draft, this one blocks a final call."""

CAP_COUNT_NOTE = (
    "The running count includes only curtailments on the days supplied, so it may "
    "underestimate the real monthly usage. Policies can react to events_used, so "
    "decisions on partial inputs (such as the nine evaluation cases) are "
    "hypothetical and may differ from a full-season run. Treat them as "
    "hypothetical until a full-season run confirms them."
)

CALIBRATION_NOTE = (
    "Calibration: by default (calibrations=None) every day is scored with the "
    "forecast-error sd and bias in cfg (calibration_kind \"config\"). SenseConfig does "
    "not record which data they came from. sense/README.md documents June 2025 "
    "numbers (sd 2,471 MW, bias -496 MW); a cfg whose values equal them is a value "
    "match, not verified provenance, but if they came from June 2025 they are later "
    "than every 2023-2024 day. Config rows are not leave-one-summer-out and are not "
    "forward-time evaluations, so config-mode results on 2023-2024 days are not "
    "valid evidence for the final results. With a leave_one_summer_out_calibrations "
    "mapping, 2024 days use 2023's calibration (a forward-time test) and 2023 days "
    "use 2024's (a retrospective check: the calibration summer is later than the "
    "day, so it is not a forward-time test). A cross-path test "
    "(test_the_toolbox_matches_run_backtest_with_the_same_calibrations) lives in the "
    "replay toolbox's tests: it checks that the toolbox and run_backtest give the same "
    "risk record when given the same calibrations mapping, and it runs wherever both "
    "are present."
)

HONESTY_NOTE = (
    "Honesty test (learn.honesty): for the datasets it reports as proven, it shows "
    "that a day's scan, and the cap history before it, read no row known after that "
    "day's decision scan: poisoning every later row leaves every column of every row, "
    "and the snapshot, unchanged. Weather forecasts count as known at issued_at plus "
    "the publish allowance (weather_publish_lag_hours), so forecasts issued inside "
    "the allowance window are poisoned too. label_independence_check shows the "
    "decision does not depend on the official 4CP peak table, which only labels the "
    "calls afterwards (only label and convention_sensitive may change). It proves "
    "nothing for datasets reported as unproven or not read (load_15min is absent "
    "from the backtest data), for any output column the poison did not reach, or for "
    "decision logic outside the datasets poisoned: the policy code, cfg and its "
    "thresholds, and the official peak table beyond the label-independence check. "
    "It also does not prove the calibration mapping: the test builds the mapping once "
    "from clean data and holds it fixed, and 2023 days are calibrated on 2024 rows, "
    "which come after the scan (a retrospective check; see CALIBRATION_NOTE)."
)

DOLLAR_NOTE = (
    "Dollar scoring (learn.scorecard, scorecard.csv): net dollars = charges avoided minus the cost of "
    "curtailing. Charges avoided are charges_at_stake_per_peak_usd for every hit that holds under both "
    "readings of ERCOT's time (a convention-sensitive hit earns $0 and is counted in "
    "hits_convention_sensitive); the cost is "
    "curtailable_mw x hours x curtail_cost_per_mwh for every final curtail window (hits, false alarms "
    "and wrong-window curtails). A miss, an unscored or unsupplied peak, stand_by, no_action and a "
    "notice- or cap-blocked call are $0. Lost savings (charges_at_stake_per_peak_usd for every official "
    "peak not credited) are reported beside net dollars and never subtracted. The numbers come from "
    "decide/bench/facility.json, which learn.run reads and passes in; run.json records its sha256, the "
    "values used and the sensitivity costs. The Blueprint's \"Miss one and they don't\" could be read as "
    "one miss losing the whole year's savings; the scorecard reads the facility's per-peak figure "
    "instead, so each covered peak saves its own share. Perfect foresight is the shortest whole-hour "
    "window, starting at least NOTICE_HOURS after the peak day's first scan, that covers the peak under "
    "both readings of ERCOT's time (the evaluation cases' conservative rule); regret is perfect "
    "foresight minus this run. A day-1 scan has no month-to-date peak, so Sense sets p = 1.0 by rule "
    "(method no-month-peak) and the baseline rule alerts: a day-1 hit comes from that rule, not from a "
    "forecast, so report it separately. 2023 dollars are a retrospective check, not a forward-time test: "
    "2023 days use 2024's calibration (see CALIBRATION_NOTE); only 2024 dollars are forward."
)

LIMITATIONS: tuple[str, ...] = (
    f"Facility notice ({NOTICE_HOURS} hours, NOTICE_HOURS) is enforced as a hard check: "
    f"a curtail call whose window starts less than {NOTICE_HOURS} hours after the "
    "decision scan is replaced by stand_by (notice_applied) before the monthly cap, "
    "so it never uses a curtail day. Dollar scoring is included: see DOLLAR_NOTE.",
    DOLLAR_NOTE,
    f"The monthly cap is enforced: at most {MAX_CURTAIL_DAYS_PER_MONTH} curtail days "
    "per month; a later curtail call that month is replaced by stand_by "
    "(cap_applied). " + CAP_COUNT_NOTE,
    CALIBRATION_NOTE,
    HONESTY_NOTE,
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


def baseline_policy(
    result: RiskResult | None, unscored_reason: str | None = None, events_used: int = 0
) -> DayCall:
    """The baseline rule's call for one scan.

    - Baseline alert fires: "curtail" over the risk model's ``likely_window``.
    - Alert does not fire: "no_action".
    - No result (``result is None``): unscored, with ``unscored_reason``. It is not
      treated as "no_action".

    The 2-hour facility notice is not checked here: ``run_backtest`` enforces it
    afterwards as a hard check, before the cap, as for every policy. The checker
    never edits a call, it only blocks it (curtail becomes stand_by); see
    ``LIMITATIONS``.
    ``events_used`` (curtail days already used this month) is ignored: the
    baseline does not react to the cap, and ``run_backtest`` applies the cap to
    its call afterwards, as for every policy.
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

    ``result`` is the risk score itself (None on an unscored day), so a policy
    other than the baseline can be given the same input in ``run_backtest``.
    """

    day: date
    as_of: datetime
    call: DayCall
    calibration_kind: str  # "config", "forward" or "retrospective"
    calibration_source: str
    calibration_year: int | None = None
    peak_probability: float | None = None
    baseline_alert: bool | None = None
    forecast_peak_mw: float | None = None
    forecast_peak_hour: int | None = None
    month_to_date_peak_mw: float | None = None
    result: RiskResult | None = None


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
    calibrations: Mapping[int, Calibration] | None = None,
) -> DayReplay:
    """Replay one day's decision scan on ``data`` (loaded once by the caller) and
    turn it into the baseline call.

    Same steps as ``sense.schedule.run_scan`` in replay mode, without reloading
    files each day: ``build_snapshot`` cuts ``data`` to what was public at
    ``as_of``, so nothing after the simulated "now" is used. If ``score`` raises
    NotScorableError or NotCalibratedError, the day is unscored and the error is
    the reason.

    ``calibrations=None`` (the default) scores with ``cfg`` exactly as before
    step 6 (calibration_kind "config"). A leave-one-summer-out mapping scores the
    day with the checked calibration for its summer, measured on another summer.
    """
    cal = scoring_calibration(day, cfg, calibrations)
    as_of = decision_time(day, cfg, decision_hour)
    snap = build_snapshot(as_of, data, cfg)

    forecast_peak = max(snap.forecast_today, key=lambda r: r.forecast_load_mw, default=None)
    details = {
        "day": day,
        "as_of": as_of,
        "forecast_peak_mw": None if forecast_peak is None else forecast_peak.forecast_load_mw,
        "forecast_peak_hour": None if forecast_peak is None else pd.Timestamp(forecast_peak.timestamp).hour,
        "month_to_date_peak_mw": snap.month_to_date_peak_mw,
        "calibration_kind": cal.kind,
        "calibration_year": cal.year,
        "calibration_source": cal.source,
    }

    try:
        result = score(snap, cal.cfg)  # cal.cfg is cfg itself when calibrations is None
    except (NotScorableError, NotCalibratedError) as exc:
        return DayReplay(call=baseline_policy(None, f"{type(exc).__name__}: {exc}"), **details)

    return DayReplay(
        call=baseline_policy(result),
        peak_probability=result.record.peak_probability,
        baseline_alert=result.record.baseline_alert,
        result=result,
        **details,
    )


# ---------------------------------------------------------------- step 3: run_backtest

Policy = Callable[[RiskResult | None, str | None, int], DayCall]
"""Turns one decision scan's RiskResult (None if the scan could not score the
day), the reason it could not, and ``events_used`` (curtail days already used
this month by the days supplied, before this day) into the day's call.
``run_backtest`` always passes all three, positionally. ``baseline_policy`` is
one; an agent policy forwards ``events_used``, for example to
``ReplayData.toolbox_at(ts, events_used_this_month=events_used)``."""


def skip_day_one(policy: Policy) -> Policy:
    """``policy`` with day 1 of every month replaced by no_action, with a reason.

    Day 1's decision scan has no month-to-date peak yet, so Sense sets p = 1.0 by
    rule (method "no-month-peak") and the baseline always alerts. This is a policy
    rule, so it runs before run_backtest's hard checks: a no_action call is never
    notice-blocked and uses no curtail day against the monthly cap. An unscored
    day 1 stays unscored. Every other day gets ``policy``'s call, unchanged."""

    def skip(result: RiskResult | None, unscored_reason: str | None, events_used: int) -> DayCall:
        if result is not None and result.record.timestamp.astimezone(CT).day == 1:
            why = ("no month-to-date peak yet, so p = 1.0 by rule, not a forecast"
                   if result.method == "no-month-peak"
                   else f"p = {result.record.peak_probability:.2f} ({result.method})")
            return DayCall(scored=True, decision="no_action",
                           reason=f"day 1 skipped (Baseline B): {why}; no curtail day used")
        return policy(result, unscored_reason, events_used)

    skip.__name__ = f"{getattr(policy, '__name__', type(policy).__name__)}_skip_day1"
    return skip


baseline_b_policy = skip_day_one(baseline_policy)
"""Baseline B: the baseline rule, with no action on day 1 of every month.
run.json records it as policy "baseline_policy_skip_day1"."""

BACKTEST_COLUMNS: list[str] = [
    "day",
    "as_of",
    "scored",
    "reason",
    "decision",
    "window_start",
    "window_end",
    "label",
    "convention_sensitive",
    "peak_probability",
    "baseline_alert",
    "forecast_peak_mw",
    "forecast_peak_hour",
    "month_to_date_peak_mw",
    "notice_applied",
    "notice_window_start",
    "notice_window_end",
    "cap_applied",
    "events_used_before",
    "uncapped_window_start",
    "uncapped_window_end",
    "cap_count_complete",
    "calibration_kind",
    "calibration_year",
    "calibration_source",
]


def run_backtest(
    data: SenseData,
    fourcp: pd.DataFrame,
    days: Iterable[date],
    cfg: SenseConfig,
    decision_hour: int | None = None,
    convention: Convention = "end",
    policy: Policy = baseline_policy,
    calibrations: Mapping[int, Calibration] | None = None,
) -> pd.DataFrame:
    """Replay ``days`` and score each day's call. One row per day, in the order given.

    ``fourcp`` is the official 4CP table in the shape ``sense.fourcp.load_4cp``
    returns: one row per month, ``interval_time_published`` time-zone aware.
    Every day is checked before any replay: it must be in season, appear once,
    and its month must have exactly one official row.

    Each day: ``replay_day`` runs the decision scan, ``policy`` turns the scan's
    RiskResult into the call, and a scored call is labelled by ``classify`` under
    ``convention``. An unscored day is never passed to ``classify``: its label and
    convention_sensitive are None and its reason is kept.

    ``peak_probability`` and ``baseline_alert`` are the risk score's, whatever the
    policy decided.

    Facility notice (hard check 1): after the policy returns, a scored curtail
    whose window starts less than NOTICE_HOURS after the decision scan becomes
    "stand_by" with a "notice:" reason (``_apply_notice``); ``notice_applied`` is
    True and the blocked window is kept in ``notice_window_start`` /
    ``notice_window_end``. The checker never edits a call, it only blocks it. It
    runs before the cap, so a notice-blocked call never uses a curtail day.

    Monthly cap: days are replayed in date order (rows still come back in the
    order given). Each policy call gets ``events_used``, the curtail days already
    used in that month by the days supplied. After the policy returns, a scored
    curtail call made when ``events_used`` has reached MAX_CURTAIL_DAYS_PER_MONTH
    becomes "stand_by" with a "cap reached" reason, and is labelled as stand_by;
    ``cap_applied`` is True and the blocked window is kept in
    ``uncapped_window_start`` / ``uncapped_window_end``. Only a final curtail
    call uses one of the month's days; stand_by, no_action and unscored days do
    not, and the count starts again each month. The running count includes only
    curtailments on the days supplied, so it may underestimate the real monthly
    usage. Policies can react to events_used, so decisions on partial inputs
    (such as the nine evaluation cases) are hypothetical and may differ from a
    full-season run. Treat them as hypothetical until a full-season run
    confirms them. ``cap_count_complete`` is True only when every earlier
    in-season day of the row's month was supplied.

    Calibration: ``calibrations=None`` (the default) scores every day with cfg's
    sd and bias, exactly as before step 6; those rows have calibration_kind
    "config". SenseConfig does not record which data they came from. Values that
    equal the June 2025 numbers in sense/README.md are a value match, not verified
    provenance; if they came from June 2025 they are later than every 2023-2024
    day. Config-mode results on 2023-2024 days are not forward-time evaluations
    and are not valid evidence for the final results. Pass the mapping from
    ``learn.calibration.leave_one_summer_out_calibrations`` to score each summer
    with the other summer's calibration ("forward" when that summer is earlier,
    "retrospective" when it is later). Every day is checked against the mapping
    before any replay; a 2025 day with a mapping is refused (the holdout run is a
    separate, one-time step). The same mapping goes to every replay_day call.
    """
    days = list(days)
    peaks = _peaks_by_month(fourcp)
    _check_days(days, peaks, cfg)
    if calibrations is not None:
        for day in days:  # refuse a bad mapping before any replay
            scoring_calibration(day, cfg, calibrations)
    complete = _cap_count_complete(days, cfg)

    used: dict[tuple[int, int], int] = {}
    rows: dict[date, dict] = {}
    for day in sorted(days):  # date order, so the running count is right for any input order
        month = (day.year, day.month)
        events_used = used.get(month, 0)
        replay = replay_day(day, data, cfg, decision_hour, calibrations)
        proposed = _call_for(replay, policy, events_used)
        checked, notice_applied = _apply_notice(proposed, replay.as_of)  # hard check 1: notice
        call, cap_applied = _apply_cap(checked, events_used)             # hard check 2: monthly cap
        if call.scored and call.decision == "curtail":
            used[month] = events_used + 1
        outcome = None
        if call.scored:
            outcome = classify(
                call.decision,
                call.window,
                day,
                peak_interval_published=peaks[(day.year, day.month)],
                convention=convention,
            )
        rows[day] = {
            "day": day,
            "as_of": replay.as_of,
            "scored": call.scored,
            "reason": call.reason,
            "decision": call.decision,
            "window_start": None if call.window is None else call.window.start_hour,
            "window_end": None if call.window is None else call.window.end_hour,
            "label": None if outcome is None else outcome.label,
            "convention_sensitive": None if outcome is None else outcome.convention_sensitive,
            "peak_probability": replay.peak_probability,
            "baseline_alert": replay.baseline_alert,
            "forecast_peak_mw": replay.forecast_peak_mw,
            "forecast_peak_hour": replay.forecast_peak_hour,
            "month_to_date_peak_mw": replay.month_to_date_peak_mw,
            "notice_applied": notice_applied,
            "notice_window_start": proposed.window.start_hour if notice_applied else None,
            "notice_window_end": proposed.window.end_hour if notice_applied else None,
            "cap_applied": cap_applied,
            "events_used_before": events_used,
            "uncapped_window_start": checked.window.start_hour if cap_applied else None,
            "uncapped_window_end": checked.window.end_hour if cap_applied else None,
            "cap_count_complete": complete[day],
            "calibration_kind": replay.calibration_kind,
            "calibration_year": replay.calibration_year,
            "calibration_source": replay.calibration_source,
        }
    return pd.DataFrame([rows[day] for day in days], columns=BACKTEST_COLUMNS)


def _peaks_by_month(fourcp: pd.DataFrame) -> dict[tuple[int, int], datetime]:
    """Official 4CP published time keyed by (year, month); refuses a month listed twice."""
    peaks: dict[tuple[int, int], datetime] = {}
    for year, month, published in zip(
        fourcp["year"], fourcp["month"], fourcp["interval_time_published"]
    ):
        key = (int(year), int(month))
        if key in peaks:
            raise ValueError(f"the 4CP table has more than one row for {key[0]}-{key[1]:02d}")
        peaks[key] = pd.Timestamp(published).to_pydatetime()
    return peaks


def _check_days(days: list[date], peaks: dict[tuple[int, int], datetime], cfg: SenseConfig) -> None:
    seen: set[date] = set()
    for day in days:
        if day in seen:
            raise ValueError(f"{day} appears more than once")
        seen.add(day)
        if not scan_times(day, cfg):
            raise ValueError(f"{day} is outside the season; it has no scans")
        if (day.year, day.month) not in peaks:
            raise ValueError(f"no official 4CP row for {day:%Y-%m}")


def _call_for(replay: DayReplay, policy: Policy, events_used: int) -> DayCall:
    """The policy's call for one replayed day. A policy cannot score a day the
    scan could not score."""
    reason = None if replay.result is not None else replay.call.reason
    call = policy(replay.result, reason, events_used)
    if replay.result is None and call.scored:
        raise ValueError(
            f"policy returned a scored call for {replay.day}, which the scan could not score ({reason})"
        )
    return call


def _apply_notice(call: DayCall, as_of) -> tuple[DayCall, bool]:
    """The call once the facility notice is checked, and whether it was blocked.

    The checker never edits a call, it only blocks it: a scored curtail whose
    window starts less than NOTICE_HOURS after ``as_of`` becomes stand_by (no
    window; the caller keeps the blocked window); every other call is returned
    unchanged. In minutes, with ``as_of`` converted to US Central: blocked if
    start_hour*60 < as_of.hour*60 + as_of.minute + NOTICE_HOURS*60."""
    if not (call.scored and call.decision == "curtail"):
        return call, False
    local = pd.Timestamp(as_of)
    if local.tzinfo is None:
        raise ValueError("as_of needs a time zone")
    local = local.tz_convert(CT)
    earliest = local.hour * 60 + local.minute + NOTICE_HOURS * 60
    if call.window.start_hour * 60 >= earliest:
        return call, False
    hour, minute = divmod(earliest, 60)
    reason = (
        f"notice: the facility needs {NOTICE_HOURS} h notice, so a curtail window can start "
        f"at {hour:02d}:{minute:02d} at the earliest, not {call.window.start_hour:02d}:00"
    )
    return DayCall(scored=True, decision="stand_by", reason=reason), True


def _apply_cap(call: DayCall, events_used: int) -> tuple[DayCall, bool]:
    """The final call once the monthly cap is applied, and whether it was.
    A capped call is stand_by with no window (DayCall allows a window only on
    curtail); the caller keeps the blocked window for audit."""
    if not (call.scored and call.decision == "curtail" and events_used >= MAX_CURTAIL_DAYS_PER_MONTH):
        return call, False
    reason = f"cap reached: {events_used} of {MAX_CURTAIL_DAYS_PER_MONTH} curtail days used this month"
    return DayCall(scored=True, decision="stand_by", reason=reason), True


def _cap_count_complete(days: list[date], cfg: SenseConfig) -> dict[date, bool]:
    """For each day: True if every earlier in-season day of its month is in ``days``,
    so the running cap count before it covers the whole month so far.

    In-season days are the days ``scan_times`` gives scans for, the same check
    ``_check_days`` uses. With ``cfg.season_months`` holding whole months, that is
    every earlier calendar day of the month. The first in-season day of a month
    has no earlier days, so it is always True (``all`` of nothing). An earlier day
    whose scan could not be scored has no executable call and uses no ticket, but
    it still counts as supplied."""
    supplied = set(days)
    return {
        day: all(d in supplied for d in (day.replace(day=k) for k in range(1, day.day)) if scan_times(d, cfg))
        for day in days
    }
