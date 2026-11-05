"""An hour range within the 7 a.m.-7 p.m. scan window."""

from pydantic import BaseModel, Field, model_validator


class TimeWindow(BaseModel):
    """Hours in US Central, 24-hour clock; end_hour is exclusive."""

    start_hour: int = Field(ge=7, le=19)
    end_hour: int = Field(ge=7, le=19)

    @model_validator(mode="after")
    def _start_before_end(self) -> "TimeWindow":
        if self.start_hour >= self.end_hour:
            raise ValueError("start_hour must be before end_hour")
        return self
