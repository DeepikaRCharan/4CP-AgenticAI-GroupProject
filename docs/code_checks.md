# Code checks for the Decide stage

Each line is a rule the prompts state and code must enforce. The prompt describes it; the check makes it true.

## After the Analyst, before the Skeptic

Reject the draft and send it back to the Analyst if any check fails.

| Rule | Check |
| --- | --- |
| Output fits the schema | Parses as `Call` (decision, window bounds and confidence 0–1 are already checked by the schema) |
| Window not in the past | For `curtail`: `window.start_hour` > current hour |
| Notice time allowed | For `curtail`: `window.start_hour` ≥ current hour + facility notice time |
| Claims cite real calls | Every `evidence.source` names a tool called in this run (from the tool-call log) |
| Curtail is grounded | For `curtail`: the run called a grid-data tool and `find_similar_days` |
| Every objection answered | From round 1: one `objection_responses` entry per Skeptic objection, each with a non-empty reason |

## After the Skeptic

| Rule | Check |
| --- | --- |
| Output fits the schema | Parses as `Review` |
| Round is true | Code sets `round`; ignore the model's value |
| Loop is capped | After round 2 with no approval, store `final_call.decision = "stand_by"` |
| Objections match verdict | Empty for `approve`, not empty for `revise` or `downgrade` |
| Downgrade only from curtail | `downgrade` is allowed only when the draft is `curtail`; store `final_call.decision = "stand_by"` |

## On every run

- Log `prompt_version` (analyst_v2, skeptic_v2) with the case.
- Only delivery code sends alerts and sets `delivered_at`.
