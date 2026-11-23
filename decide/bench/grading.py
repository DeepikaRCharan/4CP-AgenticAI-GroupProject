"""Grade a final call against an evaluation case in learn/eval_cases.csv.

The code checks in docs/code_checks.md live with the orchestrator
(decide/checks.py); the bench supplies their inputs through
FakeTools.tool_calls() and FakeTools.scan_context().
"""

from __future__ import annotations

from schemas import Call


def required_hours(case: dict) -> list[int]:
    """Hours a curtail window must cover to agree with a peak case: the 4CP hour
    under the interval-end reading, plus the start reading's hour when the case's
    ``hour_depends_on_convention`` is true. Empty for a no_action case.

    The same rule as ``eval_cases`` in learn/run.py, so the agents and the
    baseline are graded alike."""
    if case["expected_decision"] != "curtail":
        return []
    hours = {int(case["must_include_hour_end"])}
    if str(case.get("hour_depends_on_convention", "")).strip().lower() == "true":
        hours.add(int(case["must_include_hour_start"]))
    return sorted(hours)


def grade_call(call: Call | dict, case: dict) -> dict:
    """Grade one final call against an eval case row (learn/eval_cases.csv).

    - ``agrees``: the headline grade, the same rule the baseline backtest uses
      (learn/run.py). A no_action case agrees with no_action or stand_by. A peak
      case agrees only with curtail over a window covering every
      ``required_hours`` hour (``window_ok``).
    - ``decision_correct``: the decision alone (stand_by counts on a no_action case).
    - ``window_covers_peak``: on a peak case, whether the window covers the 4CP
      hour under each reading of ERCOT's published time (interval end or start).
    """
    call = call if isinstance(call, Call) else Call.model_validate(call)
    expected = case["expected_decision"]
    ok = call.decision == expected or (expected == "no_action" and call.decision == "stand_by")
    need = required_hours(case)
    covers = window_ok = None
    if expected == "curtail":
        start, end = call.window.start_hour, call.window.end_hour
        covers = {
            "end_convention": call.decision == "curtail" and start <= int(case["must_include_hour_end"]) < end,
            "start_convention": call.decision == "curtail" and start <= int(case["must_include_hour_start"]) < end,
        }
        window_ok = call.decision == "curtail" and all(start <= h < end for h in need)
    return {
        "case_id": case["case_id"],
        "type": case["type"],
        "expected": expected,
        "decision": call.decision,
        "agrees": window_ok if expected == "curtail" else ok,
        "decision_correct": ok,
        "required_hours": need,
        "window_ok": window_ok,
        "window_covers_peak": covers,
    }
