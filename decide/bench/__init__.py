"""Analyst-Skeptic test bench: fake tools, scenario files and grading.

    from decide.bench import FakeTools, load_scenario
    tools = FakeTools(load_scenario("E01"))   # implements the orchestrator's Toolbox
    tools.call("get_risk_score", {})          # JSON text, as an agent sees it
    tools.tool_calls()                        # [{name, input, ok}, ...] for the code checks

See decide/bench/README.md.
"""

from decide.bench.grading import grade_call
from decide.bench.scenario import load_cases, load_scenario
from decide.bench.tools import TOOL_NAMES, TOOL_SPECS, FakeTools, cost_sensitivity_facilities, load_facility

__all__ = [
    "FakeTools", "TOOL_SPECS", "TOOL_NAMES", "load_facility", "cost_sensitivity_facilities",
    "load_scenario", "load_cases", "grade_call",
]
