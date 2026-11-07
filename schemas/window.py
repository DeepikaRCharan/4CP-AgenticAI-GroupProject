"""An hour range within the daily scan window.

``SCAN_WINDOW_START_HOUR`` and ``SCAN_WINDOW_END_HOUR`` are the single source of
truth for the window; ``sense.config.SenseConfig`` takes its defaults from them.
"""

from pydantic import BaseModel, Field, model_validator

SCAN_WINDOW_START_HOUR = 7  # 7 a.m. US Central
SCAN_WINDOW_END_HOUR = 19  # exclusive: 19 keeps the 18:00-19:00 hour


class TimeWindow(BaseModel):
    """Hours in US Central, 24-hour clock; end_hour is exclusive."""

    start_hour: int = Field(ge=SCAN_WINDOW_START_HOUR, le=SCAN_WINDOW_END_HOUR)
    end_hour: int = Field(ge=SCAN_WINDOW_START_HOUR, le=SCAN_WINDOW_END_HOUR)

    @model_validator(mode="after")
    def _start_before_end(self) -> "TimeWindow":
        if self.start_hour >= self.end_hour:
            raise ValueError("start_hour must be before end_hour")
        return self
