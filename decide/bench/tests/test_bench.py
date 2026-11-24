"""Bench tests: committed scenarios, the fake Toolbox and grading. Offline."""

import json
import re
from datetime import date

import pandas as pd
import pytest

from decide.bench import (
    TOOL_NAMES, TOOL_SPECS, FakeTools, cost_sensitivity_facilities, grade_call, load_cases, load_facility, load_scenario,
)
from decide.bench.scenario import SCENARIO_DIR, build_scenario, calibration, mask_text, morning_features
from learn.run import eval_cases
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


def test_dates_in_flag_details_are_masked():
    """Sense's stale-forecast flag names the newest publish time; the agents must
    get it relative to the operating day, never as a date."""
    day = date(2023, 6, 27)
    cases = {
        "newest published 2023-06-27 01:30 CDT; older than 3 h": "newest published D0 01:30; older than 3 h",
        "newest published 2023-06-26 23:55 CDT; older than 3 h": "newest published D-1 23:55; older than 3 h",
        "issued 2023-06-27T06:55:00-05:00": "issued D0 06:55",
        "issued 2023-06-27 12:00 UTC": "issued D0 07:00",
        "posted 2023-06-25 and 2023-06-28": "posted D-2 and D+1",
        "temperature forecast for 3 of 4 load centers": "temperature forecast for 3 of 4 load centers",
    }
    for text, masked in cases.items():
        assert mask_text(text, day) == masked
        assert not YEAR_OR_DATE.search(mask_text(text, day))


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
    assert set(ctx) == {
        "notice_hours", "curtailment_used", "events_used_this_month", "events_left_this_month",
        "earlier_calls_today", "data_flags",
    }
    assert ctx["notice_hours"] == t.facility["notice_hours"] == 2
    assert ctx["curtailment_used"] == {"month_hours": 0.0, "summer_hours": 0.0}
    assert ctx["events_used_this_month"] == 0 and ctx["earlier_calls_today"] == []
    assert ctx["events_left_this_month"] == 3


def test_events_left_in_the_scan_context_comes_from_events_used():
    sc = load_scenario("E01")
    for used, left in [(0, 3), (2, 1), (3, 0), (5, 0)]:
        t = FakeTools(sc, events_used_this_month=used)
        assert t.scan_context()["events_left_this_month"] == left
        assert t.call_data("get_curtail_cost", {"start_hour": 15, "end_hour": 18})["events_left_this_month"] == left


def test_intervals_and_similar_days_respect_their_arguments():
    t = FakeTools(load_scenario("E03"))
    rows = t.call_data("get_intervals", {"days_back": 2})["rows"]
    assert {r["hour"].split()[0] for r in rows} == {"D-1", "D-2"} and len(rows) == 24
    out = t.call_data("find_similar_days", {"k": 4})
    assert len(out["days"]) == 4 and out["pool_size"] >= 4
    assert all(d["day_type"] == out["today"]["day_type"] for d in out["days"])


def test_facility_is_the_teams_agreed_profile():
    t = FakeTools(load_scenario("E01"))
    profile = t.call_data("get_profile")
    assert {k: profile[k] for k in (
        "curtailable_mw", "notice_hours", "charges_at_stake_per_peak_usd", "curtail_cost_per_mwh", "max_events_per_month",
    )} == {
        "curtailable_mw": 1.0, "notice_hours": 2, "charges_at_stake_per_peak_usd": 15000.0,
        "curtail_cost_per_mwh": 200.0, "max_events_per_month": 3,
    }
    assert "bench" not in profile  # source and sensitivity settings are not for the agents
    cost = t.call_data("get_curtail_cost", {"start_hour": 15, "end_hour": 18})
    assert cost["curtailed_mwh"] == 3.0 and cost["curtail_cost_usd"] == 600.0  # 1 MW x 3 h x $200
    assert cost["charges_at_stake_usd"] == 15000.0


def test_monthly_cap_of_three_curtailment_days():
    sc = load_scenario("E01")
    fresh = FakeTools(sc).call_data("get_curtail_cost", {"start_hour": 15, "end_hour": 18})
    assert fresh["events_used_this_month"] == 0 and fresh["events_left_this_month"] == 3 and fresh["within_monthly_cap"]
    last = FakeTools(sc, events_used_this_month=2).call_data("get_curtail_cost", {"start_hour": 15, "end_hour": 18})
    assert last["events_left_this_month"] == 1 and last["within_monthly_cap"]
    full = FakeTools(sc, events_used_this_month=3).call_data("get_curtail_cost", {"start_hour": 15, "end_hour": 18})
    assert full["events_left_this_month"] == 0 and not full["within_monthly_cap"]
    with pytest.raises(ValueError):
        FakeTools(sc, events_used_this_month=-1)


def test_a_revised_window_today_is_not_a_new_event():
    # One curtail day is one event; a new window later the same day revises it.
    from schemas.case import Call

    sc, window = load_scenario("E01"), {"start_hour": 16, "end_hour": 19}
    morning = _call()  # curtail 15-18 at an earlier scan today
    for earlier in (morning, Call.model_validate(morning)):
        t = FakeTools(sc, events_used_this_month=3, earlier_calls_today=[earlier])
        cost = t.call_data("get_curtail_cost", window)
        assert cost["revises_todays_curtail"] and cost["within_monthly_cap"] and cost["events_left_this_month"] == 0
        assert t.scan_context()["earlier_calls_today"][0]["decision"] == "curtail"
    # An earlier stand_by today is not an event, so a 4th curtail day is still refused.
    t = FakeTools(sc, events_used_this_month=3, earlier_calls_today=[_call(decision="stand_by")])
    cost = t.call_data("get_curtail_cost", window)
    assert not cost["revises_todays_curtail"] and not cost["within_monthly_cap"]


