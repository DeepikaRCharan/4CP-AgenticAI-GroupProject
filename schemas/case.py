"""The case object the orchestrator opens and the agents fill in (steps 4-6)."""

from datetime import date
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


class EMResponse(BaseModel):
    """What the energy manager did with the final call."""

    action: Literal["followed", "overrode", "no_response"]
    responded_at: AwareDatetime | None = None
    note: str | None = None


class Case(BaseModel):
    case_id: str
    created_at: AwareDatetime
    operating_day: date = Field(description="The ERCOT day this case is about (Central Time)")
    risk_record: RiskRecord
    call: Call | None = None              # Analyst's draft
    review: Review | None = None          # Skeptic's verdict
    final_call: Call | None = Field(
        default=None,
        description=(
            "What actually went to the energy manager. "
            'A Skeptic downgrade is stored as final_call.decision = "stand_by".'
        ),
    )
    delivered_at: AwareDatetime | None = Field(
        default=None,
        description=(
            "When delivery sent final_call to the energy manager; empty if it was never sent. "
            "With several cases a day, the day's final call is the one with the latest "
            "delivered_at before the peak."
        ),
    )
    em_response: EMResponse | None = None # Stays empty in backtests