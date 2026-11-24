"""Decide-stage models that are not hand-off contracts.

The hand-off contracts (Case, Call, Review) live in ``schemas/``. These models
cover what only the orchestrator needs: the Analyst's raw output, the inputs a
scan hands to the agents, and the trace of each agent run.
"""

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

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

    Keeping ``objection_responses`` here, and in the trace, is intentional:
    they explain how a call got through review, but they are not part of the
    hand-off contract, so ``Call`` in ``schemas/case.py`` stays as it is (no
    schema PR). The case stores only the ``Call`` part (``to_call``).
    """

    objection_responses: list[ObjectionResponse] = Field(default_factory=list)

    def to_call(self) -> Call:
        return Call.model_validate(self.model_dump(exclude={"objection_responses"}))


class CurtailmentUsed(BaseModel):
    """Curtailment the facility has already done, in hours."""

    month_hours: float = Field(ge=0)
    summer_hours: float = Field(ge=0)


class ScanContext(BaseModel):
    """Everything a scan hands the agents besides the case itself.

    In a replay (bench case or backtest), set ``scan_label``, ``month`` and
    ``day_type``: the agents then get the masked label ("D0 07:00") instead of
    the real date and time, so a model cannot recognise a famous ERCOT day.
    """

    notice_hours: int = Field(ge=0, description="Facility notice time, whole hours")
    curtailment_used: CurtailmentUsed
    events_used_this_month: int = Field(default=0, ge=0, description="Curtail days used this month")
    events_left_this_month: int = Field(
        ge=0, description="Curtail days left this month under the facility's cap (one curtail day is one event)"
    )
    earlier_calls_today: list[Call] = Field(default_factory=list)
    data_flags: list[DataFlag] = Field(default_factory=list)
    scan_label: str | None = Field(default=None, description='Masked scan time for replays, e.g. "D0 09:00"')
    month: str | None = Field(default=None, description='Month name for replays, e.g. "July"')
    day_type: Literal["weekday", "weekend"] | None = None

    @model_validator(mode="after")
    def _masked_scan_is_complete(self) -> "ScanContext":
        if self.scan_label is not None and (self.month is None or self.day_type is None):
            raise ValueError("a masked scan needs scan_label, month and day_type together")
        return self

    @property
    def curtailed_earlier_today(self) -> bool:
        """Today is already a curtail event, so a revised window today is not a new one."""
        return any(call.decision == "curtail" for call in self.earlier_calls_today)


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
    model: str | None = Field(
        default=None, description="The model that actually answered; a refusal fallback can switch it"
    )
    tool_calls: list[ToolCall]
    output: dict[str, Any] | None = None
    failures: list[str] = Field(default_factory=list)
