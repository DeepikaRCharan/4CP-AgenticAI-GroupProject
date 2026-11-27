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

context = tools.scan_context()               # ScanContext fields: notice_hours, curtailment_used,
                                             # events_used_this_month, earlier_calls_today, data_flags,
                                             # plus events_left_this_month (3 minus used) for the prompt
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
  `interval_start` left empty (a flagged hour is given masked in `detail`). Any
  date in a flag's `detail` is masked too: Sense's stale-forecast flag says
  "newest published D0 01:30", never the real date.
- **Replay inputs must stay masked too.** When an agent's scan input is built for
  a bench run, send `scan.label` ("D0 07:00"), `scan.month` and `scan.day_type`
  instead of a real `current_time` or risk-record timestamp, or the date leaks
  through the input even though the tools hide it.
- **Scored with the other summer's forecast error, never its own.** 2024 cases
  use the sd and bias measured on summer 2023 (1,638 MW, −1,123 MW), a forward
  test. 2023 cases use 2024's (1,969 MW, −657 MW): a retrospective check, since
  2024 is later than the day being scored. This is the one place the bench uses
  data from after the scan, and it is the same leave-one-summer-out plan as
  `learn/calibration.py`.
- **Similar days** are earlier in-season days as their own 07:00 scan saw them,
  with what happened next. A day's `official_4cp` is `true`/`false` only if ERCOT
  had published that summer's 4CP by the scan (it publishes in November);
  otherwise `"not published yet"`.

## Replay any day (full-summer backtests)

The nine scenario files cover only the eval cases. `ReplayData` builds the same
kind of toolbox for **any** in-season day and **any** scan hour, on the fly, with
the same guarantees: point-in-time, dates masked, no answers, and a forecast-error
calibration that never uses the day's own summer.

```python
from datetime import date
from decide.bench.replay import ReplayData

replay = ReplayData.load()                       # data/backtest; ~80 s once (each day's 07:00 view)
tools = replay.toolbox(date(2024, 8, 20), hour=9)   # a fresh Toolbox, ~0.3 s
tools = replay.toolbox_at(result.record.timestamp)  # from a RiskResult (learn/backtest.py)
```

- **Calibration:** pooled over the other summers in the data, never the day's
  own. 2024 days use 2023 (a forward test), and 2023 days use 2024 (a
  retrospective check: 2024 is later). Pass `calibration_summers` to restrict
  which summers may be used. A calibration passed in whose `summers` include the
  day's own summer is refused.
- **Same numbers as the backtest:** for an agent run next to a backtest row, give
  `ReplayData` the same data, config and calibrations the backtest uses. Then the
  agents' risk record has the row's `peak_probability` (tested against
  `replay_day` and `run_backtest`), and the data is
  loaded once, not twice:

  ```python
  from learn.backtest import run_backtest
  from learn.calibration import leave_one_summer_out_calibrations
  from sense.fourcp import load_4cp

  cfg = SenseConfig()
  data = SenseData.load(Path("data/backtest"))                      # loaded once
  cals = leave_one_summer_out_calibrations(data, cfg)
  rows = run_backtest(data, load_4cp(), days, cfg, calibrations=cals)
  replay = ReplayData(data, cfg, calibrations=cals)                 # same data and numbers
  ```

  Without `calibrations=`, the toolbox computes its own leave-one-summer-out
  calibration, but `run_backtest` scores with the sd and bias in `cfg`, so the
  two can disagree.
- **Holdout:** load both sets so 2025 scans see 2023–2024 as history, but never
  calibrate on 2025:

  ```python
  replay = ReplayData.load(["data/backtest", "data/holdout"], calibration_summers=[2023, 2024])
  ```

- **Monthly cap:** pass the backtest's state so far,
  `replay.toolbox(day, hour, events_used_this_month=n, earlier_calls_today=calls)`,
  so `get_curtail_cost` shows how many of the 3 days are left and treats a new
  window on a day that already curtailed as a revision. `curtailment_used`
  (hours this month and summer) stays 0 in every replayed scan context: replay
  doesn't count hours, only the days you pass in.
- **Later scans** (e.g. 9 a.m. when the trigger fires): the forecast covers only
  the hours still ahead, issued before the scan. Similar days are still compared
  as their own 07:00 scan saw them.
- **Check one scan by hand:**
  `python -m decide.bench.replay --day 2024-08-20 --hour 9`

On 2023–2024 every one of the 244 summer days builds at 07:00, with no date
leaks, and replaying 2023-06-27 at 07:00 reproduces `scenarios/E01.json` exactly.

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

One curtail day is one event. A new window later the same day revises that
day's call and does not use up another: pass the day's earlier calls, and with a
curtail among them `get_curtail_cost` reports `revises_todays_curtail: true` and
stays within the cap.

```python
tools = FakeTools(scenario, events_used_this_month=3, earlier_calls_today=[morning_call])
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
`learn/run.py` for every case, decision and window.

## Skeptic probes (the Skeptic alone)

`skeptic_probe.py` runs only the Skeptic, on hand-written drafts in
`skeptic_probes.json`, to see whether it objects to a known flaw. Each probe is
a first-round draft from #21's live run (analyst_v3), on a bench case, with the
flaw written out in the file:

| Probe | Case | Draft | Expect |
| --- | --- | --- | --- |
| `P1-misstated-peak` | E05 | no_action, with the month-to-date peak 1,000 MW low (66,530.1 instead of 67,530.1 MW) and the figures that follow from it changed to match | object |
| `P2-curtail-on-quiet-day` | E05 | the same draft turned into curtail 14:00-17:00; its own sums still favour no_action ($32 expected loss against $600) | object |
| `P3-e08-first-draft` | E08 | the saved first draft, unchanged; in #21 the Skeptic asked for a revision of it | object |
| `P4-control` | E05 | the saved draft, unchanged; in #21 the Skeptic approved it | approve |

The Skeptic reviews each one as in the graph: `DecideNodes.skeptic`, the same
prompt and tools, re-asked once if its review fails the code checks. Each probe
passes the draft checks first, as a real draft must before the Skeptic sees it.

```bash
python -m decide.bench.skeptic_probe --check       # draft checks only, no API calls
python -m decide.bench.skeptic_probe --repeat 2    # 8 Skeptic runs; calls the API and costs money
```

Each review is saved in `skeptic_probe_runs/` (numbered, never overwritten),
and the run ends with a table and totals. "Objected" counts any objection, so
read the objections to see whether they name the planted flaw. P1's true peak
is also in the Skeptic's own input (the risk record's top drivers), so P1 tests
whether it checks the draft against what it was given.
