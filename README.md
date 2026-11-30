# 4CP Peak Alert Agent

A factory in Texas pays its transmission charges based on the grid's four busiest 15-minute moments each summer (4CP). This project recommends, for each summer afternoon, whether a flexible large-load facility in ERCOT should curtail: curtail, stand_by or no_action. The recommendation comes with its evidence. Two AI agents make the call, one proposing and one reviewing, and a person decides whether to act. Learning from outcomes (the Reflector) is designed, not built: see [Status](#status).

Blueprint: [docs/Blueprint.md](docs/Blueprint.md)
Design decisions: [docs/design_decisions.md](docs/design_decisions.md)
Incident log (problems found, and things broken on purpose): [docs/incident_log.md](docs/incident_log.md)
Live viewer of saved runs: https://4cp-agenticai-groupproject-publiclink.streamlit.app/

## How it works

The system is designed to run hourly from 7 a.m. to 7 p.m., June to September, in three stages. Today it runs as replay on saved data.

**Sense** is plain code. It pulls grid and weather data and turns it into a risk score. The agents are only started when the score crosses a threshold (not built yet), so most hours never involve them.

**Decide** has two agents. The Analyst reads the evidence and drafts a call. The Skeptic reviews the draft and approves it, revises it, or downgrades it, with at most two rounds of pushback. The Analyst stays the only author of the call and has to accept or rebut each objection, with a reason. In the design, code then delivers the final call to a person (delivery is not built yet).

**Learn** compares each call with what actually happened. Once a month a Reflector agent writes three to five short lessons (not built yet), and the team approves them before the Analyst can use them.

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

## Agent design (owner: Deepika)

The Analyst and Skeptic are built. The Reflector is designed, not built.

| Agent | Decides | Decides from | A plain rule would |
| --- | --- | --- | --- |
| Analyst | curtail, stand_by or no_action | risk score, highest day of the month so far, similar past days, evidence from its tools, curtail days left this month | cut whenever today looks as high as the month's highest so far; has no sense of running out of curtail days |
| Skeptic | approve, revise or downgrade the Analyst's call | the draft and its evidence | nothing; a rule cannot argue with a draft |
| Reflector (designed, not built) | which lessons to keep | the month's reconciled cases | nothing; finding a cause takes judgment |

Rules enforced in code (`decide/checks.py`, listed in `docs/code_checks.md`), not only written in prompts:

- A Skeptic downgrade is allowed only from a curtail call and always lands on stand_by. An invalid downgrade is sent back for another try.
- No more than 3 curtail days per month. A fourth curtail is blocked.
- A curtail call needs at least one piece of evidence and 2 hours of notice.
- The Skeptic gets at most 2 rounds of pushback. Each objection needs a reasoned answer from the Analyst. If the loop does not end in approval, the call is stand_by.
- Dates are masked in replay inputs, so the agents cannot use hindsight.
- Each run records which model answered.

Hand-offs between stages use fixed formats defined in `schemas/`.

A prompt edit is treated as a change: it gets a new version number and the fixed-answer cases are rerun.

## Facility assumptions

These are modeling choices for the project, not market rules.

- 1 MW of flexible load, 2 hours of notice needed
- $15,000 saved per covered peak
- $200/MWh cost of curtailing (sensitivity runs use $100 and $400)
- 3 curtail days per month at most
- 2023 and 2024 are for development. 2025 is the holdout and stays untouched until the final test.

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
The demo viewer is hosted on Streamlit Community Cloud:
https://4cp-agenticai-groupproject-publiclink.streamlit.app/

It builds from `main` with `demo/requirements.txt` and only reads the saved
runs in `demo/traces/`, so it needs no API key and makes no model calls. To
run the same page on your own laptop:

```bash
pip install -r demo/requirements.txt
streamlit run demo/app.py --server.address localhost
```

API keys stay in `.env`, which is git-ignored, and are never committed.

## Results and limits

**How a call is scored.** Each day's final call is compared with ERCOT's official 4CP interval for the month. A *hit* is a curtail on the peak day whose window covers that interval. A *miss* is a peak day with no curtail, or a curtail whose window misses the interval. A *false alarm* is a curtail on a day that is not the peak day. A *correct pass* is no curtail on a non-peak day. For dollars, a hit counts only if it holds under both readings of ERCOT's timestamp (start or end of the interval).

