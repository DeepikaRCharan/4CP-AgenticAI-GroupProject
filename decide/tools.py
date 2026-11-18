"""The read-only tools the Analyst and Skeptic may call.

Agents reach data only through the MCP servers (CLAUDE.md). The orchestrator
enforces that here: a toolbox offering any tool outside ``READ_ONLY_TOOLS`` is
refused before an agent runs, so no write or send tool can reach a model.
"""

from typing import Any, Protocol

GRID_TOOLS = frozenset({"get_intervals", "get_forecast", "get_month_peak", "get_risk_score"})

READ_ONLY_TOOLS = GRID_TOOLS | frozenset(
    {
        "get_weather",
        "find_similar_days",
        "get_past_calls",
        "search_docs",
        "search_lessons",
        "get_profile",
        "get_curtail_cost",
    }
)


class Toolbox(Protocol):
    """What the agents use to reach the tool servers.

    The MCP adapter implements this in live and replay mode; tests use fakes.
    """

    def tool_specs(self) -> list[dict[str, Any]]:
        """Anthropic tool definitions: name, description, input_schema."""
        ...

    def call(self, name: str, arguments: dict[str, Any]) -> str:
        """Run one tool and return its result as text (usually JSON)."""
        ...


class ToolNotAllowedError(ValueError):
    """A toolbox offered a tool outside the read-only allowlist."""


def checked_specs(toolbox: Toolbox) -> list[dict[str, Any]]:
    """The toolbox's tool definitions, refusing anything not read-only."""
    specs = toolbox.tool_specs()
    names = [spec["name"] for spec in specs]
    not_allowed = sorted(set(names) - READ_ONLY_TOOLS)
    if not_allowed:
        raise ToolNotAllowedError(f"Agents may only get read-only tools; refused: {', '.join(not_allowed)}")
    if len(names) != len(set(names)):
        raise ToolNotAllowedError("Toolbox lists the same tool more than once")
    return specs
