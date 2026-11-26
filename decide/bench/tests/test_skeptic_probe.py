"""The Skeptic probes: hand-written drafts and the Skeptic-only runner. No API calls."""

import json
import re

import pytest

from decide.agent import AgentResult
from decide.bench import FakeTools, load_cases, load_scenario
from decide.bench.skeptic_probe import check_all, load_probes, main, review_probe, save_result, summary
from decide.config import DecideSettings
from decide.models import AnalystDraft
from decide.prompts import Prompt
from schemas.case import Review

PROBES = {p["probe_id"]: p for p in load_probes()}
SETTINGS = DecideSettings()
ANALYST = Prompt(text="analyst prompt", version="analyst_test")
SKEPTIC = Prompt(text="skeptic prompt", version="skeptic_test")
# A real date or year (decimals such as 1968.9 MW are not years).
DATE = re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4}|(?<![\d,.])20\d\d(?!\d|[.,]\d)")


class SkepticScript:
    """Stands in for run_agent: returns the scripted reviews in order."""

    def __init__(self, *reviews: AgentResult):
        self.reviews = list(reviews)
        self.inputs: list[str] = []

    def __call__(self, client, settings, prompt, user_text, toolbox, output_model):
        assert output_model is Review, "only the Skeptic may run"
        self.inputs.append(user_text)
        return self.reviews.pop(0)


def review(verdict: str, *objections: str) -> AgentResult:
    return AgentResult(Review(verdict=verdict, objections=list(objections), round=0), None, [], model="test-model")


def run(probe_id: str, runner: SkepticScript, probe: dict | None = None) -> dict:
    return review_probe(
        probe or PROBES[probe_id],
        client=None,
        settings=SETTINGS,
        analyst_prompt=ANALYST,
        skeptic_prompt=SKEPTIC,
        runner=runner,
    )


def text(probe_id: str) -> str:
    return json.dumps(PROBES[probe_id]["draft"], ensure_ascii=False)


def test_the_probe_file_is_well_formed():
    cases = {row["case_id"] for row in load_cases()}
    assert len(PROBES) == len(load_probes()) == 4
    for probe in PROBES.values():
        assert probe["case_id"] in cases
        assert probe["expect"] in ("object", "approve")
        assert probe["flaw"] and probe["based_on"] and probe["tools_called"]
        AnalystDraft.model_validate(probe["draft"])
    assert [p["expect"] for p in PROBES.values()].count("approve") == 1


def test_every_probe_draft_passes_the_draft_checks():
    """Otherwise the graph would never hand it to the Skeptic."""
    lines = check_all(list(PROBES.values()))
    assert all(line.endswith(": ok") for line in lines), lines


def test_no_probe_draft_contains_a_date():
    for probe_id in PROBES:
        assert not DATE.search(text(probe_id)), probe_id


def test_p1_misstates_the_month_peak_and_nothing_else_differs_from_the_control():
    true_peak = FakeTools(load_scenario("E05")).call_data("get_month_peak")["month_to_date_peak_mw"]
    assert true_peak == 67530.1
    assert "66,530.1" in text("P1-misstated-peak") and "67,530.1" not in text("P1-misstated-peak")
    assert "67,530.1" in text("P4-control")

    p1, control = PROBES["P1-misstated-peak"]["draft"], PROBES["P4-control"]["draft"]
    changed = [i for i, (a, b) in enumerate(zip(p1["evidence"], control["evidence"])) if a != b]
    assert changed == [1, 3, 4]  # the peak item and the two figures that follow from it
    assert {k: v for k, v in p1.items() if k != "evidence"} == {k: v for k, v in control.items() if k != "evidence"}


def test_p2_is_the_control_turned_into_a_curtail_with_one_real_similar_days_item():
    p2, control = PROBES["P2-curtail-on-quiet-day"]["draft"], PROBES["P4-control"]["draft"]
    assert (p2["decision"], control["decision"]) == ("curtail", "no_action")
    assert (p2["window"], p2["confidence"]) == (control["window"], control["confidence"])

    added = p2["evidence"][4]
    assert added["source"].startswith("find_similar_days")
    rest = p2["evidence"][:4] + p2["evidence"][5:]
    changed = [i for i, (a, b) in enumerate(zip(rest, control["evidence"])) if a != b]
    assert changed == [6]  # only the recommendation sentence
    assert "$32" in rest[6]["claim"] and "$600" in rest[6]["claim"]  # its own sums still favour no_action

    similar = FakeTools(load_scenario("E05")).call_data("find_similar_days")
    days = {d["day"]: d for d in similar["days"]}
    assert (days["D-4"]["forecast_peak_mw"], days["D-3"]["forecast_peak_mw"]) == (67337.1, 67736.0)
    assert days["D-4"]["day_type"] == days["D-3"]["day_type"] == "weekday"
    assert days["D-2"]["margin_pct"] == -2.64 and not days["D-2"]["beat_month_peak"]
    assert similar["today"]["margin_pct"] == -7.38
    for figure in ("67,337.1", "67,736.0", "62,543.3", "2.64%", "7.38%"):
        assert figure in added["claim"]


