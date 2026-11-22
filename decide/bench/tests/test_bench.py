"""Bench tests: committed scenarios, the fake Toolbox and grading. Offline."""

import json
import re
from datetime import date

import pandas as pd
import pytest

from decide.bench import TOOL_NAMES, TOOL_SPECS, FakeTools, grade_call, load_cases, load_scenario
from decide.bench.scenario import SCENARIO_DIR, build_scenario, calibration, morning_features
from sense.config import SenseConfig
from sense.tests.synthetic import make_data

YEAR_OR_DATE = re.compile(r"\b(?:19|20)\d{2}\b|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4}")
VISIBLE = ("case_id", "scan", "risk_record", "context", "tools")  # everything except meta
DATA_FLAG_FIELDS = {"kind", "dataset", "interval_start", "detail"}  # schemas.DataFlag
CASES = load_cases()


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


# ---------------------------------------------------------------- committed scenarios


def test_one_scenario_per_eval_case():
    assert sorted(p.stem for p in SCENARIO_DIR.glob("*.json")) == sorted(c["case_id"] for c in CASES)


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
        assert c["official_4cp"] in (True, False, "not published yet")


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["case_id"])
def test_scenario_is_scored_with_another_summers_error(case):
    sc = load_scenario(case["case_id"])
    assert sc["meta"]["calibration"]["summer"] != date.fromisoformat(case["day"]).year


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["case_id"])
def test_scenario_context_has_scan_context_fields(case):
    ctx = load_scenario(case["case_id"])["context"]
    assert set(ctx) == {"curtailment_used", "earlier_calls_today", "data_flags"}
    assert set(ctx["curtailment_used"]) == {"month_hours", "summer_hours"}
    assert all(set(f) == DATA_FLAG_FIELDS and f["interval_start"] is None for f in ctx["data_flags"])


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
    feats = morning_features(data, [date(2025, 7, d) for d in range(2, 16)], cfg, 7)
    calib = {"summer": 2024, "sd_mw": 1500.0, "bias_mw": 0.0, "n_days": 0}  # SYNTHETIC
    sc = build_scenario({"case_id": "S1", "day": "2025-07-15"}, data, feats, calib, cfg)
    assert not [s for s in _strings({k: sc[k] for k in VISIBLE}) if YEAR_OR_DATE.search(s)]
    assert sc["scan"] == {"label": "D0 07:00", "current_hour": 7, "month": "July", "day_type": "weekday"}
    assert {c["day"] for c in sc["tools"]["similar_day_candidates"]} == {f"D-{n}" for n in range(1, 14)}
    assert all(c["official_4cp"] == "not published yet" for c in sc["tools"]["similar_day_candidates"])
    assert sc["tools"]["get_month_peak"]["completed_days_this_month"] == 14
    assert "timestamp" not in sc["risk_record"]


def test_calibration_uses_only_the_named_summer():
    feats = pd.DataFrame({"day": [date(2023, 7, 1), date(2023, 7, 2), date(2024, 7, 1)], "error_mw": [100.0, 300.0, 9999.0]})
    assert calibration(feats, 2023) == {
        "summer": 2023, "summers": [2023], "sd_mw": pytest.approx(141.421, abs=1e-3), "bias_mw": 200.0, "n_days": 2
    }
    pooled = calibration(feats, [2023, 2024])
    assert pooled["summers"] == [2023, 2024] and pooled["n_days"] == 3 and "summer" not in pooled


# ---------------------------------------------------------------- the fake Toolbox


def test_specs_cover_the_prompts_eleven_tools():
    assert TOOL_NAMES == [
        "get_intervals", "get_forecast", "get_month_peak", "get_risk_score", "get_weather",
        "find_similar_days", "get_past_calls", "search_docs", "search_lessons", "get_profile", "get_curtail_cost",
    ]
    specs = FakeTools(load_scenario("E01")).tool_specs()
    assert [s["name"] for s in specs] == TOOL_NAMES
    assert all(set(s) == {"name", "description", "input_schema"} for s in specs)
    assert specs is not TOOL_SPECS  # a copy, so a caller can't change the shared list


def test_call_returns_json_text_like_a_real_tool_server():
    t = FakeTools(load_scenario("E01"))
    text = t.call("get_month_peak", {})
    assert isinstance(text, str)
    assert json.loads(text)["month"] == "June"


def test_every_call_is_logged_as_tool_calls_including_bad_ones():
    t = FakeTools(load_scenario("E01"))
    assert "rows" in json.loads(t.call("get_forecast", {}))
    assert json.loads(t.call("get_forecast", {"day": "x"}))["error"].startswith("get_forecast takes no argument")
    assert t.call_data("send_alert")["error"] == "unknown tool 'send_alert'"
    assert t.call_data("find_similar_days", {"k": 50})["error"].startswith("k must be between")
    assert t.tool_calls() == [
        {"name": "get_forecast", "input": {}, "ok": True},
        {"name": "get_forecast", "input": {"day": "x"}, "ok": False},
        {"name": "send_alert", "input": {}, "ok": False},
        {"name": "find_similar_days", "input": {"k": 50}, "ok": False},
    ]
    assert t.called() == {"get_forecast"}


def test_scan_context_matches_the_orchestrators_fields():
    t = FakeTools(load_scenario("E01"))
    ctx = t.scan_context()
    assert set(ctx) == {"notice_hours", "curtailment_used", "earlier_calls_today", "data_flags"}
    assert ctx["notice_hours"] == t.facility["notice_hours"] == 2
    assert ctx["curtailment_used"] == {"month_hours": 0.0, "summer_hours": 0.0}


def test_intervals_and_similar_days_respect_their_arguments():
    t = FakeTools(load_scenario("E03"))
    rows = t.call_data("get_intervals", {"days_back": 2})["rows"]
    assert {r["hour"].split()[0] for r in rows} == {"D-1", "D-2"} and len(rows) == 24
    out = t.call_data("find_similar_days", {"k": 4})
    assert len(out["days"]) == 4 and out["pool_size"] >= 4
    assert all(d["day_type"] == out["today"]["day_type"] for d in out["days"])


def test_facility_uses_the_agreed_profile_values():
    t = FakeTools(load_scenario("E01"))
    profile = t.call_data("get_profile")
    assert profile["notice_hours"] == 2 and profile["charges_at_stake_per_peak_usd"] == 15000.0
    assert profile["status"].startswith("PARTLY PLACEHOLDER")
    cost = t.call_data("get_curtail_cost", {"start_hour": 15, "end_hour": 18})
    f = t.facility
    assert cost["curtail_cost_usd"] == f["curtailable_mw"] * 3 * f["curtail_cost_per_mwh"]
    assert cost["charges_at_stake_usd"] == 15000.0


def test_empty_tools_say_why():
    t = FakeTools(load_scenario("E01"))
    assert t.call_data("search_docs", {"query": "4CP"})["note"].startswith("Knowledge base not built")
    assert t.call_data("get_past_calls")["calls"] == []


# ---------------------------------------------------------------- grading


def _call(**over):
    base = {
        "decision": "curtail",
        "window": {"start_hour": 15, "end_hour": 18},
        "confidence": 0.7,
        "dollars_at_stake": 15000.0,
        "evidence": [{"claim": "Forecast peak at 16:00", "source": "get_forecast"}],
    }
    return {**base, **over}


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
