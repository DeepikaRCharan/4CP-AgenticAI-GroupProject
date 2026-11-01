"""The case object the orchestrator opens and the agents fill in (steps 4-6)."""

from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

from schemas.risk_record import RiskRecord
from schemas.window import TimeWindow


class Evidence(BaseModel):
    claim: str
    source: str = Field(description="Tool call or document the claim came from")


class Call(BaseModel):
    """The Analyst's draft call."""

    decision: Literal["curtail", "stand_by", "no_action"]
    window: TimeWindow
    confidence: float = Field(ge=0, le=1)
    dollars_at_stake: float
    evidence: list[Evidence]


class Review(BaseModel):
    """The Skeptic's verdict on the call."""

    verdict: Literal["approve", "revise", "downgrade"]
    objections: list[str] = Field(default_factory=list)
    round: int = Field(ge=0, le=2)


class Case(BaseModel):
    case_id: str
    created_at: AwareDatetime
    risk_record: RiskRecord
    call: Call | None = None
    review: Review | None = None
