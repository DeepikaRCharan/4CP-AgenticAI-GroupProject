# CLAUDE.md

## Project
4CP Peak Alert Agent for ERCOT (class project). Each summer afternoon it
recommends whether a flexible large-load facility should curtail during a
likely 4CP interval, shows its evidence, and learns from outcomes. Hitting
the four monthly 15-minute peaks (June–Sept) lowers next year's
transmission charges. Full architecture: [docs/Blueprint.md](docs/Blueprint.md).

## Stages
- **Sense** (steps 1–3, code): pull ERCOT, weather, and facility data;
  clean into one hourly interval table; an ML risk model (plus a baseline
  rule) scores the chance today sets the month's peak.
- **Decide** (steps 4–7): code triggers the agents when risk crosses the
  threshold or the baseline fires. The **Analyst** agent drafts a call
  (curtail / stand by / no action, window, confidence, dollars, evidence);
  the **Skeptic** agent approves, revises, or downgrades it (max 2 rounds).
  Code delivers the alert; the energy manager makes the final call.
- **Learn** (steps 8–9): code reconciles calls against ERCOT actuals
  (hit / miss / false alarm); the monthly **Reflector** agent writes 3–5
  lessons, which the team approves before the Analyst can retrieve them.

## Structure
- `sense/`    Steps 1–3: data ingest and risk score
- `decide/`   Steps 4–7: orchestrator, Analyst, Skeptic, delivery
- `learn/`    Steps 8–9: reconcile and Reflector
- `servers/`  MCP tool servers: grid data, case history, knowledge, facility
- `schemas/`  Pydantic hand-off contracts: `IntervalRow`, `RiskRecord`, `Case`
- `docs/`     Blueprint and design docs

## Rules
- **Agents never forecast.** The risk model produces the probability;
  agents interpret it, they don't replace it.
- **Agent tools are read-only.** Agents reach data only through the MCP
  servers. Only step-7 code sends alerts. The sole write is the Reflector's
  `add_lesson`, and only after team approval.
- **Scoring is hourly, 7 a.m.–7 p.m. US Central, June–Sept.** Raw and
  processed files in `data/` keep full days for auditing; the 7 a.m.–7 p.m.
  window applies to snapshots and decisions (risk scores, cases, alerts).
- **Backtests must be honest:** in replay mode, serve only data stamped
  before the simulated "now."
- **Calibration exception to the honest-backtest rule.** 2023 days are scored with 2024's calibration, which postdates them, so 2023 results (baseline and agents) are a retrospective check. 2024 days use 2023's calibration, a true forward test. Label every 2023 result as retrospective.
- **Never commit `.env` or data files** (`data/`, `*.db`, `*.sqlite`), with two
  exceptions, each changed only through a PR (see their READMEs):
  - `data/backtest/`: processed ERCOT and weather files for summers 2023–2024
    (23.7 MB). Tune and calibrate on these.
  - `data/holdout/`: summer 2025 (11.3 MB), the final test set. Never tune,
    calibrate or pick thresholds on it; run it once at the end.
  Raw pulls (`data/raw/`) and everything else in `data/` stay local.
- Branch off `main`, open a PR, one reviewer before merge.

## Dev
- Python venv in `.venv/` (git-ignored): `pip install -r requirements.txt`.
  Run tests: `.venv/Scripts/python -m pytest`
