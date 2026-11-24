"""The Analyst, Skeptic and finalize nodes of the Decide graph (steps 5-6).

Each node takes the graph state and returns updates, including ``next_step``:
which node runs next depends on what the node just found (a failed check, a
revise verdict, the round cap). ``decide.graph`` wires the nodes into LangGraph;
the logic lives here so it can be tested without LangGraph installed.

Flow (docs/code_checks.md, design_decisions.md "Skeptic and the review loop"):

    analyst --checks fail--> analyst (up to MAX_ANALYST_ATTEMPTS), then finalize
    analyst --checks pass--> skeptic
    skeptic --checks fail--> skeptic (up to MAX_SKEPTIC_ATTEMPTS), then finalize
    skeptic --approve / downgrade--> finalize
    skeptic --revise, round < 2--> analyst (next round)
    skeptic --revise, round 2--> finalize (capped: stand_by)

The graph never sets ``delivered_at`` and never sends anything: only the
delivery code (step 7) does that.
"""

import operator
from collections.abc import Callable
from typing import Annotated, Any, Literal, TypedDict

from decide.agent import AgentResult, run_agent
from decide.checks import check_draft, check_review
from decide.config import MAX_ANALYST_ATTEMPTS, MAX_REVIEW_ROUND, MAX_SKEPTIC_ATTEMPTS, DecideSettings
from decide.inputs import analyst_input, current_hour, skeptic_input
from decide.models import AgentRun, AnalystDraft, Outcome, ScanContext
from decide.prompts import Prompt
from decide.tools import Toolbox
from schemas.case import Call, Case, Evidence, Review

NextStep = Literal["analyst", "skeptic", "finalize", "end"]


class DecideState(TypedDict, total=False):
    case: Case
    context: ScanContext
    round: int
    analyst_attempt: int
    skeptic_attempt: int
    draft: AnalystDraft | None
    draft_failures: list[str]
    review_failures: list[str]
    objections: list[str]
    analyst_tools_called: list[str]
    outcome: Outcome
    next_step: NextStep
    trace: Annotated[list[AgentRun], operator.add]


def initial_state(case: Case, context: ScanContext) -> DecideState:
    return DecideState(
        case=case,
        context=context,
        round=0,
        analyst_attempt=0,
        skeptic_attempt=0,
        draft=None,
        draft_failures=[],
        review_failures=[],
        objections=[],
        analyst_tools_called=[],
        trace=[],
    )


AgentRunner = Callable[..., AgentResult]


