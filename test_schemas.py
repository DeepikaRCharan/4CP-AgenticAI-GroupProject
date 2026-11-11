from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from schemas import Case, IntervalRow, RiskRecord, TimeWindow

CT = ZoneInfo("America/Chicago")


def make_risk_record() -> RiskRecord:
    return RiskRecord(
        timestamp=datetime(2025, 8, 20, 14, tzinfo=CT),
        peak_probability=0.72,
        likely_window=TimeWindow(start_hour=16, end_hour=18),
        top_drivers=["forecast above MTD peak", "high net load", "102 F in Houston"],
        baseline_alert=True,
    )


def test_interval_row():
    row = IntervalRow(
        timestamp=datetime(2025, 8, 20, 15, tzinfo=CT),
        actual_load_mw=84_500,
        forecast_load_mw=85_200,
        forecast_issued_at=datetime(2025, 8, 20, 6, tzinfo=CT),
        wind_mw=6_100,
        solar_mw=21_400,
        net_load_mw=57_000,
        temp_f=101.5,
        month_to_date_peak_mw=84_900,
    )
    assert row.net_load_mw == 57_000


@pytest.mark.parametrize("start, end", [(18, 16), (16, 16)])
def test_time_window_rejects_start_not_before_end(start, end):
    with pytest.raises(ValidationError):
        TimeWindow(start_hour=start, end_hour=end)


def test_risk_record():
    assert make_risk_record().peak_probability == 0.72
    with pytest.raises(ValidationError):
        RiskRecord(**{**make_risk_record().model_dump(), "top_drivers": ["only one"]})


def test_case():
    case = Case(
        case_id="2025-08-20-14",
        created_at=datetime(2025, 8, 20, 14, 5, tzinfo=CT),
        operating_day=date(2025, 8, 20),
        risk_record=make_risk_record(),
        call={
            "decision": "curtail",
            "window": {"start_hour": 16, "end_hour": 18},
            "confidence": 0.7,
            "dollars_at_stake": 120_000,
            "evidence": [{"claim": "Forecast 85.2 GW vs MTD peak 84.9 GW", "source": "get_forecast"}],
        },
        review={"verdict": "approve", "objections": [], "round": 1},
    )
    assert case.call.decision == "curtail"
    assert Case(case_id="x", created_at=case.created_at, operating_day=case.operating_day, risk_record=case.risk_record).call is None


def make_case_fields() -> dict:
    return {
        "case_id": "2025-08-20-14",
        "created_at": datetime(2025, 8, 20, 14, 5, tzinfo=CT),
        "operating_day": date(2025, 8, 20),
        "risk_record": make_risk_record(),
    }


FINAL_CALL = {
    "decision": "curtail",
    "window": {"start_hour": 16, "end_hour": 18},
    "confidence": 0.7,
    "dollars_at_stake": 120_000,
    "evidence": [{"claim": "Forecast 85.2 GW vs MTD peak 84.9 GW", "source": "get_forecast"}],
}


def test_case_with_final_call_and_em_response():
    case = Case(
        **make_case_fields(),
        final_call=FINAL_CALL,
        delivered_at=datetime(2025, 8, 20, 14, 10, tzinfo=CT),
        em_response={"action": "followed", "responded_at": datetime(2025, 8, 20, 14, 30, tzinfo=CT)},
    )
    assert case.final_call.decision == "curtail"
    assert case.delivered_at.hour == 14
    assert case.em_response.action == "followed"


def test_case_rejects_invalid_em_response_action():
    with pytest.raises(ValidationError):
        Case(**make_case_fields(), final_call=FINAL_CALL, em_response={"action": "ignored"})


def test_case_rejects_missing_operating_day():
    fields = make_case_fields()
    del fields["operating_day"]
    with pytest.raises(ValidationError):
        Case(**fields)