**Agents vs the simple rule, on the 9 fixed evaluation cases (E01 to E09).** Both Analyst prompt versions get 6 of 9 cases right. The rule gets 4 of 9 as run (cap on) and 5 of 9 on its own call before the monthly cap, which is the fair comparison because the agent runs had no cap. The agents win E04 and E09; the rule wins E03; the rest are the same. Before the cap, E07 and E08 fool both the agents and the rule; as run, the cap turns the rule's calls on those two days into stand_by, which counts as right. Only the agents pass E09. Nine cases is a small sample. Sources: `demo/traces/` for the agents and `learn/runs/baseline-2023-2024/eval_cases.csv` for the rule's as-run result. The pre-cap result is derived from the `uncapped_window` columns in that run's `backtest.csv` and is not stored as a separate file.

**The simple rule, 2023-24 replay at $200/MWh.** The rule curtails whenever today looks as high as the month's highest day so far. It caught 1 of 8 official peaks and netted -$3,600. Of its 24 curtail days, 23 were false alarms. They used up the 3-day cap, and the cap blocked 6 of the 7 peaks the rule missed. Its one hit fell on the first day of a month, when no highest-so-far exists and the risk score is 1.0 by rule, so that hit says little about the rule. A variant that skips day 1 netted -$17,400 and freed none of the blocked peaks. The problem is how often the rule alerts. Files: `learn/runs/baseline-2023-2024/` and `learn/runs/ab-2023-2024/`.

**Breaking things on purpose.** The scoring code was broken three ways to see whether the tests would notice. A dollar calculation that ignored hours failed 21 tests. Setting the notice time to zero failed 50. Subtracting $15,000 for every missed peak failed only 4, and the message did not point at the cause. That exposed a gap in the dollar cross-check. After a fix, the same break fails 28 tests and names the cause. Table in `docs/incident_log.md` under "Test of the tests".

**The Skeptic.** Four probe drafts were each reviewed twice (8 reviews): two with a planted flaw, one real draft the Skeptic had already objected to in an earlier run, and one clean control. It objected in all six reviews of the three flawed drafts, named the problem each time, and approved the control both times (`decide/bench/skeptic_probe_runs/`).

Known limits and next steps:

