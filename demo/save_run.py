"""Save one Decide run as a JSON file for the demo viewer.

Works with the result of ``decide.graph.run_case`` (a DecideResult). Example::

    from decide.bench import grade_call
    from demo.save_run import save_run

    result = run_case(case, context, toolbox=tools)
    grade = grade_call(result.case.final_call.model_dump(mode="json"), case_row)
    save_run(result, scan_label="D0 07:00", expected="curtail", grade=grade, model="<model id>")

The file name is <case_id>_<scan hour>_<analyst prompt version>.json, so runs of the
same case under different prompt versions or scan hours never overwrite each other.
"""

import json
from pathlib import Path

TRACE_DIR = Path(__file__).parent / "traces"


def save_run(
    result,
    *,
    scan_label: str,
    expected: str | None = None,
    grade: dict | None = None,
    model: str | None = None,
) -> Path:
    version = next((item.prompt_version for item in result.trace if item.agent == "analyst"), "unknown")
    scan_hour = "".join(ch for ch in scan_label.split()[-1] if ch.isdigit()) or "scan"
    run = {
        "case_id": result.case.case_id,
        "scan_label": scan_label,
        "outcome": result.outcome,
        "case": result.case.model_dump(mode="json"),
        "trace": [item.model_dump(mode="json") for item in result.trace],
        "expected": {"decision": expected} if expected else None,
        "grade": grade,  # from decide.bench.grade_call, so the viewer uses the eval rule
        "model": model,
    }
    TRACE_DIR.mkdir(exist_ok=True)
    path = TRACE_DIR / f"{result.case.case_id}_{scan_hour}_{version}.json"
    path.write_text(json.dumps(run, indent=2), encoding="utf-8")
    return path
