"""What the agents are sent: masked in replays, real time only in live scans."""

import json
import re
from datetime import datetime

import pytest
from pydantic import ValidationError

from decide.config import CENTRAL
from decide.inputs import analyst_input, skeptic_input
from decide.tests.conftest import make_case, make_context, make_draft
from schemas.snapshot import DataFlag

FLAG = DataFlag(
    kind="stale",
    dataset="load_forecast",
    interval_start=datetime(2025, 7, 30, 6, tzinfo=CENTRAL),
    detail="Forecast issued D0 05:30, older than expected",
)
MASKED = dict(scan_label="D0 09:00", month="July", day_type="weekday", data_flags=[FLAG])


def payload(message: str) -> dict:
    return json.loads(message.split("```json\n", 1)[1].split("\n```", 1)[0])


def both_inputs(context):
    case = make_case(hour=9)
    common = dict(round_=0, check_failures=[])
    return [
        analyst_input(case, context, objections=[], previous_draft=None, **common),
        skeptic_input(case, context, draft=make_draft(), earlier_objections=[], **common),
    ]


def test_replay_inputs_carry_no_real_date():
    for message in both_inputs(make_context(**MASKED)):
        assert not re.search(r"20\d\d", message), "a year leaked into the agent input"
        data = payload(message)
        assert data["scan"] == "D0 09:00" and data["month"] == "July" and data["day_type"] == "weekday"
        assert data["current_hour"] == 9
        assert "current_time" not in data and "timestamp" not in data["risk_record"]
        assert "interval_start" not in data["data_flags"][0]


def test_live_inputs_keep_the_real_time():
    data = payload(both_inputs(make_context())[0])
    assert data["current_time"].startswith("2025-07-30T09:00")
    assert "timestamp" in data["risk_record"]


def test_masked_scan_needs_month_and_day_type():
    with pytest.raises(ValidationError, match="masked scan"):
        make_context(scan_label="D0 09:00")


def test_analyst_and_skeptic_see_curtail_days_left():
    for message in both_inputs(make_context(events_used_this_month=2, events_left_this_month=1)):
        data = payload(message)
        assert data["events_used_this_month"] == 2 and data["events_left_this_month"] == 1
