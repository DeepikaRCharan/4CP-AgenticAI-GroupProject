# Learn: backtest and scorecard (steps 8–9)

Replays the 2023 and 2024 summers day by day, scores every call against ERCOT's official four-coincident-peak (4CP) days, and prices the result in dollars. It is the evaluation the agents have to beat.

## Run it (offline, cost $0)

From the repo root, with the project's `.venv`:

    .venv/bin/python -m learn.run --out learn/runs/baseline-2023-2024 --overwrite

- No API keys, no network and no model calls: it reads `data/backtest/`, `decide/bench/facility.json`, `sense/reference/ercot_4cp_intervals.csv` (the official 4CP days) and `learn/eval_cases.csv` (the nine fixed evaluation cases), and asks local git for the commit it records in `run.json`. Cost: $0. `python -m learn.run --help` lists the options.
- Takes about 5.5 minutes (332 s on the committed run). `runtime_seconds` in `run.json` (159.6 s on that run) covers the replay and writing the outputs, not building the calibration.
- The run code is committed before the real run, so `run.json` records a clean commit.

## What it writes (in the output folder)

`backtest.csv` (one row per day), `totals.csv`, `peak_outcomes.csv` (one row per official peak, with its label), `false_alarms.csv`, `eval_cases.csv` (the nine fixed evaluation cases), `scorecard.csv` (dollars) and `run.json` (written last: git commit, facility file hash, limitations, dollars block).

## Rules it enforces

- Calibration is leave-one-summer-out: a day is never scored with a calibration that includes its own summer. 2025 is the holdout and is refused.
- Hard checks, applied in order: the facility's 2-hour notice, then the monthly cap of 3 curtail days. The checker never edits a call, it only blocks it.
- Refusals exit with code 2 before any calibration (a single summer, 2025 rows, a calibration outside the evaluated summers, a leftover `.writing` or `.previous` folder). A failed final folder swap exits with code 3 and restores the earlier run. Nothing is deleted automatically.

## Dollars

Net dollars = charges avoided minus the cost of curtailing. A hit earns the facility's charges at stake per peak only if it holds under both readings of ERCOT's time; a convention-sensitive hit earns $0 and is counted in `hits_convention_sensitive` (0 in the committed run). Every final curtail window costs curtailable MW x hours x cost per MWh. Misses, stand_by, no_action and blocked calls are $0. "Lost savings" (per official peak not credited) are reported but never subtracted. The scorecard also shows do-nothing, perfect foresight and regret, and net at the sensitivity costs ($100 and $400 per MWh).

Committed baseline, 2023-24 at $200 per MWh: net -$3,600 (2023 -$10,000, 2024 +$6,400); perfect foresight $117,200; do nothing $0. See `learn/runs/baseline-2023-2024/scorecard.csv`.

Read these numbers with two caveats:

- **The only hit is a day-1 call.** 2024-07-01 is the baseline's one hit, so all $15,000 of charges avoided come from it. On day 1 there is no month-to-date peak yet, so Sense gives p = 1.0 by rule and the baseline curtails (window 14-19); it is not a forecast. Day-1 calls are 8 of the 24 curtail days and 32 of the 93 curtail hours; the other seven are false alarms.
- **2023 is retrospective.** 2023 days are scored with 2024's calibration, which comes later than them (CLAUDE.md, #19), so the 2023 numbers are a retrospective check. Only 2024 is a forward-time test.

## Baseline B (skip day 1)

    .venv/bin/python -m learn.run --day1 skip           # writes learn/runs/baseline-b-2023-2024
    .venv/bin/python -m learn.compare learn/runs/baseline-2023-2024 learn/runs/baseline-b-2023-2024

Baseline B is the same rule, but on day 1 of each month the call is no_action ("day 1 skipped (Baseline B): ..."), so it never uses a curtail day. run.json records the policy as `baseline_policy_skip_day1`. `learn.compare` reads the two run folders (no replay) and writes `ab_peaks.csv` and `ab_comparison.csv` to `learn/runs/ab-2023-2024`.

## Test it

    .venv/bin/python -m pytest -q learn

Two slow real-data tests are skipped by default; run them with `RUN_SLOW_TESTS=1`. Failures caused on purpose, and what the system showed, are in `docs/incident_log.md` (Learn stage).
