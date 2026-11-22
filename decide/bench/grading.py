"""Grade a final call against an evaluation case in learn/eval_cases.csv.

The code checks in docs/code_checks.md live with the orchestrator
(decide/checks.py); the bench supplies their inputs through
FakeTools.tool_calls() and FakeTools.scan_context().
"""

from __future__ import annotations

from schemas import Call


def grade_call(call: Call | dict, case: dict) -> dict:
    """Grade one final call against an eval case row (learn/eval_cases.csv).

    - no_action cases: no_action or stand_by is correct.
    - curtail (peak) cases: the decision must be curtail, and the window is
      checked against the official 4CP hour under both readings of ERCOT's
      published time (interval end or start).
    """
    call = call if isinstance(call, Call) else Call.model_validate(call)
    expected = case["expected_decision"]
    ok = call.decision == expected or (expected == "no_action" and call.decision == "stand_by")
    covers = None
    if expected == "curtail":
        hours = range(call.window.start_hour, call.window.end_hour)
        covers = {
            "end_convention": call.decision == "curtail" and int(case["must_include_hour_end"]) in hours,
            "start_convention": call.decision == "curtail" and int(case["must_include_hour_start"]) in hours,
        }
    return {
        "case_id": case["case_id"],
        "type": case["type"],
        "expected": expected,
        "decision": call.decision,
        "decision_correct": ok,
        "window_covers_peak": covers,
    }
