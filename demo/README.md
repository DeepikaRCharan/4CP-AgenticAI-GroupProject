# Demo viewer

Shows saved Analyst and Skeptic runs: the risk score, each agent round, anything the code stopped, and the final call. It makes no model calls, so it is free and cannot fail during a presentation.

```
pip install -r demo/requirements.txt
streamlit run demo/app.py
```

## Saving a run

After `run_case(...)`, call `save_run` from `demo/save_run.py`. It writes `demo/traces/<case_id>_<scan hour>_<analyst prompt version>.json`, for example `E05_0700_analyst_v3.json`, so runs under different prompt versions sit side by side. Pass `grade=grade_call(...)` so the viewer scores with the same rule as the evaluation.

## File format

```
{
  "case_id": "E01",
  "scan_label": "D0 07:00",
  "outcome": "approved",            // approved | downgraded | capped | analyst_failed | skeptic_failed
  "case": { ...Case.model_dump(mode="json")... },     // risk_record, call, review, final_call
  "trace": [ ...AgentRun.model_dump(mode="json")... ], // agent, round, attempt, prompt_version, tool_calls, output, failures
  "expected": {"decision": "curtail"},   // optional, from learn/eval_cases.csv
  "grade": { ... },                      // optional, the dict from decide.bench.grade_call
  "model": "..."                         // optional: the model that answered
}
```

Without `grade`, the viewer counts a call as right when it equals the expected decision, or is `stand_by` when `no_action` was expected. With `grade`, it uses the evaluation's own result and also shows whether the window covers the 4CP hour under each convention.

Files with `"synthetic": true` show a warning banner. The two `SAMPLE_synthetic_*.json` files are invented, for trying the viewer only. Delete them before presenting.

The viewer re-reads the folder on every page load, so a run saved while it is open shows up after a refresh.
