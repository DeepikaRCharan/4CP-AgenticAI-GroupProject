"""Output of the risk score (step 3), one per hourly scan."""

from pydantic import AwareDatetime, BaseModel, Field

from schemas.window import TimeWindow


class RiskRecord(BaseModel):
    timestamp: AwareDatetime = Field(description="Scan time, US Central")
    peak_probability: float = Field(ge=0, le=1)
    likely_window: TimeWindow
    top_drivers: list[str] = Field(min_length=3, max_length=3)
    baseline_alert: bool


class RiskResult(BaseModel):
    """The RiskRecord plus the working behind it, for explanations."""

    record: RiskRecord
    method: str
    features: dict[str, float | str | bool | None]
    reasons: list[str]
