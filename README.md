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

### Prerequisites
| Requirement | Version | Notes |
| --- | --- | --- |
| Python | 3.12 | Pinned in `.python-version`; install from [python.org](https://www.python.org/downloads/) |
| Git | Any recent | Needed to clone the repo and open pull requests |
| Anthropic API key | — | Used by the Analyst, Skeptic and Reflector agents |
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
   | `RUN_MODE` | `replay` for backtests, `live` for the summer season |

   `.env.example` still lists the ERCOT keys as `ERCOT_USERNAME`,
   `ERCOT_PASSWORD` and `ERCOT_SUBSCRIPTION_KEY`; use the names above, which
   are the ones gridstatus reads (see INC-001 in `docs/incident_log.md`).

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
| Risk model | scikit-learn |
| Decide and Learn (agents) | anthropic, langgraph, mcp, langchain-mcp-adapters, python-dotenv |
| Knowledge (RAG) | chromadb |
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