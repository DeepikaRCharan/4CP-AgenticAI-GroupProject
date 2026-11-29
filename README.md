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

## Sense, test bench and replay

Built by Abdullah. More detail in [sense/README.md](sense/README.md) and
[decide/bench/README.md](decide/bench/README.md).

**What it does**
- **Sense (steps 1–3, `sense/`):** pulls ERCOT load, load forecast, wind and
  solar, each row with its publish time, and temperatures for Dallas, Houston,
  Austin and San Antonio. For any scan time it builds a snapshot of only what
  was published by then, flags gaps instead of filling them, and scores the
  chance that today beats the month-to-date peak.
- **Data:** processed Sense data for June–September in `data/backtest/`
  (2023–2024, for tuning) and `data/holdout/` (2025, final test only).
- **Test bench (`decide/bench/`):** the 11 tools the Analyst and Skeptic call,
  answered from what was known at the scan, with dates masked. It has one
  scenario per evaluation case (E01–E09), `ReplayData` for any summer day and
  hour, and `grade_call`, which grades a call by the same rule as the baseline.
- **Skeptic probes:** four drafts that test the Skeptic on its own: two with a
  planted flaw, one real draft it had already objected to, and one control.

**Run it** (from the repo root, after [Setup](#setup))

```bash
python -m pytest sense decide/bench                       # offline, no keys
python -m decide.bench.replay --day 2024-08-20 --hour 9   # one scan as the agents see it; offline, about 1.5 min
python -m decide.bench.skeptic_probe --check              # checks the probe drafts; no API calls
python -m decide.bench.skeptic_probe --repeat 2           # 8 Skeptic reviews; calls the Claude API and costs money
```

Pulling new data needs the ERCOT variables in `.env` (weather needs no key);
see [sense/README.md](sense/README.md#run-it).

**Not working yet**
- **Nothing runs live.** `python -m sense scan --loop` pulls and scores every
  hour from 7 a.m. to 6 p.m., June to September, but the risk record isn't saved or
  passed on, and no trigger wakes the agents. It has never run in season: the
  project started after summer 2026.
- **The Sense command line can't read the committed data.** `snapshot`,
  `score` and `calibrate` read `data/processed/`, which `pull` fills, so they
  need ERCOT keys. Without keys, use the replay above or `learn.run`.
- **Day 1 of each month isn't a forecast.** There's no month-to-date peak yet,
  so the score is 1.0 by rule.
- **The risk model is simple.** It uses one forecast-error size and bias per
  summer, for every hour and temperature. It isn't ML; scikit-learn is pinned
  but unused.
- **Three tools return nothing:** `search_docs`, `search_lessons` and
  `get_past_calls`. There's no knowledge base, lessons or call history yet.
- **The agents have run only on the nine cases.** `ReplayData` can build any
  summer day, but there's been no full-summer agent run, and nothing has run on
  the 2025 holdout.
- **Replay doesn't count curtailed hours.** `curtailment_used` stays 0; only
  the curtail days passed in count toward the monthly cap.
- **Saved runs show "Â°F".** The 19 traces in `demo/traces` were saved before
  the UTF-8 fix and keep what the agents saw. Results are unchanged, and new
  runs are correct.
- **The probes are easy.** Each planted flaw is visible in the Skeptic's own
  input, and each probe ran twice. They show the Skeptic catches a wrong number
  and a call that contradicts its evidence, not subtle flaws.

## Working rules
- Never commit `.env` or data files. The exceptions are `data/backtest/`
  (2023–2024, for tuning) and `data/holdout/` (2025, final test only); see
  their READMEs.
- Branch off `main` and open a pull request; one reviewer before merge.