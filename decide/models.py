"""Decide-stage models that are not hand-off contracts.

The hand-off contracts (Case, Call, Review) live in ``schemas/``. These models
cover what only the orchestrator needs: the Analyst's raw output, the inputs a
scan hands to the agents, and the trace of each agent run.
"""

from typing import Any, Literal

from pydantic import BaseModel, Field

from schemas.case import Call
from schemas.snapshot import DataFlag

Outcome = Literal["approved", "downgraded", "capped", "analyst_failed", "skeptic_failed"]


class ObjectionResponse(BaseModel):
    """The Analyst's answer to one Skeptic objection."""

    objection: str
    response: Literal["accept", "rebut"]
    reason: str


class AnalystDraft(Call):
    """What the Analyst returns: a Call plus its answers to the Skeptic.

    ``Call`` has no ``objection_responses`` field yet (open item on PR #7), so
    the orchestrator keeps the answers in the trace and stores only the
    ``Call`` part on the case. Drop this class once the field is in
    ``schemas/case.py``.
    """

    objection_responses: list[ObjectionResponse] = Field(default_factory=list)

    def to_call(self) -> Call:
        return Call.model_validate(self.model_dump(exclude={"objection_responses"}))


class CurtailmentUsed(BaseModel):
    """Curtailment the facility has already done, in hours."""

    month_hours: float = Field(ge=0)
    summer_hours: float = Field(ge=0)


class ScanContext(BaseModel):
    """Everything a scan hands the agents besides the case itself."""

    notice_hours: int = Field(ge=0, description="Facility notice time, whole hours")
    curtailment_used: CurtailmentUsed
    earlier_calls_today: list[Call] = Field(default_factory=list)
    data_flags: list[DataFlag] = Field(default_factory=list)


class ToolCall(BaseModel):
    """One tool call an agent made, for the evidence check and the trace."""

    name: str
    input: dict[str, Any]
    ok: bool


class AgentRun(BaseModel):
    """One Analyst or Skeptic run, kept in the case trace."""

    agent: Literal["analyst", "skeptic"]
    round: int
    attempt: int
    prompt_version: str
    tool_calls: list[ToolCall]
    output: dict[str, Any] | None = None
    failures: list[str] = Field(default_factory=list)
