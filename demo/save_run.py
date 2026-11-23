"""Save one Decide run as a JSON file for the demo viewer.

Works with the result of ``decide.graph.run_case`` (a DecideResult). Example::

    from demo.save_run import save_run
    result = run_case(case, context, toolbox=tools)
    save_run(result, scan_label="D0 07:00", expected="curtail", model="<model id>")
"""

import json
from pathlib import Path

TRACE_DIR = Path(__file__).parent / "traces"


def save_run(result, *, scan_label: str, expected: str | None = None, model: str | None = None) -> Path:
    run = {
        "case_id": result.case.case_id,
        "scan_label": scan_label,
        "outcome": result.outcome,
        "case": result.case.model_dump(mode="json"),
        "trace": [item.model_dump(mode="json") for item in result.trace],
        "expected": {"decision": expected} if expected else None,
        "model": model,
    }
    TRACE_DIR.mkdir(exist_ok=True)
    path = TRACE_DIR / f"{result.case.case_id}.json"
    path.write_text(json.dumps(run, indent=2), encoding="utf-8")
    return path