- The 3-day cap is an assumption, not an ERCOT rule.
- The Skeptic catches planted flaws. In the 18 live runs it asked for a revision 7 times (22 objections). In one case, E01 on analyst_v3, that turned a wrong first draft into the right final call. E03, E07 and E08 ended wrong either way. It has not been shown to improve the score over a full replay.
- Only three near-miss cases (high risk, no peak) are tested, and no full-summer agent run exists.
- The Analyst prompt does not list data flags such as `no_month_peak`, although the code sends them.
- On a downgraded call the Analyst's original confidence is kept, not recalculated. The viewer labels it "Analyst's confidence".
- 2023 days are scored with 2024's calibration, so 2023 results are a retrospective check and not a forward test.
- The 19 saved runs in `demo/traces/` store "Â°F" in their risk records. They were saved before the UTF-8 fix ([#25](https://github.com/DeepikaRCharan/4CP-AgenticAI-GroupProject/pull/25)), and the agents saw the same text. The viewer shows "°F" since [#29](https://github.com/DeepikaRCharan/4CP-AgenticAI-GroupProject/pull/29). Results are unchanged.

## Sense, test bench and replay

Built by Abdullah. More detail in [sense/README.md](sense/README.md) and
[decide/bench/README.md](decide/bench/README.md).

**What it does**
- **Sense (steps 1–3, `sense/`):** pulls ERCOT load, load forecast, wind and
  solar, each row with its publish time, and temperatures for Dallas, Houston,
  Austin and San Antonio. For any scan time it builds a snapshot of only what
  was published by then, flags gaps instead of filling them, and scores the
  chance that today beats the month-to-date peak.
- **The risk score (`sense/risk.py`):** the chance that today's highest in-window
  hour beats the month-to-date peak, `p = Φ((F + bias − M) / sd)`. F is the highest
  ERCOT load forecast for the in-window hours still ahead today, M is the month's
  peak so far from published actuals, and bias and sd are the mean and spread of
  ERCOT's daily peak forecast error (actual − forecast). Φ is the standard normal
  curve. Example (illustrative): F = 85,000 MW, M = 86,000, bias = −1,123,
  sd = 1,638 gives z = −1.30 and p ≈ 0.10. Beating the month's peak so far is
  usually needed for a 4CP day, but it is not enough, since a hotter day can still
  come. It is not strictly needed either: the score uses hourly load and 4CP is a
  15-minute interval, and in July 2025 the 4CP day fell 17 MW short of an earlier
  day's hour (INC-009). The score is a baseline, not a trained model. With no peak
  yet (day 1 at 7 a.m.), p is 1.0 by rule. The baseline alert is the plain rule
  F ≥ M − margin, with the margin set to 0 MW.
- **Calibration:** bias and sd are measured per summer, on ERCOT's 7 a.m. forecast
  of the day's peak against the day's actual in-window peak, over the 122 days from
  June to September. Each summer is scored with the other summer's numbers: 2023
  days use 2024's (sd about 1,970 MW, bias about −660) and 2024 days use 2023's
  (sd about 1,640, bias about −1,120). A negative bias means ERCOT's forecast peak
  ran higher than the actual. `run.json` in each run folder records them.
- **Likely window:** the risk record carries a likely window, the run of hours around
  the forecast peak whose forecast is within one sd of it (just the peak hour when
  there is no error estimate).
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
- **Saved runs store "Â°F".** The 19 traces in `demo/traces` were saved before
  the UTF-8 fix and keep what the agents saw. The viewer shows "°F" since [#29](https://github.com/DeepikaRCharan/4CP-AgenticAI-GroupProject/pull/29).
  Results are unchanged, and new runs are correct.
- **The probes are easy.** Each planted flaw is visible in the Skeptic's own
  input, and each probe ran twice. They show the Skeptic catches a wrong number
  and a call that contradicts its evidence, not subtle flaws.

## Analyst and Skeptic orchestration, environment

Built by Atang. The rules the code enforces are listed in
[docs/code_checks.md](docs/code_checks.md).

**What it does**
- **The review loop (`decide/graph.py`, `decide/nodes.py`):** the Analyst and
  Skeptic as LangGraph nodes. The Analyst drafts a call; code checks it; the
  Skeptic approves, revises or downgrades it; a revise goes back to the
  Analyst, at most 2 rounds. A draft that fails its checks twice, a review that
  fails twice, or 2 rounds without approval all end in `stand_by`.
- **The agent runner (`decide/agent.py`):** a tool loop on Claude Opus 5.5 with
  structured output, so every answer must parse as a `Call` or `Review`. It
  handles refusals (with the API's server-side fallback) and cut-off answers,
  and logs the model that actually answered.
- **The code checks (`decide/checks.py`):** window not in the past, 2 hours'
  notice, the monthly cap of 3 curtail days, every evidence item names a tool
  called in that run, a curtail is grounded in grid data and similar days,
  every objection is answered, and downgrade only from a curtail.
- **Read-only tools (`decide/tools.py`):** any toolbox offering a tool outside
  the 11 read-only names is refused before an agent runs.
- **Masked inputs (`decide/inputs.py`):** in replay, the agents get "D0 07:00",
  the month and weekday/weekend, never the real date.
- **Bench runner (`decide/run_bench.py`):** runs the nine evaluation cases
  through the real graph, grades each call with `grade_call` and saves the run
  for the viewer. The first live run, 9 cases on `analyst_v2` and `analyst_v3`
  plus one monthly-cap run, is in `demo/traces/`: both versions agree on 6 of 9.
- **Environment:** pinned `requirements.txt`, Python 3.12 in
  `.python-version`, and CI on Windows and Linux for every pull request.

**Run it** (from the repo root, after [Setup](#setup))

```bash
python -m pytest decide                                   # offline, no keys
python -m decide.run_bench --compare analyst_v2 analyst_v3   # table from the saved runs; no API calls
python -m decide.run_bench E01 E05 E07                    # calls the Claude API; about $0.25-0.50 a case
python -m decide.run_bench --all --analyst-prompt path/to/prompt.md   # all nine on another Analyst prompt
python -m decide.run_bench E05 --events-used 3            # no curtail days left: the monthly cap
```

Running cases needs `ANTHROPIC_API_KEY` in `.env`. Each run is saved to
`demo/traces/` unless you pass `--no-save`.

**Not working yet**
- **No trigger and no delivery.** Nothing wakes the agents when risk crosses a
  threshold, and no alert is sent; the graph never sets `delivered_at`.
- **The agents only run on the bench's tools.** `servers/` is a placeholder, so
  there is no live toolbox.
- **The Skeptic's effect is small and unproven.** In the 18 live runs it asked for a
  revision 7 times (22 objections). In one case, E01 on analyst_v3, that turned a
  wrong first draft into the right final call. E03, E07 and E08 ended wrong either way.
- **`analyst_v3` changed no decisions.** It made the same call as `analyst_v2`
  on all nine cases, at about twice the cost.
- **Each case ran once per prompt version.** Model answers vary between runs,
  so the 6 of 9 is one sample, not an average.
- **A downgraded call keeps the Analyst's confidence.** The team chose this for
  the freeze; the viewer labels it "Analyst's confidence".

## Who owns what

| Person | Area |
| --- | --- |
| Deepika | agent design and architecture, schemas, prompts, viewer |
| Atang | orchestrator and deployment |
| Abdullah | data and agent bench |
| Hima | evaluation |

Each owner's section says what was built and how to run it. Atang's and Abdullah's sections are the two above; Hima's follows.

### Hima: evaluation

The Learn stage replays summers 2023 and 2024 (244 days) at the 7 a.m. scan, applies the facility's hard rules, and scores each call against ERCOT's official 4CP list. It runs offline, needs no API key and costs $0.

Run it (about 5.5 minutes per full replay; Baseline B is a second replay):

```
python -m learn.run --out learn/runs/baseline-2023-2024 --overwrite
python -m learn.run --day1 skip --overwrite    # Baseline B
python -m learn.compare learn/runs/baseline-2023-2024 learn/runs/baseline-b-2023-2024
```

Rules applied after the policy proposes a call: a curtail needs 2 hours of notice, and at most 3 curtail days per month (a 4th becomes stand_by, never edited). A call earns the $15,000 only if it holds under both readings of ERCOT's timestamp. Net = charges avoided minus curtailment cost. Missed peaks are reported as lost savings but never subtracted.

Outputs per run folder: `backtest.csv`, `scorecard.csv`, `peak_outcomes.csv`, `false_alarms.csv`, `eval_cases.csv`, `totals.csv`, `run.json` (records the git commit, calibration source and file hashes).

Each summer is scored with the other summer's calibration, never its own. The 2025 holdout is refused by the runner and has not been run.

Details: `learn/README.md`. The scoring code was broken on purpose three ways to check the tests notice; see "Test of the tests" in `docs/incident_log.md`.

### Incident log

`docs/incident_log.md` holds 27 entries: 15 problems found along the way (11 in Sense, 2 in Decide, 2 in Learn) and 12 broken on purpose (4 in each stage), each written in six parts: what was done, what was expected, what happened, what the system showed, what changed, and how the fix was confirmed. A separate table, "Test of the tests", records three deliberate breaks of the scoring code.

## Working rules
- Never commit `.env` or data files. The exceptions are `data/backtest/`
  (2023–2024, for tuning) and `data/holdout/` (2025, final test only); see
  their READMEs.

## Where this stands, and what's next

The two agents, the code checks, the replay test bench, the baseline scorecard and the public viewer are built and tested. On the 9 fixed cases the agents get 6 right against 5 for the plain rule (its own call before the cap; 4 as run). That is a small sample: it shows the design works, not that it beats the rule over a full summer.

What comes next is the "designed, not built" list under [Status](#status):

- Run the agents over full summers, then the 2025 holdout once, at the end.
- Build the trigger and delivery, so a high-risk hour wakes the agents and a person gets the alert.
- Build the Reflector, with the tool servers and lessons it depends on.
- Run the Blueprint's four-setup comparison.