class DecideNodes:
    """The node functions, bound to a model client, toolbox and prompts."""

    def __init__(
        self,
        *,
        client: Any,
        toolbox: Toolbox,
        analyst_prompt: Prompt,
        skeptic_prompt: Prompt,
        settings: DecideSettings,
        runner: AgentRunner = run_agent,
    ):
        self.client = client
        self.toolbox = toolbox
        self.analyst_prompt = analyst_prompt
        self.skeptic_prompt = skeptic_prompt
        self.settings = settings
        self.runner = runner

    def analyst(self, state: DecideState) -> dict[str, Any]:
        case, context = state["case"], state["context"]
        round_ = state["round"]
        attempt = state["analyst_attempt"] + 1
        objections = state["objections"]

        user_text = analyst_input(
            case,
            context,
            round_=round_,
            objections=objections,
            previous_draft=state["draft"],
            check_failures=state["draft_failures"],
        )
        result = self.runner(
            self.client, self.settings, self.analyst_prompt, user_text, self.toolbox, AnalystDraft
        )
        called = sorted(set(state["analyst_tools_called"]) | {c.name for c in result.tool_calls if c.ok})

        if result.output is None:
            failures = [result.error or "The Analyst returned no draft."]
        else:
            failures = check_draft(
                result.output,
                current_hour=current_hour(case),
                notice_hours=context.notice_hours,
                tools_called=called,
                objections=objections,
                events_left_this_month=context.events_left_this_month,
                curtailed_earlier_today=context.curtailed_earlier_today,
            )

        update: dict[str, Any] = {
            "analyst_attempt": attempt,
            "analyst_tools_called": called,
            "draft_failures": failures,
            "trace": [
                AgentRun(
                    agent="analyst",
                    round=round_,
                    attempt=attempt,
                    prompt_version=self.analyst_prompt.version,
                    model=result.model,
                    tool_calls=result.tool_calls,
                    output=result.output.model_dump(mode="json") if result.output else None,
                    failures=failures,
                )
            ],
        }
        if result.output is not None:
            update["draft"] = result.output

        if not failures:
            update.update(
                case=case.model_copy(update={"call": result.output.to_call()}),
                skeptic_attempt=0,
                review_failures=[],
                next_step="skeptic",
            )
        elif attempt < MAX_ANALYST_ATTEMPTS:
            update["next_step"] = "analyst"
        else:
            update.update(outcome="analyst_failed", next_step="finalize")
        return update

    def skeptic(self, state: DecideState) -> dict[str, Any]:
        case, context = state["case"], state["context"]
        round_ = state["round"]
        attempt = state["skeptic_attempt"] + 1
        draft = state["draft"]
        if draft is None:  # unreachable through the graph; guards direct calls
            raise ValueError("The Skeptic needs a draft that passed the code checks")

        user_text = skeptic_input(
            case,
            context,
            round_=round_,
            draft=draft,
            earlier_objections=state["objections"],
            check_failures=state["review_failures"],
        )
        result = self.runner(self.client, self.settings, self.skeptic_prompt, user_text, self.toolbox, Review)

        review: Review | None = None
        if result.output is None:
            failures = [result.error or "The Skeptic returned no review."]
        else:
            review = result.output.model_copy(update={"round": round_})  # code sets the true round
            failures = check_review(review, draft)

        update: dict[str, Any] = {
            "skeptic_attempt": attempt,
            "review_failures": failures,
            "trace": [
                AgentRun(
                    agent="skeptic",
                    round=round_,
                    attempt=attempt,
                    prompt_version=self.skeptic_prompt.version,
                    model=result.model,
                    tool_calls=result.tool_calls,
                    output=review.model_dump(mode="json") if review else None,
                    failures=failures,
                )
            ],
        }

        if failures:
            if attempt < MAX_SKEPTIC_ATTEMPTS:
                update["next_step"] = "skeptic"
            else:
                update.update(outcome="skeptic_failed", next_step="finalize")
            return update

        update["case"] = case.model_copy(update={"review": review})
        if review.verdict == "approve":
            update.update(outcome="approved", next_step="finalize")
        elif review.verdict == "downgrade":
            update.update(outcome="downgraded", next_step="finalize")
        elif round_ < MAX_REVIEW_ROUND:
            update.update(
                round=round_ + 1,
                objections=review.objections,
                analyst_attempt=0,
                draft_failures=[],
                next_step="analyst",
            )
        else:
            update.update(outcome="capped", next_step="finalize")
        return update

    def finalize(self, state: DecideState) -> dict[str, Any]:
        case = state["case"]
        outcome = state["outcome"]
        draft = state["draft"]

        if outcome == "approved":
            final = draft.to_call()
        elif outcome == "analyst_failed":
            final = self._fallback_call(case, draft, state["draft_failures"])
        else:  # downgraded, capped, skeptic_failed: "Not sure yet", never quashed
            final = draft.to_call().model_copy(update={"decision": "stand_by"})

        return {"case": case.model_copy(update={"final_call": final}), "next_step": "end"}

    @staticmethod
    def _fallback_call(case: Case, draft: AnalystDraft | None, failures: list[str]) -> Call:
        """A stand_by call when no draft passed the code checks."""
        reason = "; ".join(failures) or "no draft"
        return Call(
            decision="stand_by",
            window=case.risk_record.likely_window,
            confidence=0.0,
            dollars_at_stake=draft.dollars_at_stake if draft else 0.0,
            evidence=[
                Evidence(
                    claim=f"No Analyst draft passed the code checks after {MAX_ANALYST_ATTEMPTS} attempts: {reason}",
                    source="orchestrator",
                )
            ],
        )
