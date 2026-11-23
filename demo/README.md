# Demo viewer

Shows saved Analyst and Skeptic runs: the risk score, each agent round, anything the code stopped, and the final call. It makes no model calls, so it is free and cannot fail during a presentation.

```
pip install streamlit
streamlit run demo/app.py
```

## Saving a run

After `run_case(...)`, call `save_run` from `demo/save_run.py`. It writes `demo/traces/<case_id>.json`.

## File format

```
{
  "case_id": "E01",
  "scan_label": "D0 07:00",
  "outcome": "approved",            // approved | downgraded | capped | analyst_failed | skeptic_failed
  "case": { ...Case.model_dump(mode="json")... },     // risk_record, call, review, final_call
  "trace": [ ...AgentRun.model_dump(mode="json")... ], // agent, round, attempt, prompt_version, tool_calls, output, failures
  "expected": {"decision": "curtail"},   // optional, from learn/eval_cases.csv
  "model": "..."                         // optional: the model that answered
}
```

Files with `"synthetic": true` show a warning banner. The two `SAMPLE_synthetic_*.json` files are invented, for trying the viewer only. Delete them before presenting.
