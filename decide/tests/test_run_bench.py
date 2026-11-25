"""The bench runner's inputs and comparison table (no API calls)."""

import json
import re

import pytest

from dataclasses import replace

from decide.bench import load_cases
from decide.config import DecideSettings
from decide.inputs import analyst_input, current_hour
from decide.run_bench import bench_case, compare
from decide.tests.conftest import make_draft
from schemas.case import Case
from schemas.risk_record import RiskRecord

CASE_IDS = [row["case_id"] for row in load_cases()]


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_bench_inputs_are_masked(case_id):
    case, context, tools = bench_case(case_id)
    message = analyst_input(case, context, round_=0, objections=[], previous_draft=None, check_failures=[])

    assert context.scan_label == "D0 07:00" and current_hour(case) == 7
    assert context.events_left_this_month == 3 and context.notice_hours == 2
    assert not re.search(r"20[12]\d", message), f"{case_id}: a year leaked into the Analyst input"
    assert case.operating_day.isoformat() not in message


def test_events_used_reach_the_context():
    _, context, tools = bench_case("E01", events_used_this_month=3)
    assert context.events_left_this_month == 0
    assert json.loads(tools.call("get_curtail_cost", {"start_hour": 16, "end_hour": 18}))["within_monthly_cap"] is False


def test_a_cap_run_is_labelled_and_left_out_of_compare(tmp_path, monkeypatch):
    """--events-used 3: the agents see no curtail days left, the trace is saved
    as E05-used3 (the normal E05 trace is untouched) with the model that
    answered, and compare ignores it."""
    import demo.save_run
    from decide import run_bench
    from decide.graph import DecideResult
    from decide.models import AgentRun

    monkeypatch.setattr(demo.save_run, "TRACE_DIR", tmp_path)
    seen = {}

    def fake_run_case(case, context, *, toolbox, client, settings):
        seen["events_left"] = context.events_left_this_month
        final = make_draft("stand_by").to_call()
        analyst = AgentRun(
            agent="analyst", round=0, attempt=1, prompt_version="analyst_v2", model="claude-opus-5-5", tool_calls=[]
        )
        return DecideResult(case.model_copy(update={"final_call": final}), "approved", [analyst])

    monkeypatch.setattr(run_bench, "run_case", fake_run_case)
    e05 = next(row for row in load_cases() if row["case_id"] == "E05")
    summary = run_bench.run_one(e05, settings=DecideSettings(), events_used_this_month=3)

    assert seen["events_left"] == 0 and summary["case"] == "E05-used3"
    assert [p.name for p in tmp_path.iterdir()] == ["E05-used3_0700_analyst_v2.json"]
    saved = json.loads((tmp_path / "E05-used3_0700_analyst_v2.json").read_text(encoding="utf-8"))
    assert saved["model"] == "claude-opus-5-5"  # AgentRun.model reaches save_run
    assert "| E05 | quiet | no_action | not run |" in compare(["analyst_v2"], trace_dir=tmp_path)


def test_a_dated_flag_reaches_the_analyst_masked():
    """After #16: Sense's stale-forecast flag names the newest publish time. Through
    the replay toolbox, ScanContext and analyst_input, it arrives as "D0 hh:mm"."""
    from datetime import date

    import pandas as pd

    from decide.bench.tests.test_replay import CT, YEAR_OR_DATE, _two_summers
    from decide.bench.replay import ReplayData
    from decide.models import ScanContext

    data = _two_summers()
    day, scan = date(2025, 7, 10), pd.Timestamp("2025-07-10 07:00", tz=CT)
    published = pd.to_datetime(data.load_forecast["published_at"], utc=True).dt.tz_convert(CT)
    recent = (published > scan - pd.Timedelta(hours=5)) & (published <= scan)
    tools = ReplayData(replace(data, load_forecast=data.load_forecast[~recent])).toolbox(day, 7)

    masked = tools.scenario["scan"]  # as decide.run_bench.bench_case does
    context = ScanContext.model_validate(
        {**tools.scan_context(), "scan_label": masked["label"], "month": masked["month"], "day_type": masked["day_type"]}
    )
    case = Case(
        case_id="replay",
        created_at=scan.to_pydatetime(),
        operating_day=day,
        risk_record=RiskRecord(timestamp=scan.to_pydatetime(), **tools.scenario["risk_record"]),
    )
    message = analyst_input(case, context, round_=0, objections=[], previous_draft=None, check_failures=[])

    assert "newest published D0" in message
    assert not YEAR_OR_DATE.search(message), "a date leaked into the Analyst input"


def test_compare_table_from_saved_traces(tmp_path):
    def save(case_id, version, decision, agrees):
        run = {
            "case": {"final_call": {"decision": decision, "window": {"start_hour": 15, "end_hour": 18}}},
            "grade": {"agrees": agrees},
        }
        (tmp_path / f"{case_id}_0700_{version}.json").write_text(json.dumps(run), encoding="utf-8")

    save("E01", "analyst_v2", "stand_by", False)
    save("E01", "analyst_v3", "curtail", True)
    save("E05", "analyst_v3", "no_action", True)

    table = compare(["analyst_v2", "analyst_v3"], trace_dir=tmp_path)
    assert "| E01 | peak | curtail | no (stand_by 15-18) | yes (curtail 15-18) |" in table
    assert "| E05 | quiet | no_action | not run | yes (no_action 15-18) |" in table
    assert table.splitlines()[-1].endswith("| **0/9** | **2/9** |")
