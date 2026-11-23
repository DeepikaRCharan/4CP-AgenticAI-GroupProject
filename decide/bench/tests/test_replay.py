"""Replay toolbox: any day, any scan hour, same guarantees as the scenario files. Offline."""

import json
import re
from dataclasses import replace
from datetime import date

import pandas as pd
import pytest

from decide.bench.replay import ReplayData, combine
from sense.config import CT
from sense.tests.synthetic import make_data

YEAR_OR_DATE = re.compile(r"\b(?:19|20)\d{2}\b|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4}")
VISIBLE = ("case_id", "scan", "risk_record", "context", "tools")


def _strings(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)
    elif isinstance(obj, str):
        yield obj


def _two_summers():
    """SYNTHETIC: 1-12 July 2024 and 1-12 July 2025. Each day's actual load is
    bumped by a different amount, so the forecast error varies and sd > 0."""
    data = combine(make_data(date(2024, 7, 1), 12), make_data(date(2025, 7, 1), 12))
    bump = data.actual_load["interval_start"].dt.day * 137 % 900
    return replace(data, actual_load=data.actual_load.assign(actual_load_mw=data.actual_load["actual_load_mw"] + bump))


@pytest.fixture(scope="module")
def replay():
    return ReplayData(_two_summers())


def test_toolbox_for_any_day_and_scan_hour(replay):
    tools = replay.toolbox(date(2025, 7, 10), hour=9)
    sc = tools.scenario
    assert sc["scan"] == {"label": "D0 09:00", "current_hour": 9, "month": "July", "day_type": "weekday"}
    assert [r["hour"] for r in sc["tools"]["get_forecast"]] == [f"D0 {h:02d}:00" for h in range(9, 19)]
    assert all(int(r["load_issued"].split()[1][:2]) <= 9 for r in sc["tools"]["get_forecast"])
    assert not [s for s in _strings({k: sc[k] for k in VISIBLE}) if YEAR_OR_DATE.search(s)]
    assert json.loads(tools.call("get_month_peak", {}))["completed_days_this_month"] == 9


def test_history_includes_last_summer_with_its_published_4cp(replay):
    cands = replay.toolbox(date(2025, 7, 10)).scenario["tools"]["similar_day_candidates"]
    last_summer = [c for c in cands if int(c["day"][1:]) < -300]
    this_summer = [c for c in cands if int(c["day"][1:]) > -300]
    assert len(last_summer) == 12 and len(this_summer) == 9
    # ERCOT's July 2024 4CP was 2024-07-01, published 2024-11-25: known by July 2025.
    assert sum(c["official_4cp"] is True for c in last_summer) == 1
    assert all(c["official_4cp"] == "not published yet" for c in this_summer)


def test_a_day_is_never_calibrated_on_its_own_summer(replay):
    assert replay.calibration_for(2025)["summers"] == [2024]
    assert replay.calibration_for(2024)["summers"] == [2025]
    assert replay.toolbox(date(2025, 7, 5)).scenario["meta"]["calibration"]["summers"] == [2024]


def test_calibration_summers_keep_a_holdout_out_of_calibration():
    rd = ReplayData(_two_summers(), calibration_summers=[2024])
    assert rd.calibration_for(2025)["summers"] == [2024]
    with pytest.raises(ValueError, match="no summer other than 2024"):
        rd.calibration_for(2024)


def test_fixed_calibrations_are_used_as_given():
    fixed = {"summers": [2023], "sd_mw": 1500.0, "bias_mw": -100.0, "n_days": 0}  # SYNTHETIC
    rd = ReplayData(_two_summers(), calibrations={2025: fixed})
    assert rd.toolbox(date(2025, 7, 5)).scenario["tools"]["get_risk_score"]["forecast_error_sd_mw"] == 1500.0


def test_toolbox_at_reads_a_scan_timestamp(replay):
    a = replay.toolbox_at(pd.Timestamp("2025-07-10 09:00", tz=CT)).scenario
    assert a == replay.toolbox(date(2025, 7, 10), 9).scenario
    with pytest.raises(ValueError, match="on-the-hour"):
        replay.toolbox_at(pd.Timestamp("2025-07-10 09:30", tz=CT))
    with pytest.raises(ValueError, match="time zone"):
        replay.toolbox_at(pd.Timestamp("2025-07-10 09:00"))


def test_bad_days_and_hours_are_refused(replay):
    with pytest.raises(ValueError, match="outside the season"):
        replay.toolbox(date(2025, 10, 1))
    with pytest.raises(ValueError, match="no data loaded"):
        replay.toolbox(date(2025, 8, 15))
    with pytest.raises(ValueError, match="scan window"):
        replay.toolbox(date(2025, 7, 10), hour=19)


def test_toolbox_carries_the_months_curtailment_days(replay):
    cost = replay.toolbox(date(2025, 7, 10), events_used_this_month=3).call_data(
        "get_curtail_cost", {"start_hour": 15, "end_hour": 18}
    )
    assert cost["events_left_this_month"] == 0 and not cost["within_monthly_cap"]
    morning = {"decision": "curtail", "window": {"start_hour": 15, "end_hour": 18}}
    at = replay.toolbox_at(pd.Timestamp("2025-07-10 12:00", tz=CT), events_used_this_month=3, earlier_calls_today=[morning])
    assert at.scan_context()["events_used_this_month"] == 3
    assert at.call_data("get_curtail_cost", {"start_hour": 15, "end_hour": 19})["within_monthly_cap"]  # a revision


def test_replayed_tools_never_return_meta(replay):
    from decide.bench.tests.test_bench import EVERY_TOOL

    tools = replay.toolbox(date(2025, 7, 10), hour=12)
    out = {name: tools.call(name, args) for name, args in EVERY_TOOL.items()}
    assert all(e.ok for e in tools.log)
    assert tools.scenario["meta"]["day"] not in "".join(out.values())
    blind = replace(tools, scenario={k: v for k, v in tools.scenario.items() if k != "meta"}, log=[])
    assert {name: blind.call(name, args) for name, args in EVERY_TOOL.items()} == out


def test_each_toolbox_has_its_own_call_log(replay):
    a, b = replay.toolbox(date(2025, 7, 10)), replay.toolbox(date(2025, 7, 10))
    a.call("get_forecast", {})
    assert len(a.tool_calls()) == 1 and b.tool_calls() == []


def test_combine_keeps_rows_once():
    one = make_data(date(2025, 7, 1), 3)  # SYNTHETIC
    both = combine(one, one)
    assert len(both.actual_load) == len(one.actual_load)
    assert len(both.load_forecast) == len(one.load_forecast)
