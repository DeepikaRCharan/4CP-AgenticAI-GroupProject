# 4CP Peak Alert Agent: system blueprint

Every summer afternoon, an energy manager at a flexible Texas facility has to decide whether to cut load. **Guess right on four 15‑minute intervals and next year’s transmission charges drop. Miss one and they don’t.** This system makes that call daily, shows its evidence, and learns from each outcome.

Agent (LLM, makes judgment calls) Code (deterministic, no LLM) Human decision

## End-to-end flow

Nine steps in three stages. Three are agents; the rest is code. The LLM never forecasts the peak: a model does that, and the agents interpret it.

1. **Sense**Get the grid picture and a risk number
2. 1

   ### Data sources

   External feeds

   Public grid and weather data, plus a simulated facility. Nothing here is built by us.

   ERCOT Public APIgridstatus (Python)ERCOT 4CP reportsOpen-Meteo / NOAASynthetic facility file

   *In*None

   *Out*Raw API responses and files
3. 2

   ### Ingest and store

   Code, hourly, 7 a.m.–7 p.m., June–Sept

   Pull, clean, align everything to hourly intervals, and track this month’s peak so far. Raw and processed files keep full days for auditing; snapshots and decisions use only the 7 a.m.–7 p.m. window.

   A replay clock serves only data stamped before the simulated “now,” with dates masked. This is what keeps the backtest honest.

   SchedulerDatabaseLive / replay switch

   *In*Raw feeds

   *Out*One clean interval table: actual load, forecast load, wind, solar, temperature, month‑to‑date peak
4. 3

   ### Risk score

   Code, ML model

   Scores how likely today is to set the month’s peak, from forecast vs. month‑to‑date peak, net load, heat, weekday and hour. A simple baseline rule runs beside it for comparison.

   Logistic regression or gradient boostingBaseline rule

   *In*Interval table

   *Out*Daily risk record: probability of peak, likely window, top three drivers, baseline alert yes/no
5. **Decide**Turn the number into a call someone can act on
6. 4

   ### Trigger and orchestrator

   Code, after each hourly scan

   Wakes the agents only when risk crosses the threshold or the baseline fires; otherwise logs “no action.” Runs the Analyst–Skeptic loop, enforces limits, and falls back to the baseline if an agent fails.

   Workflow engineThreshold config

   *In*Daily risk record

   *Out*Case packet for the Analyst, or a no‑action log entry
7. 5

   ### Analyst

   Agent

   Builds the case. Decides what to check next: latest grid data, similar past days and how they turned out, facility procedures, past lessons. Weighs the cost of curtailing against the cost of missing a peak.

   Grid dataCase historyKnowledge (RAG)Facility

   *In*Case packet

   *Out*Draft call: curtail, stand by, or no action; window; confidence; dollars at stake; evidence with sources
8. 6

   ### Skeptic

   Agent

   Attacks the draft: conflicting signals, stale data, overconfidence, evidence that doesn’t support the call. Approves, sends back once with objections, or downgrades.

   Loops with the Analyst, two rounds at most

   Same tools, read-only

   *In*Draft call

   *Out*Final decision plus the Skeptic’s verdict and objections
9. 7

   ### Deliver and decide

   Code, then human

   Formats and sends the alert with its reasoning, and logs it. The energy manager makes the final call; operations carries it out.

   Slack / emailDashboardDecision log

   *In*Final decision

   *Out*Alert, e.g. “Curtail 3–6 p.m., 72% confidence,” with evidence; logged decision
10. **Learn**Score every call and feed it back
11. 8

    ### Reconcile

    Code, daily

    Once ERCOT publishes actuals, scores each call against what happened.

    ERCOT actualsScoring script

    *In*Decision log and actual peaks

    *Out*Outcome table: hit, miss, or false alarm, with dollar effect
12. 9

    ### Reflector

    Agent, monthly

    Reads the month’s calls, reasoning and outcomes. Writes a few short lessons the Analyst will retrieve next time. The team approves lessons before they go live.

    Case historyKnowledge (write)

    *In*Outcome table and reasoning traces

    *Out*Three to five lessons, saved to the lessons store

## Tool servers

Agents reach data only through four MCP servers. Each server answers in live or replay mode.

### Grid data

Load, forecasts, weather, risk score

`get_intervals``get_forecast``get_weather``get_risk_score``get_month_peak`

### Case history

Past days, past calls, outcomes

`find_similar_days``get_past_calls`

### Knowledge (RAG)

ERCOT 4CP rules, tariff text, facility procedures, lessons

`search_docs``search_lessons``add_lesson`

### Facility

Curtailable load, cost per hour of curtailing

`get_profile``get_curtail_cost`

**Guardrail:** agents can read, not act. Only code in step 7 sends alerts, and only the Reflector can write, to the lessons store, after team approval.

## Stakeholders

Who uses the output, who sets the rules, and who supplies the data.

### Uses it

- Energy manager receives the alert and makes the call (primary user)
- Operations lead executes the curtailment
- Finance tracks charges avoided against output lost

### Sets the rules

- ERCOT runs the grid, publishes load and the official 4CP intervals
- CenterPoint (utility) bills transmission charges based on 4CP
- PUCT regulator; the 4CP method is under review, so confirm status before presenting

### Facility profile we simulate

- Flexible large load data center, miner, steel mill or water utility that can shift power for a few hours

## Data

| Data | Source | Used in | Purpose |
| --- | --- | --- | --- |
| System load, actual | ERCOT API / gridstatus | 2, 3, 8 | Month‑to‑date peak, training labels, scoring |
| Load forecast | ERCOT API / gridstatus | 2, 3, 5 | Main risk signal |
| Wind and solar, actual and forecast | ERCOT API / gridstatus | 2, 3, 5 | Net load |
| Official 4CP intervals by year | ERCOT reports | 3, 8 | Ground truth (the exact 15‑minute peak, so hourly scans don’t need to find it) |
| Temperature, major Texas cities | Open-Meteo or NOAA | 2, 3, 5 | Heat driver |
| Facility profile and costs | Synthetic, we write it | 5, 8 | Dollar trade-off |
| Curtailment procedures, 4CP rules | Synthetic docs plus ERCOT and tariff text | 5, 6 | RAG grounding |
| Lessons | Generated by step 9 | 5 | Learning from past calls |

## How we prove it works

Replay past summers through the full pipeline in replay mode, then compare four setups.

| Setup | What it tests |
| --- | --- |
| Baseline rule only | Is any of this better than a simple threshold? |
| Full system | The real thing |
| Without Skeptic | Does the second agent earn its place? |
| Without RAG and lessons | Does retrieved context improve calls? |

**Report for each:** peaks caught out of four per summer, false-alarm days, hours curtailed, and net dollars (charges avoided minus cost of curtailing).

## Proposed ownership

| Person | Steps | Hands off |
| --- | --- | --- |
| Abdullah | 1–3: data, enrichment, risk score | Interval table and daily risk record |
| Deepika | 4–6, 9: agent specs, prompts, hand-off formats | Spec for each agent: inputs, tools, output schema |
| Atang | Tool servers, orchestrator, step 7 | Running system, live and replay |
| Hima | 8 and the backtest | Scorecard for the four setups |

## To decide on the call

1. Which summers to backtest, and which to hold out.
2. Risk threshold that wakes the agents.
3. Which facility type we simulate, and its curtailment cost.
4. Workflow engine and database.