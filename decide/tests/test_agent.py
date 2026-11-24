"""The agent tool-use loop, with a fake Claude client (no network, no key)."""

import json
from types import SimpleNamespace

import pytest

from decide.agent import FALLBACK_BETA, run_agent
from decide.config import DecideSettings
from decide.models import AnalystDraft
from decide.prompts import Prompt
from decide.tests.conftest import FakeToolbox, make_draft
from decide.tools import ToolNotAllowedError

PROMPT = Prompt(text="You are the Analyst.", version="analyst_test")
SETTINGS = DecideSettings(max_tool_turns=3)


def text(value: str):
    return SimpleNamespace(type="text", text=value)


def tool_use(name: str, id_: str = "t1", arguments=None):
    return SimpleNamespace(type="tool_use", name=name, id=id_, input=arguments or {})


def reply(stop_reason: str, *blocks, model: str = "claude-opus-5-5"):
    return SimpleNamespace(stop_reason=stop_reason, content=list(blocks), model=model)


class FakeClient:
    """Mimics client.beta.messages.create with scripted responses."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        # Record a copy: the agent keeps appending to the same messages list.
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        return self.responses.pop(0)


DRAFT_JSON = make_draft().model_dump_json()


def run(client, toolbox=None):
    return run_agent(client, SETTINGS, PROMPT, "Scan input", toolbox or FakeToolbox(), AnalystDraft)


def test_tool_calls_then_structured_answer():
    toolbox = FakeToolbox(results={"get_forecast": '{"peak_mw": 84099}'})
    client = FakeClient(
        reply("tool_use", tool_use("get_forecast", "a", {"hours": [16]}), tool_use("find_similar_days", "b")),
        reply("end_turn", text(DRAFT_JSON)),
    )
    result = run(client, toolbox)

    assert result.error is None
    assert result.output == make_draft()
    assert [(c.name, c.ok) for c in result.tool_calls] == [("get_forecast", True), ("find_similar_days", True)]
    assert toolbox.calls == [("get_forecast", {"hours": [16]}), ("find_similar_days", {})]

    # Both tool results go back in one user message, matched by tool_use_id.
    results = client.requests[1]["messages"][-1]["content"]
    assert [r["tool_use_id"] for r in results] == ["a", "b"]
    assert results[0]["content"] == '{"peak_mw": 84099}'


def test_request_uses_structured_output_effort_and_fallbacks():
    client = FakeClient(reply("end_turn", text(DRAFT_JSON)))
    run(client)
    request = client.requests[0]

    assert request["model"] == "claude-opus-5-5"
    assert request["system"] == PROMPT.text
    assert request["output_config"]["effort"] == "high"
    assert request["output_config"]["format"]["type"] == "json_schema"
    assert request["betas"] == [FALLBACK_BETA] and request["fallbacks"] == "default"
    assert sorted(t["name"] for t in request["tools"]) == sorted(FakeToolbox().names)


def test_records_the_model_that_actually_answered():
    client = FakeClient(
        reply("tool_use", tool_use("get_forecast")),
        reply("end_turn", text(DRAFT_JSON), model="claude-opus-4-8"),  # a refusal fallback switched it
    )
    assert run(client).model == "claude-opus-4-8"


def test_tool_outside_the_toolbox_is_refused_not_run():
    toolbox = FakeToolbox(names=["get_forecast"])
    client = FakeClient(reply("tool_use", tool_use("get_weather")), reply("end_turn", text(DRAFT_JSON)))
    result = run(client, toolbox)

    assert toolbox.calls == []
    assert result.tool_calls[0].ok is False
    assert client.requests[1]["messages"][-1]["content"][0]["is_error"] is True


def test_failing_tool_is_reported_to_the_agent():
    toolbox = FakeToolbox(results={"get_forecast": RuntimeError("ERCOT API timed out")})
    client = FakeClient(reply("tool_use", tool_use("get_forecast")), reply("end_turn", text(DRAFT_JSON)))
    result = run(client, toolbox)

    sent = client.requests[1]["messages"][-1]["content"][0]
    assert sent["is_error"] is True and "timed out" in sent["content"]
    assert result.tool_calls[0].ok is False and result.output is not None


def test_answer_that_breaks_the_schema_is_a_failure():
    bad = make_draft().model_dump()
    bad["window"] = {"start_hour": 18, "end_hour": 16}  # start after end

    result = run(FakeClient(reply("end_turn", text(json.dumps(bad)))))
    assert result.output is None and result.error.startswith("Output fits the schema")

    result = run(FakeClient(reply("end_turn", text("I recommend curtailing."))))
    assert result.output is None and "not a valid AnalystDraft" in result.error


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_refusal_and_truncation_are_failures(stop_reason):
    result = run(FakeClient(reply(stop_reason, text("{"))))
    assert result.output is None and result.error


def test_tool_turn_limit():
    client = FakeClient(*[reply("tool_use", tool_use("get_forecast", f"t{i}")) for i in range(5)])
    result = run(client)
    assert result.output is None and "tool turns" in result.error
    assert len(client.requests) == SETTINGS.max_tool_turns + 1


def test_write_tools_never_reach_the_model():
    toolbox = FakeToolbox(names=["get_forecast", "add_lesson"])
    client = FakeClient(reply("end_turn", text(DRAFT_JSON)))
    with pytest.raises(ToolNotAllowedError, match="add_lesson"):
        run(client, toolbox)
    assert client.requests == []