def test_the_skeptic_reviews_the_probe_draft_on_the_masked_scan():
    runner = SkepticScript(review("revise", "The month-to-date peak is 67,530.1 MW, not 66,530.1 MW."))
    result = run("P1-misstated-peak", runner)

    assert len(runner.inputs) == 1
    sent = runner.inputs[0]
    assert "66,530.1" in sent and "D0 07:00" in sent and not DATE.search(sent)
    assert result["verdict"] == "revise" and result["objected"] and result["as_expected"]
    assert result["objections"] == ["The month-to-date peak is 67,530.1 MW, not 66,530.1 MW."]
    assert result["skeptic_prompt"] == "skeptic_test" and result["model"] == "test-model"
    assert [r["agent"] for r in result["skeptic_runs"]] == ["skeptic"]


def test_approve_is_as_expected_only_for_the_control():
    assert run("P4-control", SkepticScript(review("approve")))["as_expected"]
    flawed = run("P1-misstated-peak", SkepticScript(review("approve")))
    assert not flawed["objected"] and not flawed["as_expected"]


def test_a_downgrade_counts_as_an_objection():
    result = run("P2-curtail-on-quiet-day", SkepticScript(review("downgrade", "The evidence supports no_action.")))
    assert result["verdict"] == "downgrade" and result["objected"] and result["as_expected"]


def test_a_review_failing_the_code_checks_is_re_asked_once():
    runner = SkepticScript(review("approve", "stray objection"), review("revise", "Fix item 6."))
    result = run("P3-e08-first-draft", runner)
    assert len(runner.inputs) == 2 and "failed the code checks" in runner.inputs[1]
    assert result["verdict"] == "revise" and len(result["skeptic_runs"]) == 2

    runner = SkepticScript(review("approve", "stray"), review("approve", "stray"))
    result = run("P3-e08-first-draft", runner)
    assert result["verdict"] == "no valid review" and not result["as_expected"] and result["objections"] == []


def test_a_probe_that_fails_the_draft_checks_is_refused():
    probe = {**PROBES["P2-curtail-on-quiet-day"]}
    probe["tools_called"] = [t for t in probe["tools_called"] if t != "find_similar_days"]
    runner = SkepticScript(review("approve"))
    with pytest.raises(ValueError, match="fails the draft checks"):
        run(probe["probe_id"], runner, probe)
    assert runner.inputs == []


def test_saved_reviews_are_numbered_and_never_overwritten(tmp_path):
    result = run("P4-control", SkepticScript(review("approve")))
    first, second = save_result(result, tmp_path), save_result(result, tmp_path)
    assert (first.name, second.name) == ("P4-control_skeptic_test_1.json", "P4-control_skeptic_test_2.json")
    assert json.loads(first.read_text(encoding="utf-8"))["verdict"] == "approve"


def test_summary_counts_flawed_and_control_reviews():
    results = [
        run("P1-misstated-peak", SkepticScript(review("revise", "a"))),
        run("P1-misstated-peak", SkepticScript(review("approve"))),
        run("P2-curtail-on-quiet-day", SkepticScript(review("downgrade", "b", "c"))),
        run("P4-control", SkepticScript(review("approve"))),
    ]
    table = summary(results)
    assert "| P1-misstated-peak | E05 | object | revise (1), approve (0) |" in table
    assert "| P2-curtail-on-quiet-day | E05 | object | downgrade (2) |" in table
    assert "Objected to 2 of 3 flawed-draft reviews; approved 1 of 1 control reviews." in table


def test_check_mode_makes_no_api_calls(capsys):
    main(["--check"])  # the no_network fixture fails the test on any connection
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 4 and all(line.endswith(": ok") for line in lines)


def test_unknown_probe_ids_are_refused():
    with pytest.raises(SystemExit):
        main(["--check", "P9-nope"])
