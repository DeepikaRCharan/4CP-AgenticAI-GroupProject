# Analyst–Skeptic test bench

Fake tools and fixed scenarios for running the Analyst and Skeptic on the
evaluation cases in `learn/eval_cases.csv`, without live servers, plus grading
against the expected answers.

## Use it

`FakeTools` implements the orchestrator's `Toolbox` interface
(`tool_specs()` and `call(name, arguments) -> str`), so the agents run on it
unchanged:

```python
from decide.bench import FakeTools, load_cases, load_scenario, grade_call

case = load_cases()[0]                       # E01
scenario = load_scenario(case["case_id"])
tools = FakeTools(scenario)                  # a Toolbox; make a new one per run

tools.tool_specs()                           # name, description, input_schema
tools.call("get_risk_score", {})             # JSON text, as an agent sees it
tools.call_data("get_risk_score")            # the same result as a dict

context = tools.scan_context()               # ScanContext fields: notice_hours,
                                             # curtailment_used, earlier_calls_today, data_flags
tools.tool_calls()                           # [{name, input, ok}, ...]: the ToolCall log
tools.called()                               # names that ran: check_draft's tools_called

grade_call(final_call_json, case)            # agrees (the headline grade), decision_correct,
                                             # required_hours, window_ok, window_covers_peak
```

The code checks in `docs/code_checks.md` belong to the orchestrator
(`decide/checks.py`). The bench supplies their inputs: `called()` for
`tools_called`, `scan_context()["notice_hours"]`, and `scan["current_hour"]`.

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
- **`risk_record`** is the scan's risk record without its timestamp, and
  **`context`** has the ScanContext fields; data flags are in `DataFlag` shape with
  `interval_start` left empty (a flagged hour is given masked in `detail`).
- **Replay inputs must stay masked too.** When an agent's scan input is built for
  a bench run, send `scan.label` ("D0 07:00"), `scan.month` and `scan.day_type`
  instead of a real `current_time` or risk-record timestamp, or the date leaks
  through the input even though the tools hide it.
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
| `get_profile()` | The facility (`facility.json`), without its bench-only settings |
| `get_curtail_cost(start_hour, end_hour)` | Curtailment cost for the window, the $15,000 at stake if it covers the 4CP, and curtailment days left this month |

Bad calls (unknown tool, wrong arguments) return `{"error": ...}` and are logged
with `ok=False`; only successful calls count in `called()`.

## Facility

`facility.json` holds the team's agreed facility (final):

| Field | Value |
| --- | --- |
| `curtailable_mw` | 1 MW |
| `notice_hours` | 2 (whole hours, as in ScanContext and `learn/backtest.py`) |
| `charges_at_stake_per_peak_usd` | $15,000 saved per covered peak (the Analyst's `dollars_at_stake`) |
| `curtail_cost_per_mwh` | $200, with sensitivity runs at $100 and $400 |
| `max_events_per_month` | 3 curtailment days (one curtail window on one day is one event) |

Every bench case starts with no curtailment used. A summer backtest passes its
running count, so `get_curtail_cost` shows the days left:

```python
tools = FakeTools(scenario, events_used_this_month=2)   # within_monthly_cap: True, 1 left
```

Cost sensitivity: run the same cases with each facility from
`cost_sensitivity_facilities()` ($100 and $400/MWh), or any one override with
`load_facility(curtail_cost_per_mwh=...)`. The `bench` block in `facility.json`
(source, sensitivity costs) is never shown to the agents. No scenario needs
rebuilding when the facility changes.

## Grading

`grade_call` uses `learn/eval_cases.csv`. Its headline grade, `agrees`, is the
same rule the baseline backtest uses (`eval_cases` in `learn/run.py`), so the
agents and the baseline are graded alike:

- **no_action cases** agree with `no_action` or `stand_by`.
- **Peak cases** agree only with `curtail` over a window covering every
  `required_hours` hour: the 4CP hour under the interval-end reading, plus the
  start reading's hour when `hour_depends_on_convention` is true (E01–E03 need
  both 16 and 17; E04 needs 17).

`decision_correct` (the decision alone) and `window_covers_peak` (each reading
separately) are kept for detail. A test checks that `agrees` matches
`learn/run.py` for every case, decision and window; it runs once that file
(#14) is in.
