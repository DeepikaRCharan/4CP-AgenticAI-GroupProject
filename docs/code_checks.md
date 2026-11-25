# Code checks for the Decide stage

Each line is a rule the prompts state and code must enforce. The prompt describes it; the check makes it true.

## After the Analyst, before the Skeptic

Reject the draft and send it back to the Analyst if any check fails. After two
failed attempts in a round, the final call is `stand_by` (the orchestrator's
fallback); a Skeptic review that fails its checks twice also ends in `stand_by`.

| Rule | Check |
| --- | --- |
| Output fits the schema | Parses as `Call` (decision, window bounds and confidence 0–1 are already checked by the schema) |
| Window not in the past | For `curtail`: `window.start_hour` > current hour |
| Notice time allowed | For `curtail`: `window.start_hour` ≥ current hour + facility notice time |
| Claims cite real calls | Every `evidence.source` names a tool called in this run (from the tool-call log) |
| Curtail is grounded | For `curtail`: at least one `evidence` item, and the run called a grid-data tool and `find_similar_days` |
| Monthly cap | For `curtail`: if `events_left_this_month` is 0, today must already have a curtail among `earlier_calls_today` (revising today's window is fine; one curtail day is one event) |
| Every objection answered | From round 1: one `objection_responses` entry per Skeptic objection, each with a non-empty reason |

## After the Skeptic

| Rule | Check |
| --- | --- |
| Output fits the schema | Parses as `Review` |
| Round is true | Code sets `round`; ignore the model's value |
| Loop is capped | After round 2 with no approval, store `final_call.decision = "stand_by"` |
| Objections match verdict | Empty for `approve`, not empty for `revise` or `downgrade` |
| Downgrade only from curtail | `downgrade` is allowed only when the draft is `curtail`; otherwise re-ask the Skeptic (it should use `revise`). A valid downgrade stores `final_call.decision = "stand_by"` |

## On every run

- Log `prompt_version` (analyst_v3, skeptic_v2) with the case, and the model
  that actually answered each agent run (a refusal fallback can switch it).
- Only delivery code sends alerts and sets `delivered_at`.
