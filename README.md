# 4CP-AgenticAI-GroupProject
# 4CP Peak Alert Agent

Recommends whether a flexible large-load facility in ERCOT should curtail
during a likely 4CP interval, shows its evidence, and learns from outcomes.


Blueprint: [docs/blueprint.md](docs/blueprint.md)
Design decisions: [docs/design_decisions.md](docs/design_decisions.md)

## Structure
- `sense/`    Steps 1–3: data ingest (hourly, 7 a.m.–7 p.m., June–Sept) and risk score
- `decide/`   Steps 4–7: orchestrator, Analyst, Skeptic, delivery
- `learn/`    Steps 8–9: reconcile and Reflector
- `servers/`  MCP tool servers: grid data, case history, knowledge, facility
- `schemas/`  Hand-off contracts: interval table, risk record, case and call

## Setup
1. Copy `.env.example` to `.env` and add your keys.
2. Environment setup: to be added (Atang).

## Working rules
- Never commit `.env` or data files. The one exception is `data/backtest/`,
  the shared backtest data set (see `data/backtest/README.md`).
- Branch off `main` and open a pull request; one reviewer before merge.