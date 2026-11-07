"""What the Sense stage knew at one point in time (steps 1-2).

A snapshot holds the completed in-window hours this month, forecasts for the hours
still ahead today, data-quality flags, and the newest publish time used per dataset.
"""

from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

from schemas.interval import IntervalRow

FlagKind = Literal[
    "missing",  # expected data not published by as_of (or ever, in a pull report)
    "late",  # published, but after the expected delay (pull report only)
    "duplicate",  # the same interval and publish time appears twice
    "invalid",  # a value the hand-off schema rejects (e.g. negative MW)
    "stale",  # the newest forecast known at as_of is older than the threshold
    "partial_weather",  # some load centers have no temperature for an hour
    "no_month_peak",  # nothing published yet for this month
    "hourly_only",  # 15-minute data asked for but the source is hourly
]


class DataFlag(BaseModel):
    """A data-quality problem. Sense flags gaps; it never fills them."""

    kind: FlagKind
    dataset: str
    interval_start: AwareDatetime | None = None
    detail: str


class ForecastRow(BaseModel):
    """What was forecast, as of the snapshot time, for one hour ahead."""

    timestamp: AwareDatetime = Field(description="Hour start, US Central")
    forecast_load_mw: float = Field(ge=0)
    load_forecast_issued_at: AwareDatetime
    wind_forecast_mw: float | None = Field(default=None, ge=0)
    wind_forecast_issued_at: AwareDatetime | None = None
    solar_forecast_mw: float | None = Field(default=None, ge=0)
    solar_forecast_issued_at: AwareDatetime | None = None
    net_load_forecast_mw: float | None = None
    temp_forecast_f: dict[str, float] = Field(default_factory=dict, description="By load center")
    temp_forecast_issued_at: AwareDatetime | None = None


class Load15Row(BaseModel):
    """One 15-minute ERCOT system load reading (live mode only)."""

    interval_start: AwareDatetime
    actual_load_mw: float = Field(ge=0)
    published_at: AwareDatetime


class Snapshot(BaseModel):
    """Everything Sense knew at ``as_of``, and nothing published later."""

    as_of: AwareDatetime
    intervals: list[IntervalRow] = Field(description="Completed in-window hours this month")
    forecast_today: list[ForecastRow] = Field(description="In-window hours still ahead today")
    load_15min: list[Load15Row] = Field(default_factory=list)
    month_to_date_peak_mw: float | None = None
    month_to_date_peak_at: AwareDatetime | None = None
    known_through: dict[str, AwareDatetime | None] = Field(
        default_factory=dict, description="Newest publish time used, per dataset"
    )
    flags: list[DataFlag] = Field(default_factory=list)
