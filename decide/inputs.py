"""The scan input each agent receives, as listed under "What you receive".

Inputs are data, sent as JSON in the user message. The prompts themselves stay
exactly as written in decide/prompts/, so their version tags stay meaningful.
"""

import json
from typing import Any

from decide.config import CENTRAL
from decide.models import AnalystDraft, ScanContext
from schemas.case import Case
from schemas.window import SCAN_WINDOW_END_HOUR


def current_hour(case: Case) -> int:
    """The scan hour in US Central, from the risk record's timestamp."""
    return case.risk_record.timestamp.astimezone(CENTRAL).hour


def _common(case: Case, context: ScanContext, round_: int) -> dict[str, Any]:
    now = case.risk_record.timestamp.astimezone(CENTRAL)
    return {
        "current_time": now.isoformat(),
        "current_hour": now.hour,
        "notice_hours": context.notice_hours,
        "review_round": round_,
        "risk_record": case.risk_record.model_dump(mode="json"),
        "data_flags": [flag.model_dump(mode="json") for flag in context.data_flags],
    }


def _as_message(title: str, payload: dict[str, Any], closing: str) -> str:
    return f"{title}\n\n```json\n{json.dumps(payload, indent=2)}\n```\n\n{closing}"


def analyst_input(
    case: Case,
    context: ScanContext,
    *,
    round_: int,
    objections: list[str],
    previous_draft: AnalystDraft | None,
    check_failures: list[str],
) -> str:
    payload = _common(case, context, round_)
    # Must be after the current hour and allow the notice time (checks.check_draft).
    earliest = payload["current_hour"] + max(context.notice_hours, 1)
    payload["earliest_curtail_start_hour"] = earliest if earliest < SCAN_WINDOW_END_HOUR else None
    payload["earlier_calls_today"] = [call.model_dump(mode="json") for call in context.earlier_calls_today]
    payload["curtailment_used"] = context.curtailment_used.model_dump(mode="json")
    payload["skeptic_objections"] = objections
    if previous_draft is not None:
        payload["your_previous_draft"] = previous_draft.model_dump(mode="json")
    if check_failures:
        payload["code_check_failures"] = check_failures

    closing = "Make your call and return it as JSON matching the Call schema."
    if check_failures:
        closing = "Your previous draft failed the code checks listed above. Fix them. " + closing
    if earliest >= SCAN_WINDOW_END_HOUR:
        closing += " A curtail window is no longer possible today with this notice time."
    return _as_message("Scan input:", payload, closing)


def skeptic_input(
    case: Case,
    context: ScanContext,
    *,
    round_: int,
    draft: AnalystDraft,
    earlier_objections: list[str],
    check_failures: list[str],
) -> str:
    payload = _common(case, context, round_)
    payload["draft_call"] = draft.to_call().model_dump(mode="json")
    payload["objection_responses"] = [r.model_dump(mode="json") for r in draft.objection_responses]
    payload["earlier_objections"] = earlier_objections
    if check_failures:
        payload["code_check_failures"] = check_failures

    closing = f"Review the draft call for round {round_} and return JSON matching the Review schema."
    if check_failures:
        closing = "Your previous review failed the code checks listed above. Fix them. " + closing
    return _as_message("Case to review:", payload, closing)
