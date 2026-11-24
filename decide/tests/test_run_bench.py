"""The bench runner's inputs and comparison table (no API calls)."""

import json
import re

import pytest

from decide.bench import load_cases
from decide.inputs import analyst_input, current_hour
from decide.run_bench import bench_case, compare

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
