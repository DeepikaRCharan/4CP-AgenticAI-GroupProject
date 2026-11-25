"""Code checks for the Decide stage (docs/code_checks.md).

The prompts describe these rules; these functions make them true. Each check
returns a list of plain-language failures, empty when the output passes, so the
failures can be sent back to the agent as specific, fixable feedback.

Schema checks ("Output fits the schema") happen when the agent's JSON is
parsed into ``AnalystDraft`` or ``Review`` (see ``decide.agent``).
"""

import re
from collections.abc import Collection

from decide.models import AnalystDraft
from decide.tools import GRID_TOOLS
from schemas.case import Review


def _names_tool(source: str, tools: Collection[str]) -> bool:
    return any(re.search(rf"\b{re.escape(tool)}\b", source) for tool in tools)


def check_draft(
    draft: AnalystDraft,
    *,
    current_hour: int,
    notice_hours: int,
    tools_called: Collection[str],
    objections: list[str],
    events_left_this_month: int,
    curtailed_earlier_today: bool,
) -> list[str]:
    """Checks after the Analyst, before the Skeptic sees the draft."""
    failures = []
    curtail = draft.decision == "curtail"
    start = draft.window.start_hour

    # Hard cap: at most max_events_per_month curtail days. A new window on a day
    # that already has a curtail revises that day's event; it is not a new one.
    if curtail and events_left_this_month <= 0 and not curtailed_earlier_today:
        failures.append(
            "Monthly cap: no curtail days are left this month, so a curtail call "
            "on a new day is not allowed."
        )

    if curtail and start <= current_hour:
        failures.append(
            f"Window not in the past: the curtail window starts at {start}:00, "
            f"but the current hour is {current_hour}:00."
        )
    if curtail and start < current_hour + notice_hours:
        failures.append(
            f"Notice time allowed: the facility needs {notice_hours} h notice, so a curtail "
            f"window can start at {current_hour + notice_hours}:00 at the earliest, not {start}:00."
        )

    for item in draft.evidence:
        if not _names_tool(item.source, tools_called):
            failures.append(
                f"Claims cite real calls: the source '{item.source}' does not name a tool "
                f"called in this run (called: {', '.join(sorted(tools_called)) or 'none'})."
            )

    if curtail:
        if not draft.evidence:
            failures.append("Curtail is grounded: a curtail call needs at least one evidence item.")
        if not GRID_TOOLS & set(tools_called):
            failures.append("Curtail is grounded: a curtail call needs a grid-data tool call first.")
        if "find_similar_days" not in tools_called:
            failures.append("Curtail is grounded: a curtail call needs a find_similar_days call first.")

    if objections:
        responses = draft.objection_responses
        if len(responses) != len(objections):
            failures.append(
                f"Every objection answered: the Skeptic raised {len(objections)} objection(s), "
                f"but the draft has {len(responses)} response(s)."
            )
        if any(not response.reason.strip() for response in responses):
            failures.append("Every objection answered: each response needs a reason.")

    return failures


def check_review(review: Review, draft: AnalystDraft) -> list[str]:
    """Checks after the Skeptic. The round number is set by code, not checked."""
    failures = []
    if review.verdict == "approve" and review.objections:
        failures.append("Objections match verdict: an approve verdict must have no objections.")
    if review.verdict in ("revise", "downgrade") and not review.objections:
        failures.append(f"Objections match verdict: a {review.verdict} verdict needs at least one objection.")
    if review.verdict == "downgrade" and draft.decision != "curtail":
        failures.append(
            f"Downgrade only from curtail: the draft is {draft.decision}; use revise instead."
        )
    return failures
