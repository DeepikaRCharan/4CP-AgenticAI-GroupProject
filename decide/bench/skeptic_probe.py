"""Run the Skeptic alone on hand-written drafts with known flaws.

One question: does the Skeptic object to a draft that has a known flaw, and
approve one that doesn't? The drafts are in ``skeptic_probes.json``, each with
its flaw written out. The Skeptic reviews each one exactly as in the graph
(``DecideNodes.skeptic``: same prompt, same tools, same code checks on its
review, re-asked once if the review fails them). The Analyst never runs, and
nothing goes back to it.

This calls the Claude API and costs money: one Skeptic run per probe per
repeat. It needs ANTHROPIC_API_KEY in the environment or in .env.

    python -m decide.bench.skeptic_probe --check       # code checks only, no API calls
    python -m decide.bench.skeptic_probe               # all four probes once
    python -m decide.bench.skeptic_probe --repeat 2    # each probe twice
    python -m decide.bench.skeptic_probe P1-misstated-peak P4-control
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from decide.agent import run_agent
from decide.checks import check_draft
from decide.config import DecideSettings
from decide.inputs import current_hour
from decide.models import AgentRun, AnalystDraft, ScanContext
from decide.nodes import DecideNodes, initial_state
from decide.prompts import Prompt, load_prompt
from decide.run_bench import bench_case, markdown_table
from schemas.case import Case

PROBES_PATH = Path(__file__).resolve().parent / "skeptic_probes.json"
OUT_DIR = Path(__file__).resolve().parent / "skeptic_probe_runs"


def load_probes(path: Path = PROBES_PATH) -> list[dict]:
    return json.loads(Path(path).read_text(encoding="utf-8"))["probes"]


def draft_failures(probe: dict, case: Case, context: ScanContext, draft: AnalystDraft) -> list[str]:
    """The Analyst-side code checks, as the graph runs them before the Skeptic."""
    return check_draft(
        draft,
        current_hour=current_hour(case),
        notice_hours=context.notice_hours,
        tools_called=probe["tools_called"],
        objections=[],
        events_left_this_month=context.events_left_this_month,
        curtailed_earlier_today=context.curtailed_earlier_today,
    )


def review_probe(
    probe: dict,
    *,
    client: Any,
    settings: DecideSettings,
    analyst_prompt: Prompt,
    skeptic_prompt: Prompt,
    runner=run_agent,
) -> dict:
    """One Skeptic review of one probe draft, on a fresh toolbox for its case."""
    case, context, tools = bench_case(probe["case_id"])
    draft = AnalystDraft.model_validate(probe["draft"])
    failures = draft_failures(probe, case, context, draft)
    if failures:  # such a draft would never reach the Skeptic
        raise ValueError(f"{probe['probe_id']} fails the draft checks: {failures}")

    nodes = DecideNodes(
        client=client,
        toolbox=tools,
        analyst_prompt=analyst_prompt,
        skeptic_prompt=skeptic_prompt,
        settings=settings,
        runner=runner,
    )
    state = {
        **initial_state(case, context),
        "case": case.model_copy(update={"call": draft.to_call()}),  # as the Analyst node leaves it
        "draft": draft,
        "analyst_tools_called": list(probe["tools_called"]),
    }
    runs: list[AgentRun] = []
    while True:
        update = nodes.skeptic(state)
        runs += update.pop("trace")
        state = {**state, **update}
        if update.get("next_step") != "skeptic":  # re-asked only when the review failed the code checks
            break

    last = runs[-1]
    review = last.output if last.output is not None and not last.failures else None
    verdict = review["verdict"] if review else "no valid review"
    objected = verdict in ("revise", "downgrade")
    return {
        "probe_id": probe["probe_id"],
        "case_id": probe["case_id"],
        "expect": probe["expect"],
        "flaw": probe["flaw"],
        "verdict": verdict,
        "objected": objected,
        "as_expected": objected if probe["expect"] == "object" else verdict == "approve",
        "objections": review["objections"] if review else [],
        "skeptic_prompt": skeptic_prompt.version,
        "model": last.model or settings.model,
        "skeptic_runs": [run.model_dump(mode="json") for run in runs],
    }


def save_result(result: dict, out_dir: Path = OUT_DIR) -> Path:
    """Write one review; repeats and later runs get the next number, never overwrite."""
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{result['probe_id']}_{result['skeptic_prompt']}"
    n = len(list(out_dir.glob(f"{stem}_*.json"))) + 1
    path = out_dir / f"{stem}_{n}.json"
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def summary(results: list[dict]) -> str:
    """A table per probe (verdict and objection count for each run) and the totals."""
    rows: dict[str, dict] = {}
    for r in results:
        row = rows.setdefault(
            r["probe_id"], {"probe": r["probe_id"], "case": r["case_id"], "expect": r["expect"], "runs": []}
        )
        row["runs"].append(f"{r['verdict']} ({len(r['objections'])})")
    for row in rows.values():
        row["Skeptic"] = ", ".join(row.pop("runs"))
    flawed = [r for r in results if r["expect"] == "object"]
    control = [r for r in results if r["expect"] == "approve"]
    totals = (
        f"Objected to {sum(r['objected'] for r in flawed)} of {len(flawed)} flawed-draft reviews; "
        f"approved {sum(r['as_expected'] for r in control)} of {len(control)} control reviews. "
        "An objection counts here whatever it says: read it to see whether it names the flaw."
    )
    return markdown_table(list(rows.values()), ["probe", "case", "expect", "Skeptic"]) + "\n\n" + totals


def check_all(probes: list[dict]) -> list[str]:
    """No API calls: each probe's draft validates and passes the draft checks."""
    lines = []
    for probe in probes:
        case, context, _ = bench_case(probe["case_id"])
        draft = AnalystDraft.model_validate(probe["draft"])
        failures = draft_failures(probe, case, context, draft)
        status = "ok" if not failures else "FAILS: " + "; ".join(failures)
        lines.append(f"{probe['probe_id']} ({probe['case_id']}, {draft.decision}, expect {probe['expect']}): {status}")
    return lines


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("probes", nargs="*", help="probe ids (default: all), e.g. P1-misstated-peak")
    parser.add_argument("--repeat", type=int, default=1, metavar="N", help="Skeptic reviews per probe (default 1)")
    parser.add_argument("--check", action="store_true", help="run the draft checks only; no API calls")
    parser.add_argument("--no-save", action="store_true", help=f"don't write {OUT_DIR.name}/")
    args = parser.parse_args(argv)
    if args.repeat < 1:
        parser.error("--repeat must be at least 1")

    probes = load_probes()
    if args.probes:
        unknown = set(args.probes) - {p["probe_id"] for p in probes}
        if unknown:
            parser.error(f"unknown probe(s): {', '.join(sorted(unknown))}")
        probes = [p for p in probes if p["probe_id"] in args.probes]

    if args.check:
        print("\n".join(check_all(probes)))
        return

    import anthropic

    from sense.credentials import load_env_file

    load_env_file()  # ANTHROPIC_API_KEY from .env, if not already set
    settings = DecideSettings.from_env()
    client = anthropic.Anthropic()
    analyst_prompt, skeptic_prompt = load_prompt(settings.analyst_prompt), load_prompt(settings.skeptic_prompt)

    results = []
    for probe in probes:
        for i in range(args.repeat):
            print(f"Skeptic on {probe['probe_id']} ({i + 1}/{args.repeat}) ...", flush=True)
            result = review_probe(
                probe, client=client, settings=settings, analyst_prompt=analyst_prompt, skeptic_prompt=skeptic_prompt
            )
            results.append(result)
            if not args.no_save:
                print(f"  saved {save_result(result).name}")
            for objection in result["objections"]:
                print(f"  - {objection}")
    print()
    print(summary(results))


if __name__ == "__main__":
    main()
