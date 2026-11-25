"""The Analyst-Skeptic loop: every path from design_decisions.md and code_checks.md."""

from decide.agent import AgentResult
from decide.config import MAX_ANALYST_ATTEMPTS
from decide.models import ObjectionResponse
from decide.nodes import initial_state
from decide.tests.conftest import (
    ScriptedRunner,
    analyst_ok,
    drive,
    make_context,
    make_draft,
    make_nodes,
    review,
)


def run(start, analyst, skeptic):
    runner = ScriptedRunner(analyst, skeptic)
    return drive(make_nodes(runner), start), runner


def answered(*objections):
    return [ObjectionResponse(objection=o, response="accept", reason="Fixed it.") for o in objections]


def test_approved_call_becomes_the_final_call(start):
    state, _ = run(start, [analyst_ok()], [review("approve")])

    assert state["outcome"] == "approved"
    case = state["case"]
    assert case.call == make_draft().to_call()
    assert case.final_call == case.call
    assert case.review.verdict == "approve"
    assert case.delivered_at is None  # only delivery code sets this


def test_trace_logs_prompt_versions_and_tools(start):
    state, _ = run(start, [analyst_ok()], [review("approve")])
    trace = state["trace"]
    assert [(r.agent, r.prompt_version) for r in trace] == [
        ("analyst", "analyst_test"),
        ("skeptic", "skeptic_test"),
    ]
    assert [c.name for c in trace[0].tool_calls] == ["get_forecast", "find_similar_days"]


def test_failed_checks_go_back_to_the_analyst_with_the_reasons(start):
    too_early = make_draft(start=10, end=12)  # 9 a.m. scan, 2 h notice
    state, runner = run(start, [analyst_ok(too_early), analyst_ok()], [review("approve")])

    assert state["outcome"] == "approved"
    assert state["case"].final_call.window.start_hour == 16
    retry_input = runner.inputs[1][1]
    assert "Notice time allowed" in retry_input and "your_previous_draft" in retry_input
    assert state["case"].call == make_draft().to_call()  # the Skeptic never saw the bad draft


def test_analyst_that_never_passes_falls_back_to_stand_by(start):
    bad = analyst_ok(make_draft(start=10, end=12))
    state, runner = run(start, [bad] * MAX_ANALYST_ATTEMPTS, [])

    assert state["outcome"] == "analyst_failed"
    final = state["case"].final_call
    assert final.decision == "stand_by"
    assert final.window == start["case"].risk_record.likely_window
    assert final.evidence[0].source == "orchestrator"
    assert all(model == "AnalystDraft" for model, _ in runner.inputs)  # Skeptic never ran


def test_unparseable_analyst_output_counts_as_a_failed_attempt(start):
    broken = AgentResult(None, "Output fits the schema: not JSON.", [])
    state, _ = run(start, [broken, analyst_ok()], [review("approve")])
    assert state["outcome"] == "approved"
    assert state["trace"][0].failures == ["Output fits the schema: not JSON."]


def test_revise_sends_objections_back_for_a_new_round(start):
    objection = "Window starts before the forecast peak hour"
    second = analyst_ok(make_draft(start=16, end=19, responses=answered(objection)))
    state, runner = run(start, [analyst_ok(), second], [review("revise", [objection]), review("approve")])

    assert state["outcome"] == "approved"
    assert state["case"].final_call.window.end_hour == 19
    assert state["case"].review.round == 1
    assert objection in runner.inputs[2][1]  # the round-1 Analyst input


def test_unanswered_objections_fail_the_checks(start):
    objection = "Wind is rising"
    unanswered = analyst_ok()
    fixed = analyst_ok(make_draft(responses=answered(objection)))
    state, _ = run(start, [analyst_ok(), unanswered, fixed], [review("revise", [objection]), review("approve")])

    analyst_runs = [r for r in state["trace"] if r.agent == "analyst"]
    assert any("Every objection answered" in f for f in analyst_runs[1].failures)
    assert state["outcome"] == "approved"


def test_two_pushbacks_then_still_unconvinced_is_stand_by(start):
    o = ["Evidence is thin"]
    analysts = [analyst_ok()] + [analyst_ok(make_draft(responses=answered(*o)))] * 2
    skeptics = [review("revise", o)] * 3
    state, _ = run(start, analysts, skeptics)

    assert state["outcome"] == "capped"
    assert state["case"].review.round == 2
    final = state["case"].final_call
    assert final.decision == "stand_by" and final.window.start_hour == 16  # downgraded, never quashed


def test_downgrade_turns_a_curtail_into_stand_by(start):
    state, _ = run(start, [analyst_ok()], [review("downgrade", ["Similar days were mostly not peaks"])])

    assert state["outcome"] == "downgraded"
    assert state["case"].call.decision == "curtail"
    assert state["case"].final_call.decision == "stand_by"


def test_invalid_review_is_retried_then_accepted(start):
    no_action = analyst_ok(make_draft(decision="no_action", sources=("get_forecast: 78 GW",)))
    state, runner = run(start, [no_action], [review("downgrade", ["Too risky"]), review("approve")])

    assert state["outcome"] == "approved"
    assert "Downgrade only from curtail" in runner.inputs[-1][1]
    assert state["case"].final_call.decision == "no_action"


def test_skeptic_that_never_gives_a_valid_review_is_stand_by(start):
    state, _ = run(start, [analyst_ok()], [review("approve", ["but also..."])] * 2)
    assert state["outcome"] == "skeptic_failed"
    assert state["case"].final_call.decision == "stand_by"


def test_no_curtail_days_left_ends_in_stand_by(case):
    capped = initial_state(case, make_context(events_left_this_month=0, events_used_this_month=3))
    state, runner = run(capped, [analyst_ok()] * MAX_ANALYST_ATTEMPTS, [])

    assert state["outcome"] == "analyst_failed"
    assert state["case"].final_call.decision == "stand_by"
    assert "No curtail days are left" in runner.inputs[0][1]
    assert all(any(f.startswith("Monthly cap") for f in r.failures) for r in state["trace"])


def test_trace_records_the_model(start):
    with_model = AgentResult(make_draft(), None, analyst_ok().tool_calls, "claude-opus-5-5")
    state, _ = run(start, [with_model], [review("approve")])
    assert state["trace"][0].model == "claude-opus-5-5"


def test_code_sets_the_review_round(start):
    state, _ = run(start, [analyst_ok()], [review("approve", round_=2)])
    assert state["case"].review.round == 0
