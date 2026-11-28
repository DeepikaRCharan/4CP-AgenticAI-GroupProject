# 4CP-AgenticAI-GroupProject
# 4CP Peak Alert Agent

Recommends whether a flexible large-load facility in ERCOT should curtail
during a likely 4CP interval, and shows its evidence. Learning from outcomes
(the Reflector) is designed, not built: see [Status](#status).


Blueprint: [docs/Blueprint.md](docs/Blueprint.md)
Design decisions: [docs/design_decisions.md](docs/design_decisions.md)

## Status

The Blueprint describes the full system. This is what main does today.

**Built**
- Sense (steps 1–3): ERCOT and weather data, the hourly interval table, the
  risk score (a calibrated forecast-error model) and the baseline rule.
- Analyst and Skeptic (steps 5–6): the two agents and the review loop, with
  the code checks. They run on the 9 evaluation cases through the test bench
  (`python -m decide.run_bench`), which calls the Claude API.
- Test bench and replay toolbox (`decide/bench/`): point-in-time tools with
  dates masked, and the Skeptic-only probes.
- Learn (step 8): the backtest and dollar scorecard for two baseline rules,
  summers 2023–2024.
- Demo viewer (`demo/`): replays saved runs and makes no model calls.

**Designed, not built**
- Trigger (step 4): nothing wakes the agents when risk crosses a threshold.
- Delivery (step 7): no alert is sent.
- MCP tool servers (`servers/`): the agents use the bench's tools instead.
- RAG and lessons: `search_docs` and `search_lessons` return nothing.
- Reflector (step 9): the monthly agent that writes lessons.
- The Blueprint's four-setup comparison: only the baseline rule has
  full-summer results.
- The 2025 holdout test: not run.

## Structure
- `sense/`    Steps 1–3: data ingest (hourly, 7 a.m.–7 p.m., June–Sept) and risk score
- `decide/`   Steps 4–7: Analyst, Skeptic and the review loop; the test bench in `decide/bench/`. Trigger and delivery are designed, not built
- `learn/`    Steps 8–9: backtest and scorecard. The Reflector is designed, not built
- `servers/`  MCP tool servers: designed, not built (the folder is a placeholder)
- `schemas/`  Hand-off contracts: interval table, risk record, case and call
- `demo/`     Viewer for saved runs

## Setup

### Prerequisites
| Requirement | Version | Notes |
| --- | --- | --- |
| Python | 3.12 | Pinned in `.python-version`; install from [python.org](https://www.python.org/downloads/) |
| Git | Any recent | Needed to clone the repo and open pull requests |
| Anthropic API key | — | Used by the Analyst and Skeptic agents (the Reflector is designed, not built) |
| ERCOT Public API account | — | Register on the ERCOT API portal for a username, password and subscription key |

### Installation
1. **Clone the repository** and open a terminal in the repo root.
2. **Create and activate a virtual environment.**

   Windows (PowerShell):
   ```powershell
   py -3.12 -m venv .venv
   .venv\Scripts\Activate.ps1
   ```
   macOS / Linux:
   ```bash
   python3.12 -m venv .venv
   source .venv/bin/activate
   ```
3. **Install the dependencies.**
   ```bash
   pip install -r requirements.txt
   ```
4. **Configure credentials.** Copy `.env.example` to `.env` and fill in:

   | Variable | Purpose |
   | --- | --- |
   | `ANTHROPIC_API_KEY` | Claude API access for the agents |
   | `ERCOT_API_USERNAME`, `ERCOT_API_PASSWORD`, `ERCOT_PUBLIC_API_SUBSCRIPTION_KEY` | ERCOT Public API access |
   | `RUN_MODE` | Not read by the code yet. Every run so far is a replay; live mode is designed, not built |

5. **Verify the installation.**
   ```bash
   python -m pytest
   ```
   All tests should pass.

### Dependencies
All packages are pinned to exact versions in `requirements.txt`, so every
laptop, CI and the hosted app run the same code.

| Area | Packages |
| --- | --- |
| Schemas and tests | pydantic, tzdata, pytest |
| Sense (data ingest) | pandas, numpy, requests, openpyxl, gridstatus |
| Risk model | Sense's packages (a calibrated forecast-error model in `sense/risk.py`); scikit-learn is pinned but not used yet |
| Decide and Learn (agents) | anthropic, langgraph; mcp, langchain-mcp-adapters and python-dotenv are pinned but not used yet (the tool servers are designed, not built) |
| Knowledge (RAG) | chromadb, pinned but not used yet (RAG is designed, not built) |
| Dashboard | streamlit |

To add a package, add it to `requirements.txt` with an exact version
(`name==x.y.z`) in the same pull request as the code that uses it.

### Continuous integration
Every pull request triggers `.github/workflows/ci.yml`, which installs
`requirements.txt` on clean Windows and Linux machines, checks for dependency
conflicts and runs the test suite. A pull request should not be merged
while this check is failing.

### Deployment
The dashboard is hosted on Streamlit Community Cloud with Python 3.12.
API keys are stored in the app's Streamlit secrets and are never committed
to the repository.

## Working rules
- Never commit `.env` or data files. The exceptions are `data/backtest/`
  (2023–2024, for tuning) and `data/holdout/` (2025, final test only); see
  their READMEs.
- Branch off `main` and open a pull request; one reviewer before merge.