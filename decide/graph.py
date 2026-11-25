"""The Decide stage as a LangGraph graph: Analyst <-> Skeptic, then finalize.

The Case is the graph's shared state (design_decisions.md "Orchestration").
Routing follows each node's ``next_step``, so the loop limits and fallbacks in
``decide.nodes`` are the only place the flow is decided.

Usage::

    result = run_case(case, context, toolbox=toolbox)
    result.case.final_call   # what delivery (step 7) may send
    result.trace             # every agent run, with prompt versions and tool calls
"""

from dataclasses import dataclass
from typing import Any

import anthropic
from langgraph.graph import END, START, StateGraph

from decide.config import DecideSettings
from decide.models import AgentRun, Outcome, ScanContext
from decide.nodes import DecideNodes, DecideState, initial_state
from decide.prompts import load_prompt
from decide.tools import Toolbox
from schemas.case import Case

_ROUTES = {"analyst": "analyst", "skeptic": "skeptic", "finalize": "finalize"}


def _next_step(state: DecideState) -> str:
    return state["next_step"]


def build_graph(nodes: DecideNodes):
    graph = StateGraph(DecideState)
    graph.add_node("analyst", nodes.analyst)
    graph.add_node("skeptic", nodes.skeptic)
    graph.add_node("finalize", nodes.finalize)
    graph.add_edge(START, "analyst")
    graph.add_conditional_edges("analyst", _next_step, _ROUTES)
    graph.add_conditional_edges("skeptic", _next_step, _ROUTES)
    graph.add_edge("finalize", END)
    return graph.compile()


@dataclass
class DecideResult:
    case: Case
    outcome: Outcome
    trace: list[AgentRun]


def run_case(
    case: Case,
    context: ScanContext,
    *,
    toolbox: Toolbox,
    client: Any | None = None,
    settings: DecideSettings | None = None,
    nodes: DecideNodes | None = None,
) -> DecideResult:
    """Run the Analyst-Skeptic loop for one case and return the filled case."""
    if nodes is None:
        settings = settings or DecideSettings.from_env()
        nodes = DecideNodes(
            client=client or anthropic.Anthropic(),
            toolbox=toolbox,
            analyst_prompt=load_prompt(settings.analyst_prompt),
            skeptic_prompt=load_prompt(settings.skeptic_prompt),
            settings=settings,
        )
    # At most 3 rounds x (2 Analyst + 2 Skeptic attempts) + finalize = 13 steps.
    final = build_graph(nodes).invoke(initial_state(case, context), {"recursion_limit": 25})
    return DecideResult(case=final["case"], outcome=final["outcome"], trace=final["trace"])
