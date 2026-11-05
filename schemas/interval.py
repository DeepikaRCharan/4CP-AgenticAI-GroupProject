"""One hour of grid data, as produced by the ingest step (step 2)."""

from pydantic import AwareDatetime, BaseModel, Field, field_validator


class IntervalRow(BaseModel):
    """One hourly interval, 7 a.m.-7 p.m. US Central, June-Sept."""

    timestamp: AwareDatetime = Field(description="Hour start, US Central")
    actual_load_mw: float = Field(ge=0)
    forecast_load_mw: float = Field(ge=0)
    forecast_issued_at: AwareDatetime
    wind_mw: float = Field(ge=0)
    solar_mw: float = Field(ge=0)
    net_load_mw: float = Field(description="Load minus wind and solar")
    temp_f: float
    month_to_date_peak_mw: float = Field(ge=0)

    @field_validator("timestamp")
    @classmethod
    def _on_the_hour(cls, v: AwareDatetime) -> AwareDatetime:
        if v.minute or v.second or v.microsecond:
            raise ValueError("timestamp must be an hour start")
        return v
