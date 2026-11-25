"""Run the Analyst and Skeptic on the bench's evaluation cases and grade them.

Each case runs through the real graph (``decide.graph.run_case``) on the
bench's fake tools, at the scenario's 07:00 scan, with the scan masked
("D0 07:00", month, weekday/weekend): the agents never see the real date.
Each call is graded with ``decide.bench.grade_call`` (``agrees`` is the same
rule as the baseline backtest) and saved for the demo viewer with
``demo.save_run.save_run``.

This calls the Claude API and costs money. It needs ANTHROPIC_API_KEY in the
environment or in .env.

    python -m decide.run_bench E01 E05 E07            # the three fixed cases
    python -m decide.run_bench --all                  # all nine
    python -m decide.run_bench --all --analyst-prompt path/to/analyst_v3.md
    python -m decide.run_bench E05 --events-used 3    # no curtail days left: the cap
    python -m decide.run_bench --compare analyst_v2 analyst_v3   # from saved traces, no API calls
"""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from decide.bench import FakeTools, grade_call, load_cases, load_scenario
from decide.config import DecideSettings
from decide.graph import DecideResult, run_case
from decide.models import ScanContext
from schemas.case import Case
from schemas.risk_record import RiskRecord

TRACE_DIR = Path(__file__).resolve().parent.parent / "demo" / "traces"


def bench_case(case_id: str, events_used_this_month: int = 0) -> tuple[Case, ScanContext, FakeTools]:
    """The Case, masked ScanContext and toolbox for one bench case.

    The Case carries the real scan time (the scenario's ``meta.as_of``) for the
    record; the agents only ever see the masked label, month and day type.
    """
    scenario = load_scenario(case_id)
    tools = FakeTools(scenario, events_used_this_month=events_used_this_month)
    scan = scenario["scan"]
    as_of = datetime.fromisoformat(scenario["meta"]["as_of"])
    if as_of.hour != scan["current_hour"]:
        raise ValueError(f"{case_id}: meta.as_of {as_of} does not match scan hour {scan['current_hour']}")

    context = ScanContext.model_validate(
        {**tools.scan_context(), "scan_label": scan["label"], "month": scan["month"], "day_type": scan["day_type"]}
    )
    case = Case(
        case_id=case_id,
        created_at=as_of,
        operating_day=as_of.date(),
        risk_record=RiskRecord(timestamp=as_of, **scenario["risk_record"]),
    )
    return case, context, tools


def run_one(
    case_row: dict,
    *,
    settings: DecideSettings,
    client: Any = None,
    save: bool = True,
    events_used_this_month: int = 0,
) -> dict:
    """Run, grade and (optionally) save one case; returns a summary row.

    With ``events_used_this_month`` > 0 the case is labelled ``<id>-used<N>``
    (e.g. E05-used3), so a cap run never overwrites the case's normal trace and
    never enters ``compare``.
    """
    case, context, tools = bench_case(case_row["case_id"], events_used_this_month)
    if events_used_this_month:
        case = case.model_copy(update={"case_id": f"{case.case_id}-used{events_used_this_month}"})
    result: DecideResult = run_case(case, context, toolbox=tools, client=client, settings=settings)
    final = result.case.final_call
    grade = grade_call(final.model_dump(mode="json"), case_row)
    models = sorted({run.model for run in result.trace if run.model})

    if save:
        from demo.save_run import save_run

        save_run(
            result,
            scan_label=context.scan_label,
            expected=case_row["expected_decision"],
            grade=grade,
            model=", ".join(models) or settings.model,
        )
    return summary_row(result, grade, models)


def summary_row(result: DecideResult, grade: dict, models: list[str]) -> dict:
    final = result.case.final_call
    analyst = next((run.prompt_version for run in result.trace if run.agent == "analyst"), "?")
    return {
        "case": result.case.case_id,
        "expected": grade["expected"],
        "decision": final.decision,
        "window": f"{final.window.start_hour}-{final.window.end_hour}",
        "agrees": grade["agrees"],
        "outcome": result.outcome,
        "analyst": analyst,
        "models": ", ".join(models),
    }


def markdown_table(rows: list[dict], columns: list[str]) -> str:
    lines = ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    lines += ["| " + " | ".join(str(row.get(c, "")) for c in columns) + " |" for row in rows]
    return "\n".join(lines)


def compare(versions: list[str], trace_dir: Path = TRACE_DIR) -> str:
    """A table of ``agrees`` per case for each analyst prompt version, from saved traces."""
    rows = []
    totals = {v: 0 for v in versions}
    for case_row in load_cases():
        row = {"case": case_row["case_id"], "type": case_row["type"], "expected": case_row["expected_decision"]}
        for version in versions:
            files = sorted(trace_dir.glob(f"{case_row['case_id']}_*_{version}.json"))
            if not files:
                row[version] = "not run"
                continue
            saved = json.loads(files[-1].read_text(encoding="utf-8"))
            final = saved["case"]["final_call"]
            agrees = saved["grade"]["agrees"]
            totals[version] += bool(agrees)
            row[version] = f"{'yes' if agrees else 'no'} ({final['decision']} {final['window']['start_hour']}-{final['window']['end_hour']})"
        rows.append(row)
    rows.append({"case": "**agrees**", "type": "", "expected": "", **{v: f"**{totals[v]}/9**" for v in versions}})
    return markdown_table(rows, ["case", "type", "expected", *versions])


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("cases", nargs="*", help="case ids, e.g. E01 E05 E07")
    parser.add_argument("--all", action="store_true", help="all nine cases")
    parser.add_argument("--analyst-prompt", type=Path, help="run a different Analyst prompt file")
    parser.add_argument("--no-save", action="store_true", help="don't write demo/traces")
    parser.add_argument(
        "--events-used",
        type=int,
        default=0,
        metavar="N",
        help="curtail days already used this month (3 leaves none, to exercise the monthly cap)",
    )
    parser.add_argument("--compare", nargs="+", metavar="VERSION", help="compare saved runs, e.g. analyst_v2 analyst_v3")
    args = parser.parse_args(argv)

    if args.compare:
        print(compare(args.compare))
        return

    from sense.credentials import load_env_file

    load_env_file()  # ANTHROPIC_API_KEY from .env, if not already set
    settings = DecideSettings.from_env()
    if args.analyst_prompt:
        settings = replace(settings, analyst_prompt=args.analyst_prompt)

    wanted = {c.upper() for c in args.cases}
    rows = [r for r in load_cases() if args.all or r["case_id"] in wanted]
    if not rows:
        parser.error("name some cases (e.g. E01 E05 E07) or pass --all")

    summary = []
    for case_row in rows:
        print(f"Running {case_row['case_id']} ...", flush=True)
        summary.append(
            run_one(case_row, settings=settings, save=not args.no_save, events_used_this_month=args.events_used)
        )
    print()
    print(markdown_table(summary, ["case", "expected", "decision", "window", "agrees", "outcome", "analyst", "models"]))


if __name__ == "__main__":
    main()
