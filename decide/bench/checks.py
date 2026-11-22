"""Bench checks: the code rules in docs/code_checks.md, and grading against
learn/eval_cases.csv.

The checks return a list of problems (empty = passes), so a bench run can show
every rule a draft broke, not just the first.
"""

from __future__ import annotations

import json

from pydantic import ValidationError

from decide.bench.tools import GRID_DATA_TOOLS, TOOL_NAMES, FakeTools
from schemas import Call, Review


def _parse(raw: str | dict) -> dict:
    return json.loads(raw) if isinstance(raw, str) else dict(raw)


def _first_error(exc: ValidationError) -> str:
    err = exc.errors()[0]
    where = ".".join(str(p) for p in err["loc"]) or "output"
    return f"{where}: {err['msg']}"


def check_analyst_call(
    raw: str | dict,
    tools: FakeTools,
    current_hour: int,
    objections: list[str] | None = None,
) -> list[str]:
    """'After the Analyst, before the Skeptic' rules from docs/code_checks.md."""
    try:
        data = _parse(raw)
        call = Call.model_validate(data)
    except (ValueError, ValidationError) as exc:
        detail = _first_error(exc) if isinstance(exc, ValidationError) else str(exc)
        return [f"Output does not parse as Call ({detail})"]

    problems = []
    called = tools.called()
    notice = int(tools.facility["notice_hours"])
    if call.decision == "curtail":
        if call.window.start_hour <= current_hour:
            problems.append(f"Window starts at {call.window.start_hour}:00, not after the current hour ({current_hour}:00)")
        if call.window.start_hour < current_hour + notice:
            problems.append(f"Window starts at {call.window.start_hour}:00, inside the {notice}-hour notice time")
        if not called & GRID_DATA_TOOLS or "find_similar_days" not in called:
            problems.append("Curtail is not grounded: the run must call a grid-data tool and find_similar_days")

    for i, ev in enumerate(call.evidence, 1):
        named = {t for t in TOOL_NAMES if t in ev.source}
        if not named:
            problems.append(f"Evidence {i} cites {ev.source!r}, which names no tool")
        elif named - called:
            problems.append(f"Evidence {i} cites {sorted(named - called)}, not called in this run")

    if objections:
        responses = data.get("objection_responses") or []
        if len(responses) != len(objections):
            problems.append(f"{len(objections)} objection(s) but {len(responses)} response(s)")
        for i, r in enumerate(responses, 1):
            if not str((r or {}).get("reason", "")).strip():
                problems.append(f"Objection response {i} has no reason")
    return problems


def check_review(raw: str | dict, draft_decision: str) -> list[str]:
    """'After the Skeptic' rules that depend only on the review and the draft.
    Setting the true round and capping the loop are the orchestrator's job."""
    try:
        review = Review.model_validate(_parse(raw))
    except (ValueError, ValidationError) as exc:
        detail = _first_error(exc) if isinstance(exc, ValidationError) else str(exc)
        return [f"Output does not parse as Review ({detail})"]
    problems = []
    if review.verdict == "approve" and review.objections:
        problems.append("Approve must have no objections")
    if review.verdict in ("revise", "downgrade") and not review.objections:
        problems.append(f"{review.verdict.capitalize()} needs at least one objection")
    if review.verdict == "downgrade" and draft_decision != "curtail":
        problems.append(f"Downgrade is only allowed on a curtail draft, not {draft_decision}")
    return problems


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
