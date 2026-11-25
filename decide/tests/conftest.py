"""Shared helpers for the Decide-stage tests. No network and no API key needed."""

from datetime import date, datetime
from typing import Any

import pytest

from decide.agent import AgentResult
from decide.config import CENTRAL, DecideSettings
from decide.models import AnalystDraft, CurtailmentUsed, ObjectionResponse, ScanContext, ToolCall
from decide.nodes import DecideNodes, DecideState, initial_state
from decide.prompts import Prompt
from schemas.case import Case, Evidence, Review
from schemas.risk_record import RiskRecord
from schemas.window import TimeWindow

ALL_TOOLS = [
    "get_intervals",
    "get_forecast",
    "get_month_peak",
    "get_risk_score",
    "get_weather",
    "find_similar_days",
    "get_past_calls",
    "search_docs",
    "search_lessons",
    "get_profile",
    "get_curtail_cost",
]


def make_case(hour: int = 9) -> Case:
    ts = datetime(2025, 7, 30, hour, tzinfo=CENTRAL)
    return Case(
        case_id=f"2025-07-30T{hour:02d}",
        created_at=ts,
        operating_day=date(2025, 7, 30),
        risk_record=RiskRecord(
            timestamp=ts,
            peak_probability=0.74,
            likely_window=TimeWindow(start_hour=14, end_hour=19),
            top_drivers=["Forecast above month peak", "Low wind at peak", "106°F in Dallas"],
            baseline_alert=True,
        ),
    )


def make_context(notice_hours: int = 2, **fields: Any) -> ScanContext:
    return ScanContext(
        notice_hours=notice_hours,
        curtailment_used=CurtailmentUsed(month_hours=0, summer_hours=3),
        events_left_this_month=fields.pop("events_left_this_month", 3),
        **fields,
    )


def make_draft(
    decision: str = "curtail",
    start: int = 16,
    end: int = 18,
    sources: tuple[str, ...] = ("get_forecast: 84,099 MW at 16:00", "find_similar_days: 3 of 4 were peaks"),
    responses: list[ObjectionResponse] | None = None,
) -> AnalystDraft:
    return AnalystDraft(
        decision=decision,
        window=TimeWindow(start_hour=start, end_hour=end),
        confidence=0.7,
        dollars_at_stake=15000.0,
        evidence=[Evidence(claim=f"claim {i}", source=s) for i, s in enumerate(sources)],
        objection_responses=responses or [],
    )


GROUNDED_CALLS = [
    ToolCall(name="get_forecast", input={}, ok=True),
    ToolCall(name="find_similar_days", input={}, ok=True),
]


def analyst_ok(draft: AnalystDraft | None = None) -> AgentResult:
    return AgentResult(draft or make_draft(), None, list(GROUNDED_CALLS))


def review(verdict: str = "approve", objections: list[str] | None = None, round_: int = 0) -> AgentResult:
    return AgentResult(Review(verdict=verdict, objections=objections or [], round=round_), None, [])


class FakeToolbox:
    def __init__(self, names: list[str] | None = None, results: dict[str, str] | None = None):
        self.names = names if names is not None else ALL_TOOLS
        self.results = results or {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def tool_specs(self) -> list[dict[str, Any]]:
        return [
            {"name": n, "description": f"Fake {n}", "input_schema": {"type": "object", "properties": {}}}
            for n in self.names
        ]

    def call(self, name: str, arguments: dict[str, Any]) -> str:
        self.calls.append((name, arguments))
        result = self.results.get(name, '{"ok": true}')
        if isinstance(result, Exception):
            raise result
        return result


class ScriptedRunner:
    """Stands in for run_agent: returns scripted results per agent, in order."""

    def __init__(self, analyst: list[AgentResult], skeptic: list[AgentResult]):
        self.queues = {"AnalystDraft": list(analyst), "Review": list(skeptic)}
        self.inputs: list[tuple[str, str]] = []

    def __call__(self, client, settings, prompt, user_text, toolbox, output_model):
        self.inputs.append((output_model.__name__, user_text))
        return self.queues[output_model.__name__].pop(0)


def make_nodes(runner: ScriptedRunner) -> DecideNodes:
    return DecideNodes(
        client=None,
        toolbox=FakeToolbox(),
        analyst_prompt=Prompt(text="analyst prompt", version="analyst_test"),
        skeptic_prompt=Prompt(text="skeptic prompt", version="skeptic_test"),
        settings=DecideSettings(),
        runner=runner,
    )


def drive(nodes: DecideNodes, state: DecideState) -> DecideState:
    """Follow next_step like the LangGraph graph does (trace is appended)."""
    step = "analyst"
    for _ in range(25):
        update = getattr(nodes, step)(state)
        trace = state["trace"] + update.pop("trace", [])
        state = {**state, **update, "trace": trace}
        step = state["next_step"]
        if step == "end":
            return state
    raise AssertionError("loop did not finish")


@pytest.fixture
def case() -> Case:
    return make_case()


@pytest.fixture
def context() -> ScanContext:
    return make_context()


@pytest.fixture
def start(case, context) -> DecideState:
    return initial_state(case, context)
