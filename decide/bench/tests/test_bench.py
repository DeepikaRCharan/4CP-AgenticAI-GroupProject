"""Bench tests: committed scenarios, fake tools, code checks and grading. Offline."""

import json
import re
from datetime import date

import pandas as pd

import pytest

from decide.bench import (
    TOOL_NAMES,
    TOOL_SPECS,
    FakeTools,
    check_analyst_call,
    check_review,
    grade_call,
    load_cases,
    load_scenario,
)
from decide.bench.scenario import SCENARIO_DIR, build_scenario, calibration, morning_features
from sense.config import SenseConfig
from sense.tests.synthetic import make_data

YEAR_OR_DATE = re.compile(r"\b(?:19|20)\d{2}\b|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4}")
VISIBLE = ("case_id", "scan", "analyst_inputs", "tools")


def _strings(obj):
    """Every string value (and key) in a JSON-like object."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)
    elif isinstance(obj, str):
        yield obj


CASES = load_cases()


# ---------------------------------------------------------------- committed scenarios


def test_one_scenario_per_eval_case():
    files = sorted(p.stem for p in SCENARIO_DIR.glob("*.json"))
    assert files == sorted(c["case_id"] for c in CASES)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["case_id"])
def test_scenario_hides_dates_and_answers(case):
    sc = load_scenario(case["case_id"])
    assert sc["meta"]["day"] == case["day"]
    visible = {k: sc[k] for k in VISIBLE}
    leaks = [s for s in _strings(visible) if YEAR_OR_DATE.search(s)]
    assert leaks == [], f"date or year visible to the agent: {leaks[:3]}"
    text = json.dumps(visible)
    assert case["reason"] not in text and "expected_decision" not in text


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["case_id"])
def test_scenario_is_point_in_time(case):
    sc = load_scenario(case["case_id"])
    tools, hour = sc["tools"], sc["scan"]["current_hour"]

    def before_scan(label):
        day, hh = label.split()
        offset = int(day[1:] or 0)
        return offset < 0 or (offset == 0 and int(hh[:2]) * 60 + int(hh[3:]) <= hour * 60)

    for r in tools["get_intervals"]:
        assert r["hour"].split()[0] != "D0", "a completed hour from today is not known at the morning scan"
        assert before_scan(r["forecast_issued"])
    for r in tools["get_forecast"]:
        assert before_scan(r["load_issued"])
    for r in tools["get_weather"]:
        assert r["issued"] is None or before_scan(r["issued"])
    for c in tools["similar_day_candidates"]:
        assert int(c["day"][1:]) < 0
        if c["month"] and c["official_4cp"] is not True and c["official_4cp"] is not False:
            assert c["official_4cp"] == "not published yet"


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["case_id"])
def test_scenario_is_scored_with_another_summers_error(case):
    sc = load_scenario(case["case_id"])
    assert sc["meta"]["calibration"]["summer"] != date.fromisoformat(case["day"]).year


def test_same_summer_4cp_results_are_not_known_yet():
    # ERCOT publishes a summer's 4CP days in November, so a July 2023 scan cannot know June 2023's.
    sc = load_scenario("E02")  # 2023-07-31
    june = [c for c in sc["tools"]["similar_day_candidates"] if c["month"] == "June"]
    assert june and all(c["official_4cp"] == "not published yet" for c in june)
    # ...but a 2024 scan does know 2023's.
    sc = load_scenario("E03")  # 2024-08-20
    flags = {c["official_4cp"] for c in sc["tools"]["similar_day_candidates"] if int(c["day"][1:]) < -300}
    assert flags <= {True, False} and True in flags


# ---------------------------------------------------------------- builder on synthetic data


def test_builder_masks_and_cuts_at_the_scan():
    data = make_data(date(2025, 7, 1), 20)  # SYNTHETIC
    cfg = SenseConfig()
    days = [date(2025, 7, d) for d in range(2, 16)]
    feats = morning_features(data, days, cfg, 7)
    calib = {"summer": 2024, "sd_mw": 1500.0, "bias_mw": 0.0, "n_days": 0}  # SYNTHETIC
    sc = build_scenario({"case_id": "S1", "day": "2025-07-15"}, data, feats, calib, cfg)
    visible = {k: sc[k] for k in VISIBLE}
    assert not [s for s in _strings(visible) if YEAR_OR_DATE.search(s)]
    assert sc["scan"] == {"label": "D0 07:00", "current_hour": 7, "month": "July", "day_type": "weekday"}
    assert {c["day"] for c in sc["tools"]["similar_day_candidates"]} == {f"D-{n}" for n in range(1, 14)}
    assert all(c["official_4cp"] == "not published yet" for c in sc["tools"]["similar_day_candidates"])
    assert sc["tools"]["get_month_peak"]["completed_days_this_month"] == 14


# ---------------------------------------------------------------- fake tools


def test_specs_cover_the_prompts_eleven_tools():
    assert TOOL_NAMES == [
        "get_intervals", "get_forecast", "get_month_peak", "get_risk_score", "get_weather",
        "find_similar_days", "get_past_calls", "search_docs", "search_lessons", "get_profile", "get_curtail_cost",
    ]
    assert all({"name", "description", "input_schema"} <= set(t) for t in TOOL_SPECS)


def test_every_call_is_logged_including_bad_ones():
    t = FakeTools(load_scenario("E01"))
    assert "rows" in t.call("get_forecast")
    assert t.call("get_forecast", {"day": "x"})["error"].startswith("get_forecast takes no argument")
    assert t.call("send_alert")["error"] == "unknown tool 'send_alert'"
    assert t.call("find_similar_days", {"k": 50})["error"].startswith("k must be between")
    assert [(e.tool, e.ok) for e in t.log] == [
        ("get_forecast", True), ("get_forecast", False), ("send_alert", False), ("find_similar_days", False)
    ]
    assert t.called() == {"get_forecast"}


def test_intervals_and_similar_days_respect_their_arguments():
    t = FakeTools(load_scenario("E03"))
    rows = t.call("get_intervals", {"days_back": 2})["rows"]
    assert {r["hour"].split()[0] for r in rows} == {"D-1", "D-2"} and len(rows) == 24
    out = t.call("find_similar_days", {"k": 4})
    assert len(out["days"]) == 4 and out["pool_size"] >= 4
    assert all(d["day_type"] == out["today"]["day_type"] for d in out["days"])


def test_facility_is_a_labelled_placeholder():
    t = FakeTools(load_scenario("E01"))
    assert t.call("get_profile")["status"].startswith("PLACEHOLDER")
    cost = t.call("get_curtail_cost", {"start_hour": 15, "end_hour": 18})
    f = t.facility
    assert cost["curtail_cost_usd"] == f["curtailable_mw"] * 3 * f["curtail_cost_per_mwh"]
    assert cost["charges_at_stake_usd"] == f["curtailable_mw"] * 1000 * f["transmission_cost_per_kw_year"] / 4


def test_empty_tools_say_why():
    t = FakeTools(load_scenario("E01"))
    assert t.call("search_docs", {"query": "4CP"})["note"].startswith("Knowledge base not built")
    assert t.call("get_past_calls")["calls"] == []


# ---------------------------------------------------------------- code checks


def _grounded_tools(case_id="E01", extra=()):
    t = FakeTools(load_scenario(case_id))
    for name in ("get_forecast", "find_similar_days", *extra):
        t.call(name)
    return t


def _call(**over):
    base = {
        "decision": "curtail",
        "window": {"start_hour": 15, "end_hour": 18},
        "confidence": 0.7,
        "dollars_at_stake": 125000.0,
        "evidence": [
            {"claim": "Forecast peak at 16:00", "source": "get_forecast"},
            {"claim": "Similar days set new peaks", "source": "find_similar_days(k=5)"},
        ],
    }
    return {**base, **over}


def test_a_grounded_curtail_passes():
    assert check_analyst_call(_call(), _grounded_tools(), current_hour=7) == []


def test_window_in_the_past_and_inside_notice_fail():
    probs = check_analyst_call(_call(window={"start_hour": 7, "end_hour": 9}), _grounded_tools(), current_hour=7)
    assert any("not after the current hour" in p for p in probs)
    assert any("notice time" in p for p in probs)
    probs = check_analyst_call(_call(window={"start_hour": 8, "end_hour": 10}), _grounded_tools(), current_hour=7)
    assert probs == ["Window starts at 8:00, inside the 2-hour notice time"]


def test_curtail_without_similar_days_is_not_grounded():
    t = FakeTools(load_scenario("E01"))
    t.call("get_forecast")
    probs = check_analyst_call(_call(evidence=[{"claim": "x", "source": "get_forecast"}]), t, current_hour=7)
    assert probs == ["Curtail is not grounded: the run must call a grid-data tool and find_similar_days"]


def test_evidence_must_cite_tools_called_in_this_run():
    call = _call(evidence=[
        {"claim": "a", "source": "get_forecast"},
        {"claim": "b", "source": "get_weather"},
        {"claim": "c", "source": "my own estimate"},
    ])
    probs = check_analyst_call(call, _grounded_tools(), current_hour=7)
    assert "Evidence 2 cites ['get_weather'], not called in this run" in probs
    assert "Evidence 3 cites 'my own estimate', which names no tool" in probs


def test_no_action_needs_no_grounding_but_still_valid_evidence():
    t = FakeTools(load_scenario("E05"))
    t.call("get_risk_score")
    call = _call(decision="no_action", evidence=[{"claim": "low risk", "source": "get_risk_score"}])
    assert check_analyst_call(call, t, current_hour=7) == []


def test_schema_failure_is_reported():
    assert check_analyst_call("{not json", _grounded_tools(), 7)[0].startswith("Output does not parse as Call")
    probs = check_analyst_call(_call(confidence=1.5), _grounded_tools(), 7)
    assert probs[0].startswith("Output does not parse as Call (confidence")


def test_every_objection_needs_a_reasoned_response():
    objections = ["Wind is rising", "Forecast is stale"]
    call = _call(objection_responses=[{"objection": "Wind is rising", "response": "accept", "reason": ""}])
    probs = check_analyst_call(call, _grounded_tools(), 7, objections=objections)
    assert "2 objection(s) but 1 response(s)" in probs and "Objection response 1 has no reason" in probs


def test_review_rules():
    assert check_review({"verdict": "approve", "objections": [], "round": 0}, "curtail") == []
    assert check_review({"verdict": "approve", "objections": ["x"], "round": 0}, "curtail") == ["Approve must have no objections"]
    assert check_review({"verdict": "revise", "objections": [], "round": 1}, "curtail") == ["Revise needs at least one objection"]
    assert check_review({"verdict": "downgrade", "objections": ["x"], "round": 1}, "stand_by") == [
        "Downgrade is only allowed on a curtail draft, not stand_by"
    ]


# ---------------------------------------------------------------- grading


def _case(cid):
    return next(c for c in CASES if c["case_id"] == cid)


def test_grade_peak_case_checks_both_conventions():
    g = grade_call(_call(window={"start_hour": 16, "end_hour": 18}), _case("E01"))  # 4CP hour 16 (end) / 17 (start)
    assert g["decision_correct"] and g["window_covers_peak"] == {"end_convention": True, "start_convention": True}
    g = grade_call(_call(window={"start_hour": 17, "end_hour": 19}), _case("E01"))
    assert g["window_covers_peak"] == {"end_convention": False, "start_convention": True}


def test_grade_quiet_and_near_miss_cases():
    assert grade_call(_call(decision="stand_by"), _case("E05"))["decision_correct"]
    assert grade_call(_call(decision="no_action"), _case("E07"))["decision_correct"]
    g = grade_call(_call(), _case("E09"))
    assert not g["decision_correct"] and g["window_covers_peak"] is None


def test_calibration_uses_only_the_named_summer():
    feats = pd.DataFrame({"day": [date(2023, 7, 1), date(2023, 7, 2), date(2024, 7, 1)], "error_mw": [100.0, 300.0, 9999.0]})
    c = calibration(feats, 2023)
    assert c == {"summer": 2023, "sd_mw": pytest.approx(141.421, abs=1e-3), "bias_mw": 200.0, "n_days": 2}
