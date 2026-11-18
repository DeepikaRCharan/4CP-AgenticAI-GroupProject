"""Prompt loading, and the LangGraph wiring (skipped where LangGraph can't load)."""

import pytest

from decide.config import PROMPT_DIR
from decide.models import ObjectionResponse
from decide.nodes import initial_state
from decide.prompts import load_prompt
from decide.tests.conftest import (
    ScriptedRunner,
    analyst_ok,
    drive,
    make_case,
    make_context,
    make_draft,
    make_nodes,
    review,
)


def test_prompt_version_is_read_from_the_file(tmp_path):
    path = tmp_path / "analyst.md"
    path.write_text("# Analyst prompt\n\nVersion: analyst_v2. Any edit bumps it.\n", encoding="utf-8")
    assert load_prompt(path).version == "analyst_v2"


def test_prompt_without_a_version_is_refused(tmp_path):
    path = tmp_path / "skeptic.md"
    path.write_text("# Skeptic prompt\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Version"):
        load_prompt(path)


@pytest.mark.parametrize("name", ["analyst", "skeptic"])
def test_team_prompts_have_versions(name):
    path = PROMPT_DIR / f"{name}.md"
    if not path.exists():
        pytest.skip("decide/prompts/ arrives with PR #7")
    assert load_prompt(path).version.startswith(f"{name}_v")


def test_langgraph_matches_the_node_loop():
    pytest.importorskip("langgraph", exc_type=ImportError)
    from decide.graph import run_case

    # A failed check, a revise round, then approval: every edge in the graph.
    objection = "Window starts too early"
    answer = ObjectionResponse(objection=objection, response="accept", reason="Kept the 4 p.m. start")
    script = dict(
        analyst=[analyst_ok(make_draft(start=10, end=12)), analyst_ok(), analyst_ok(make_draft(responses=[answer]))],
        skeptic=[review("revise", [objection]), review("approve")],
    )

    case, context = make_case(), make_context()
    expected = drive(make_nodes(ScriptedRunner(**script)), initial_state(case, context))
    result = run_case(case, context, toolbox=None, nodes=make_nodes(ScriptedRunner(**script)))

    assert result.outcome == expected["outcome"] == "approved"
    assert result.case == expected["case"]
    assert [(r.agent, r.round, r.attempt) for r in result.trace] == [
        (r.agent, r.round, r.attempt) for r in expected["trace"]
    ]
