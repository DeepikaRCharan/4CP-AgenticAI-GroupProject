"""Analyst-Skeptic test bench: fake tools, scenario files and checks.

    from decide.bench import FakeTools, TOOL_SPECS, load_scenario
    tools = FakeTools(load_scenario("E01"))
    tools.call("get_risk_score")
    tools.log          # every call, for the code checks

See decide/bench/README.md.
"""

from decide.bench.checks import check_analyst_call, check_review, grade_call
from decide.bench.scenario import load_cases, load_scenario
from decide.bench.tools import GRID_DATA_TOOLS, TOOL_NAMES, TOOL_SPECS, FakeTools

__all__ = [
    "FakeTools",
    "TOOL_SPECS",
    "TOOL_NAMES",
    "GRID_DATA_TOOLS",
    "load_scenario",
    "load_cases",
    "check_analyst_call",
    "check_review",
    "grade_call",
]
