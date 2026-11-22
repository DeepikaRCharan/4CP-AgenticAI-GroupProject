# Analyst–Skeptic test bench

Fake tools and fixed scenarios for running the Analyst and Skeptic on the
evaluation cases in `learn/eval_cases.csv`, without live servers, plus the code
checks from `docs/code_checks.md` and grading against the expected answers.

## Use it

```python
from decide.bench import FakeTools, TOOL_SPECS, load_cases, load_scenario
from decide.bench import check_analyst_call, check_review, grade_call

case = load_cases()[0]                     # E01
scenario = load_scenario(case["case_id"])
tools = FakeTools(scenario)

# Give the model TOOL_SPECS (name, description, JSON input_schema) and the
# Analyst's inputs; route every tool call it makes through tools.call():
inputs = scenario["analyst_inputs"]        # risk record, earlier calls, curtailment used
hour = scenario["scan"]["current_hour"]    # 7
result = tools.call("get_risk_score")      # dict; tool_result_text() gives JSON text

problems = check_analyst_call(draft_json, tools, current_hour=hour)   # [] = passes
review_problems = check_review(review_json, draft_decision="curtail")
grade = grade_call(final_call_json, case)  # decision_correct, window_covers_peak
tools.log                                  # every call: seq, tool, args, ok, error
```

Make a new `FakeTools` for each run, so the call log covers only that run.

## Scenarios

`scenarios/E01.json` … `E09.json`, one per eval case, built by:

```bash
.venv/bin/python -m decide.bench.scenario
```

Each scenario holds what the tools may answer at the **07:00 scan** (the same
decision time as `learn/backtest.py`), built with `build_snapshot`, so nothing
published later is in it.

- **Dates are masked.** Times are relative to the operating day: `D0 16:00` is
  4 p.m. today, `D-1 05:50` is yesterday 5:50 a.m., `D-370` is a day last summer.
  Tools give the month and weekday/weekend, never the date or year, so a model
  can't recognise a famous ERCOT day from its training. (The number of completed
  days this month is visible, as the month-to-date peak needs it.)
- **No answers.** Expected decisions stay in `learn/eval_cases.csv`. Tools never
  return the scenario's `meta` block (real date and calibration).
- **Scored with the other summer's forecast error.** 2023 cases use the sd and
  bias measured on summer 2024 (1,969 MW, −657 MW), and 2024 cases use 2023's
  (1,638 MW, −1,123 MW), so no case is scored with its own summer's numbers.
- **Similar days** are earlier in-season days as their own 07:00 scan saw them,
  with what happened next. A day's `official_4cp` is `true`/`false` only if ERCOT
  had published that summer's 4CP by the scan (it publishes in November);
  otherwise `"not published yet"`.

## The 11 tools

| Tool | Returns |
| --- | --- |
| `get_intervals(days_back=3)` | Completed in-window hours: actual, forecast made before the hour, wind, solar, net load, temperature, month-to-date peak |
| `get_forecast()` | ERCOT's latest forecast for the hours still ahead today, with issue times |
| `get_month_peak()` | Month-to-date peak and when |
| `get_risk_score()` | Risk record, calibration used, data-quality flags |
| `get_weather()` | Temperature forecast for Dallas, Houston, Austin, San Antonio |
| `find_similar_days(k=5)` | Closest earlier days (same weekday/weekend first, then forecast margin over the month's peak) and their outcomes |
| `get_past_calls()` | Empty: each case starts with no call history |
| `search_docs(query)` | Empty: knowledge base not built yet |
| `search_lessons(query)` | Empty: no approved lessons yet |
| `get_profile()` | The **placeholder** facility (`facility.json`) |
| `get_curtail_cost(start_hour, end_hour)` | Curtailment cost and charges at stake, from the placeholder facility |

Bad calls (unknown tool, wrong arguments) return `{"error": ...}` and are logged
with `ok=False`; only successful calls count as "called" for the checks.

## Placeholder facility

`facility.json` is **not** a team decision: 10 MW curtailable, 2-hour notice
(matching `learn/backtest.py`), up to 4 hours a day, $100/MWh to curtail,
$50/kW-year transmission cost. Edit that one file when the facility is chosen;
no scenario needs rebuilding.

## Checks

`check_analyst_call` covers "After the Analyst" in `docs/code_checks.md`:
schema, window not in the past, notice time, every evidence source names a tool
called in this run, curtail grounded (a grid-data tool and `find_similar_days`),
and one reasoned response per Skeptic objection. `Call` has no
`objection_responses` field yet, so that check reads the raw JSON.

`check_review` covers the Skeptic rules that need only the review and the draft
(schema, objections match the verdict, downgrade only from curtail). Setting the
true round and capping the loop belong to the orchestrator.

`grade_call` uses `learn/eval_cases.csv`: for no_action cases, `stand_by` also
counts as correct; for peak cases the window is checked against the 4CP hour
under both readings of ERCOT's published time.
