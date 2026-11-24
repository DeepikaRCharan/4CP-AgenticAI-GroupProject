"""Run one agent (Analyst or Skeptic): a Claude tool-use loop that ends in JSON.

The agent may call only the toolbox's read-only tools. Its final answer is
constrained to the output model's JSON schema (structured outputs) and then
validated with Pydantic, so a malformed answer comes back as a failure the
orchestrator can send back, never as a half-parsed object.
"""

from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

import anthropic
from pydantic import BaseModel, ValidationError

from decide.config import DecideSettings
from decide.models import ToolCall
from decide.prompts import Prompt
from decide.tools import Toolbox, checked_specs

T = TypeVar("T", bound=BaseModel)

# On a safety-classifier refusal, the API re-runs the request on Anthropic's
# recommended fallback model instead of returning the refusal.
FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass
class AgentResult(Generic[T]):
    output: T | None
    error: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    model: str | None = None  # the model that answered last; a refusal fallback can switch it


def _run_tool(toolbox: Toolbox, allowed: set[str], block: Any, log: list[ToolCall]) -> dict[str, Any]:
    arguments = block.input if isinstance(block.input, dict) else {}
    if block.name not in allowed:
        log.append(ToolCall(name=block.name, input=arguments, ok=False))
        return {
            "type": "tool_result",
            "tool_use_id": block.id,
            "content": f"Tool '{block.name}' is not available.",
            "is_error": True,
        }
    try:
        content = toolbox.call(block.name, arguments)
    except Exception as exc:  # a failed tool is reported to the agent, not raised
        log.append(ToolCall(name=block.name, input=arguments, ok=False))
        return {
            "type": "tool_result",
            "tool_use_id": block.id,
            "content": f"Tool error: {exc}",
            "is_error": True,
        }
    log.append(ToolCall(name=block.name, input=arguments, ok=True))
    return {"type": "tool_result", "tool_use_id": block.id, "content": content}


def _summarise(error: ValidationError) -> str:
    parts = []
    for item in error.errors()[:5]:
        where = ".".join(str(part) for part in item["loc"]) or "output"
        parts.append(f"{where}: {item['msg']}")
    return "; ".join(parts)


def run_agent(
    client: Any,
    settings: DecideSettings,
    prompt: Prompt,
    user_text: str,
    toolbox: Toolbox,
    output_model: type[T],
) -> AgentResult[T]:
    """Run the tool-use loop until the agent answers or a limit is hit.

    API errors (auth, rate limits after the SDK's retries, network) are raised:
    a scan that cannot reach the model should fail loudly, not guess.
    """
    tools = checked_specs(toolbox)
    allowed = {spec["name"] for spec in tools}
    schema = anthropic.transform_schema(output_model)
    messages: list[dict[str, Any]] = [{"role": "user", "content": user_text}]
    log: list[ToolCall] = []
    model: str | None = None

    def result(output: T | None, error: str | None = None) -> AgentResult[T]:
        return AgentResult(output, error, log, model)

    for _ in range(settings.max_tool_turns + 1):
        response = client.beta.messages.create(
            model=settings.model,
            max_tokens=settings.max_tokens,
            system=prompt.text,
            tools=tools,
            messages=messages,
            output_config={
                "effort": settings.effort,
                "format": {"type": "json_schema", "schema": schema},
            },
            cache_control={"type": "ephemeral"},
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )
        model = getattr(response, "model", None) or model

        if response.stop_reason == "refusal":
            return result(None, "The model declined to answer (refusal).")
        if response.stop_reason == "max_tokens":
            return result(None, "The answer was cut off at max_tokens.")
        if response.stop_reason == "pause_turn":
            messages.append({"role": "assistant", "content": response.content})
            continue
        if response.stop_reason == "tool_use":
            # Thinking and tool_use blocks go back unchanged.
            messages.append({"role": "assistant", "content": response.content})
            results = [
                _run_tool(toolbox, allowed, block, log)
                for block in response.content
                if block.type == "tool_use"
            ]
            messages.append({"role": "user", "content": results})
            continue

        text = "".join(block.text for block in response.content if block.type == "text")
        try:
            return result(output_model.model_validate_json(text))
        except ValidationError as exc:  # also covers text that is not JSON at all
            return result(
                None,
                f"Output fits the schema: the answer is not a valid {output_model.__name__} ({_summarise(exc)}).",
            )

    return result(None, f"Stopped after {settings.max_tool_turns} tool turns without an answer.")