def test_cost_sensitivity_at_100_and_400_per_mwh():
    sc = load_scenario("E01")
    costs = [
        FakeTools(sc, facility=f).call_data("get_curtail_cost", {"start_hour": 15, "end_hour": 18})["curtail_cost_usd"]
        for f in cost_sensitivity_facilities()
    ]
    assert costs == [300.0, 1200.0]
    assert load_facility()["curtail_cost_per_mwh"] == 200.0  # overrides never touch the file
    with pytest.raises(KeyError):
        load_facility(curtail_cost=1.0)


# Valid arguments for every tool, so each one runs in the meta test below.
EVERY_TOOL = {
    "get_intervals": {"days_back": 31},
    "get_forecast": {},
    "get_month_peak": {},
    "get_risk_score": {},
    "get_weather": {},
    "find_similar_days": {"k": 20},
    "get_past_calls": {"days_back": 400},
    "search_docs": {"query": "4CP"},
    "search_lessons": {"query": "4CP"},
    "get_profile": {},
    "get_curtail_cost": {"start_hour": 7, "end_hour": 19},
}


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["case_id"])
def test_fake_tools_never_return_meta(case):
    # meta holds the real day, scan time and calibration summer: for grading only.
    assert set(EVERY_TOOL) == set(TOOL_NAMES)
    sc = load_scenario(case["case_id"])
    tools = FakeTools(sc)
    out = {name: tools.call(name, args) for name, args in EVERY_TOOL.items()}
    assert all(e.ok for e in tools.log), [e.error for e in tools.log if not e.ok]
    text = json.dumps(out) + "".join(out.values())
    assert '"meta"' not in text and "builder_version" not in text and "built_from" not in text
    assert sc["meta"]["day"] not in text and sc["meta"]["as_of"] not in text
    leaks = [s for s in _strings([json.loads(v) for v in out.values()]) if YEAR_OR_DATE.search(s)]
    assert leaks == [], f"date or year in a tool result: {leaks[:3]}"
    # The tools never read meta at all: without it, every result is the same.
    blind = FakeTools({k: v for k, v in sc.items() if k != "meta"})
    assert {name: blind.call(name, args) for name, args in EVERY_TOOL.items()} == out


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


def test_a_peak_case_agrees_only_when_the_window_covers_every_required_hour():
    # E01: the 4CP hour depends on the reading, so both 16 (end) and 17 (start) are required.
    both = grade_call(_call(window={"start_hour": 16, "end_hour": 18}), _case("E01"))
    assert both["required_hours"] == [16, 17] and both["window_ok"] and both["agrees"]
    one = grade_call(_call(window={"start_hour": 17, "end_hour": 19}), _case("E01"))
    assert one["decision_correct"] and not one["window_ok"] and not one["agrees"]
    # E04: the same hour under both readings, so only 17 is required.
    assert grade_call(_call(window={"start_hour": 17, "end_hour": 18}), _case("E04"))["agrees"]
    assert not grade_call(_call(window={"start_hour": 15, "end_hour": 17}), _case("E04"))["agrees"]
    # Not curtailing a peak never agrees, whatever window the call carries.
    for decision in ("no_action", "stand_by"):
        g = grade_call(_call(decision=decision, window={"start_hour": 15, "end_hour": 19}), _case("E01"))
        assert not g["agrees"] and g["window_ok"] is False


def test_a_no_action_case_agrees_with_no_action_or_stand_by():
    for cid in ("E05", "E07"):
        assert grade_call(_call(decision="no_action"), _case(cid))["agrees"]
        assert grade_call(_call(decision="stand_by"), _case(cid))["agrees"]
        g = grade_call(_call(), _case(cid))
        assert not g["agrees"] and g["required_hours"] == [] and g["window_ok"] is None


def test_grade_call_agrees_exactly_when_the_baseline_runner_does():
    """The agents and the baseline must be graded alike: for every eval case and
    every decision and window, grade_call's agrees equals learn/run.py's agree."""
    calls =[("no_action", None), ("stand_by", None)] + [
        ("curtail", (s, e)) for s in range(7, 19) for e in range(s + 1, 20)
    ]
    for decision, window in calls:
        rows = [
            {"day": date.fromisoformat(c["day"]), "scored": True, "reason": None, "decision": decision,
             "window_start": None if window is None else window[0], "window_end": None if window is None else window[1],
             "label": None}
            for c in CASES
        ]
        baseline = eval_cases(pd.DataFrame(rows)).set_index("case_id")["agree"]
        win = {"start_hour": 15, "end_hour": 18} if window is None else {"start_hour": window[0], "end_hour": window[1]}
        for c in CASES:
            assert grade_call(_call(decision=decision, window=win), c)["agrees"] == baseline[c["case_id"]], (
                c["case_id"], decision, window,
            )
