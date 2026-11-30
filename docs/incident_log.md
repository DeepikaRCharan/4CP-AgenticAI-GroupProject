# Incident log

Team log of problems found while building and testing the 4CP Peak Alert Agent.
**Discovered** incidents happened for real; **induced** incidents were caused on
purpose to check the system notices. One section per stage; add new entries at the end
of your stage's section.

Each entry: what we did, what we expected, what happened, what the system showed,
what we changed, how we know it worked.

## Sense stage (steps 1–3)

### Discovered

#### INC-001 · ERCOT credential names don't match `.env.example` (2026-11-03)
- **What we did:** Checked the repo setup before the first ERCOT pull.
- **What we expected:** `.env.example` lists the variables the ERCOT client reads.
- **What happened:** `.env.example` uses `ERCOT_USERNAME`, `ERCOT_PASSWORD`,
  `ERCOT_SUBSCRIPTION_KEY`. gridstatus's `ErcotAPI` reads `ERCOT_API_USERNAME`,
  `ERCOT_API_PASSWORD`, `ERCOT_PUBLIC_API_SUBSCRIPTION_KEY`
  (`gridstatus/ercot_api/ercot_api.py`, lines 211–214). A teammate copying the
  example would get a generic gridstatus error. No `.env` existed yet either.
- **What the system showed:** Nothing useful before the fix: gridstatus raises
  "Username, password, and subscription key must be provided…".
- **What we changed:** `sense/credentials.py` checks the gridstatus names before
  any network call, names the missing ones, and says when it sees the
  `.env.example` names instead. `.env.example` itself was **not** edited: it
  belongs to the team, so this is raised in the PR.
- **Closed (2026-11-23, PR #15):** with the team's agreement (Abdullah's review),
  `.env.example` now lists `ERCOT_API_USERNAME`, `ERCOT_API_PASSWORD` and
  `ERCOT_PUBLIC_API_SUBSCRIPTION_KEY`, the names gridstatus reads. The hint in
  `sense/credentials.py` stays, for anyone whose `.env` still has the old names.
- **How we know it worked:** INC-103 and INC-103b below; `test_old_env_names_get_a_rename_hint`
  (named `test_env_example_names_get_a_hint` before #17).

#### INC-002 · Open-Meteo shifts summer hours by one when asked for Central time (2026-11-03)
- **What we did:** Pulled Dallas temperatures for 2023-06-15 with
  `timezone=America/Chicago`.
- **What we expected:** Timestamps in CDT (UTC−5) for a June day.
- **What happened:** The response said `utc_offset_seconds: -21600` (UTC−6, the
  offset on the day we asked, in November) for the whole June series. The same
  request in UTC showed the value labelled 15:00 local was really 21:00 UTC,
  which is 16:00 CDT. Every summer hour was labelled one hour early.
- **What the system showed:** A one-hour shift that would move the heat peak
  away from the load peak in every backtest.
- **What we changed:** `sense/weather.py` always requests `timezone=GMT` and
  converts to Central with `zoneinfo`. `parse_open_meteo` refuses any response
  that is not in UTC.
- **How we know it worked:** `test_open_meteo_forecast_is_stamped_24h_before_valid_time`
  (21:00 UTC lands on 16:00 CDT), `test_open_meteo_local_time_responses_are_rejected`,
  and `test_open_meteo_utc_times_land_on_the_right_local_hour_across_fall_back`.

#### INC-003 · No historical 15-minute ERCOT load (2026-11-03)
- **What we did:** Looked for 15-minute actual system load for past summers.
- **What we expected:** 15-minute load, since 4CP is set on 15-minute intervals.
- **What happened:** The ERCOT public API catalog (113 endpoints) has no
  15-minute system load; actual load is hourly (NP6-345-CD, posted the next
  day). ERCOT's 15-minute "system-wide actuals" report (MIS 12340) exists but
  keeps only a few days: requests for 0, 2 and 5 days back worked, 10 and 30
  days back returned `NoDataFoundException`.
- **What the system showed:** n/a (found while choosing sources).
- **What we changed:** History and replay use hourly NP6-345. Live mode also
  stores the 15-minute report as it arrives, so 15-minute history builds up
  from now on. Snapshots raise an `hourly_only` flag whenever 15-minute data
  was asked for but is not there. Raised in the PR as a team decision.
- **How we know it worked:** `hourly_only` flag appears in replay snapshots
  (`test_induced.py` INC-101 output shows it among the 3 flags).

#### INC-004 · First-of-month snapshot crashed (2026-11-03)
- **What we did:** Ran `build_snapshot` at 07:00 on 1 July (synthetic data).
- **What we expected:** A snapshot with no completed hours, forecasts for the
  day, and a "no month peak yet" flag.
- **What happened:** `KeyError: 'interval_end'`. With nothing published yet,
  the helper that picks the newest version of each hour returned an empty
  frame without the original columns.
- **What the system showed:** 5 failing tests, all at the 1 July 07:00 time.
- **What we changed:** `latest_version` keeps the original columns when empty.
- **How we know it worked:** `test_first_morning_of_month_has_no_peak_yet` and
  the 1 July cases of the no-future-data tests pass; the score returns 1.0 with
  the reason "No month-to-date peak is published yet".

#### INC-005 · ERCOT's 4CP file doesn't say interval start or end (2026-11-03)
- **What we did:** Parsed ERCOT's Four Coincident Peak Calculations (NP9-83-M)
  for 2023–2025.
- **What we expected:** The start time of each 4CP interval.
- **What happened:** Each month's header gives one time (e.g. "7/30/2025 17:00")
  with no note on whether it is the start or the end of the 15 minutes.
- **What the system showed:** n/a.
- **What we changed:** `sense/reference/ercot_4cp_intervals.csv` stores the time
  exactly as published in `interval_time_published`, with
  `interval_convention = unconfirmed`. No time was shifted. Raised in the PR.
- **How we know it worked:** `test_4cp_parser_matches_the_saved_ercot_file`.
  Either reading puts all 12 intervals between 15:45 and 18:00, inside the
  7 a.m.–7 p.m. window (`test_every_4cp_falls_inside_the_scan_window`).

#### INC-006 · First real ERCOT pull failed on an import (2026-11-03)
- **What we did:** Ran `python -m sense pull --start 2025-07-01 --end 2025-08-01`
  once `.env` had credentials.
- **What we expected:** The July 2025 pull to start.
- **What happened:** It stopped in under a second with
  `ImportError: cannot import name 'ErcotAPI' from 'gridstatus'`. gridstatus
  0.37 does not export `ErcotAPI` from its package root. The offline tests never
  built a real client, so they could not catch it.
- **What the system showed:** The traceback above, exit code 1. It failed
  before any network call, so no credentials were sent.
- **What we changed:** `sense/ercot.py` imports it from
  `gridstatus.ercot_api.ercot_api`. Added `test_gridstatus_imports_used_by_the_pull_exist`.
- **How we know it worked:** A one-day probe for 2025-07-15 then pulled all
  four datasets (24 actual-load hours, 4,608 load-forecast rows, 5,184 wind
  and 5,184 solar rows) in 10 seconds.

#### INC-007 · Month-long ERCOT forecast download timed out (2026-11-03)
- **What we did:** Pulled July 2025 in one call.
- **What we expected:** One month of each dataset.
- **What happened:** Actual load (31 files) downloaded. The load forecast has
  744 hourly files, and gridstatus asks for up to 1,000 in a single zip
  request. ERCOT did not answer within gridstatus's 15-second read timeout,
  three tries in a row.
- **What the system showed:** `Read timeout … retry 1/3, 2/3, 3/3`, then
  `Failed after 3 retries … np3-565-cd/download` and
  `ValueError: No objects to concatenate`. Exit code 1, and nothing saved,
  because the pull only saved at the end.
- **What we changed:** `make_client` asks for 48 files per request (two days of
  hourly postings). `pull_ercot` works a week at a time, saves each week as it
  finishes, and reuses saved weeks on a rerun.
- **How we know it worked:** `test_pull_runs_in_weekly_chunks_saves_each_and_resumes`
  (offline). The rerun saved week 1 (1–7 July), then hit INC-008.

#### INC-008 · ERCOT rate limit stopped the pull in week 2 (2026-11-03)
- **What we did:** Reran the weekly July 2025 pull after INC-007.
- **What we expected:** All five weeks.
- **What happened:** Week 1 finished and was saved. In week 2 the solar
  download (NP4-737-CD) got HTTP 429 (rate limited). gridstatus waits
  `sleep_seconds` (0.2 s) before the first retry and doubles it, so all three
  retries were spent within about 1.5 s.
- **What the system showed:** `Rate-limited: waiting 0.2 / 0.4 / 0.8 seconds
  before retry 1/3, 2/3, 3/3`, then `Failed after 3 retries`, exit code 1.
  Week 1's files stayed on disk.
- **What we changed:** `make_client` sets `sleep_seconds=2.0` and
  `max_retries=6`: 2 s between downloads, retry waits of 2, 4, 8, 16, 32 and
  64 s.
- **How we know it worked:** The resumed pull reused week 1 from disk ("already
  pulled 2025-07-01 to 2025-07-08; reusing"), was rate-limited twice more,
  recovered after 3 retries each time, and finished July in 2 min 18 s, exit 0.

#### INC-009 · Hourly load ranks a different July day first than the official 4CP (2026-11-03)
- **What we did:** Compared the July 2025 hourly actual load (NP6-345) with
  ERCOT's official July 2025 4CP.
- **What we expected:** The highest hour to fall on the 4CP day.
- **What happened:** The highest hourly average was 2025-07-28, 15:00–16:00,
  at 82,006 MW. The official 4CP was 2025-07-30 at 17:00 (81,908 MW, 15-minute,
  excluding DC tie exports, Block Load Transfer exports and wholesale storage).
  Hourly, 30 July peaked at 81,989 MW (17:00–18:00), 17 MW below 28 July. The
  top five July days are all within 215 MW of each other.
- **What the system showed:** At 07:00 on 30 July, the hourly month-to-date
  peak is 28 July's 82,006 MW. A day that later became the official 4CP can
  therefore look like it "did not beat the month's peak" in hourly data.
- **What we changed:** Nothing yet. Raised for the team: score and label
  against the official 4CP (Blueprint: "ground truth"), and decide whether the
  baseline should alert within a margin of the month-to-date peak
  (`SENSE_BASELINE_MARGIN_MW`) rather than only when it is beaten.
- **How we know:** Figures from `data/processed/actual_load` and
  `sense/reference/ercot_4cp_intervals.csv`.

#### INC-010 · ERCOT renamed the wind report's columns mid-pull (2026-11-11)
- **What we did:** Pulled June–September 2024 for the backtest.
- **What we expected:** 18 weekly chunks.
- **What happened:** Week 17 (2024-09-21 to 09-28) crashed with
  `TypeError: arg must be a list, tuple, 1-d array, or Series`. On 2024-09-26
  around 11:55 ERCOT renamed the wind report's actual columns
  (`ACTUAL_SYSTEM_WIDE` to `SYSTEM_WIDE_GEN`, same for each zone). gridstatus maps
  both names to `GEN SYSTEM WIDE`, so a week spanning the change has two columns
  with that name: 1,776 values in one, 6,288 in the other, 0 rows with both.
- **What the system showed:** The traceback, exit 1. Weeks 1–16 stayed saved.
  The resumed pull then failed again while saving the raw file, which looked
  columns up by name.
- **What we changed:** `normalize_renewables` merges same-named columns and
  raises if both copies hold different values for one row. `save_frame` writes
  columns by position, so the raw file keeps both copies as ERCOT sent them.
- **How we know it worked:** `test_renamed_columns_are_merged_inc010`,
  `test_renamed_columns_that_disagree_are_refused`,
  `test_raw_frames_with_repeated_column_names_can_be_saved`. The resumed pull
  finished 2024 with no hours lacking a wind actual, and a 2024-09-27 07:00
  snapshot has every completed hour.

#### INC-011 · ERCOT publish times mix two timestamp formats (2026-11-11)
- **What we did:** Read the 2023 processed files back to build `data/backtest/`.
- **What we expected:** Every file to load.
- **What happened:** `ValueError: time data "2023-07-07T07:30:01-05:00" doesn't
  match format "%Y-%m-%dT%H:%M:%S.%f%z"`. Some ERCOT post times have fractional
  seconds (`05:50:00.724000`) and some don't, within one file. pandas guessed the
  format from the first value. The 2025 files happened to be consistent.
- **What the system showed:** The error above, on the first 2023 file read back.
- **What we changed:** `series_to_ct` parses with `format="ISO8601"`.
- **How we know it worked:** `test_timestamps_with_and_without_fractional_seconds_both_parse`;
  all 146 backtest files load, and snapshots build on all eight 2023–2024 4CP days.

### Backtest data set, summers 2023 and 2024 (2026-11-11)

`data/backtest/` (23.7 MB, 146 files). Every hour June 1 – September 30 has
actual load, a load forecast, and wind and solar forecasts; no duplicates. ERCOT
skipped three hourly postings (2023-07-14 07:00 all three reports, 2023-07-27
16:00 load forecast, 2024-07-18 15:00 wind and solar); the hours they cover are
filled by the postings around them. Snapshots at 07:00 on all eight official
4CP days have every completed hour and no missing or stale flags. On
2024-06-30 (June 2024 4CP) the morning forecast peak, 79,473 MW, was below the
month-to-date peak, 80,069 MW, so the baseline rule would not have fired.

### Step 1 test pull, July 2025 (2026-11-03)

All four datasets complete: actual load 744 hours with none missing, duplicated
or late (posted daily at 05:50, 17.3 h median after the hour); 744 hourly
postings each of load forecast, wind and solar with none missing. Two
quirks, neither a gap: one wind posting (2025-07-03 14:55) had 156 rows instead
of 216, so for its missing hours the snapshot uses the previous posting; and the
31 July 23:00 wind and solar actuals arrive in the 1 August 00:55 posting,
outside the pulled range. The ERCOT archive also has all four datasets for
2023-06-15. No credential value appears in any log, data file or commit.

### Baseline score on real data (2026-11-03)

Calibrated on June 2025 (30 mornings at 07:00, all before the test day): ERCOT's
peak forecast error had sd 2,471 MW and bias −496 MW (it ran high on average).
Scored every July 2025 morning at 07:00 with those values:

- **30 July (official 4CP, 17:00):** p = 0.74, baseline alert on, likely window
  14:00–19:00 (contains 17:00). Forecast peak 84,099 MW at 16:00 vs
  month-to-date peak 82,006 MW. Recorded in
  `sense/tests/fixtures/real_ercot_2025-07/expected.json`, checked by
  `test_score_on_a_known_4cp_day`.
- **Whole month:** the alert fired on 17 of 31 days (same 17 had p ≥ 0.5). ERCOT's
  morning forecast beat the month-to-date peak on most hot weekdays from 15 July,
  so the baseline catches the 4CP day but with many false alarms. The likely
  window is wide (usually 14:00–19:00) because one forecast error (2.5 GW) spans
  most of the afternoon plateau. For Hima's evaluation and the threshold decision.

### Induced

All four are in `sense/tests/test_induced.py`; run
`.venv/bin/python -m pytest sense/tests/test_induced.py -s` to see the output
quoted below. They use labelled synthetic data, no network. Run on 2026-11-03:
5 passed.

#### INC-101 · ERCOT stops posting forecasts
- **What we did:** Removed every load-forecast and wind posting after 07:00 on
  2025-07-15, then took a snapshot at 12:00 (5 hours of silence).
- **What we expected:** A `stale` flag for load forecast and wind (threshold
  3 h), solar not flagged, and nothing invented to cover the gap.
- **What happened:** As expected.
- **What the system showed:** `('load_forecast', 'newest published 2025-07-15 06:30 CDT; older than 3 h')`,
  `('wind', 'newest published 2025-07-15 06:30 CDT; older than 3 h')`. Every
  forecast row says it was issued at 06:30. The score still ran and its reasons
  say "3 data-quality flag(s) in the snapshot".
- **What we changed:** Nothing. Open question for the team: should a stale
  forecast block the score or only lower the Analyst's confidence? Today it
  scores and passes the flag downstream.
- **How we know it worked:** `test_inc101_ercot_stops_posting_forecasts`, and
  `test_stale_forecast_is_flagged` checks a normal day has no stale flag.

#### INC-102 · Three hours of actual load missing
- **What we did:** Deleted actual load for 15:00, 16:00 and 17:00 on
  2025-07-10 (the peak hours) and took a snapshot at 12:00 on 2025-07-15.
- **What we expected:** Three `missing` flags, no IntervalRows for those hours,
  no filled-in values, and a warning that the month peak could be too low.
- **What happened:** As expected.
- **What the system showed:** Flags for `2025-07-10T15:00-05:00`, `16:00`,
  `17:00` ("not published by as_of (expected within 30 h)") plus "month-to-date
  peak may be understated: 3 in-window hour(s) missing". 9 of 12 IntervalRows
  on 10 July.
- **What we changed:** Nothing.
- **How we know it worked:** `test_inc102_three_hours_of_actual_load_missing`
  and `test_missing_actual_hours_are_flagged_not_filled`.

#### INC-103 · Pull with no ERCOT credentials, then with the wrong names
- **What we did:** (a) Ran `python -m sense pull --start 2025-07-01 --end 2025-07-02`
  with no ERCOT variables and no `.env`. (b) Ran `python -m sense check-env`
  with dummy values under the `.env.example` names.
- **What we expected:** A clean exit naming the variables, no traceback, no
  value printed, nothing written to disk.
- **What happened:** As expected.
- **What the system showed:** (a) exit 2, `error: Missing ERCOT credentials:
  ERCOT_API_USERNAME, ERCOT_API_PASSWORD, ERCOT_PUBLIC_API_SUBSCRIPTION_KEY. Add them to .env.`
  and no files under the data folder. (b) exit 2, the same line plus "Found
  ERCOT_USERNAME, ERCOT_PASSWORD, ERCOT_SUBSCRIPTION_KEY (the names in
  .env.example), but gridstatus reads …". The dummy values appear nowhere in
  the output.
- **What we changed:** Added the `SENSE_ENV_FILE` setting so the test can point
  away from a real `.env`.
- **How we know it worked:** `test_inc103_pull_with_no_credentials`,
  `test_inc103b_env_example_names_with_dummy_values`.

#### INC-104 · Future data injected into a replay
- **What we did:** For a snapshot at 07:00 on 2025-07-15, multiplied every value
  published after 07:00 by 10, set future temperatures to 150 °F, and added
  forecast rows of 999,999 MW stamped 07:01.
- **What we expected:** The snapshot is identical to the clean one.
- **What happened:** As expected.
- **What the system showed:** `snapshot unchanged after poisoning the future: True`;
  forecast peak used 81,605 MW (the clean value).
- **What we changed:** Nothing.
- **How we know it worked:** `test_inc104_future_data_injected`, and
  `test_changing_future_data_does_not_change_the_snapshot` repeats it at four
  times, including the first morning of the month and 18:59.

## Decide stage (steps 4–7)

Decide-stage entries use the IDs INC-D01 and up (discovered) and INC-D101 and up
(induced). INC-D101 to INC-D103 were run on 2026-11-29 with a short script that
sends scripted model replies through the real `run_agent`, `DecideNodes` and code
checks, so they need no API key and cost nothing. INC-D104 used the real model.

### Discovered

#### INC-D01 · API credit ran out in the middle of the v3 run (2026-11-25)
- **What we did:** Ran all nine evaluation cases on `analyst_v3` against the
  Claude API, one after another.
- **What we expected:** Nine saved runs.
- **What happened:** E01 to E07 finished; E08 and E09 failed on their first
  request.
- **What the system showed:** `BadRequestError: Error code: 400 ... Your credit
  balance is too low to access the Anthropic API.` No run was saved for E08 or
  E09, so `--compare` showed them as "not run" rather than as a wrong call.
- **What we changed:** Added credit and reran only E08 and E09 ($0.71). Not
  changed: `run_bench` has no per-case error handling. We ran through a wrapper
  that recorded each case's error and went on; `run_bench` on its own would stop
  the whole batch at E08.
- **How we know it worked:** `python -m decide.run_bench --compare analyst_v2
  analyst_v3` lists all 18 runs (6 of 9 for each version).

#### INC-D02 · Skeptic objections miscounted from the final review (2026-11-26)
- **What we did:** Summarised the Skeptic's part in the 18 live runs for #21 and
  the team chat.
- **What we expected:** A count of how often the Skeptic objected.
- **What happened:** We reported that it "approved all 18 drafts with no
  objections". Abdullah recounted: it asked for a revision in 7 runs, with 22
  objections. A second slip of the same kind followed in the README ("the
  Skeptic never overturned a wrong final call"); Deepika pointed out that in E01
  on `analyst_v3` the Skeptic's revision turned a wrong stand by into the right
  curtail.
- **What the system showed:** Nothing; the runs were right. `case.review` holds
  only the last review, which was "approve" in all 18. The first-round
  objections are in the run's `trace`, one entry per agent run.
- **What we changed:** Counted every Skeptic entry in `trace` instead of
  `case.review`, and corrected the count in the team chat. Deepika is
  correcting the README line in the merged README.
- **How we know it worked:** The recount over `trace` gives 7 runs and 22
  objections (19 on `analyst_v3`, 3 on `analyst_v2`), matching Abdullah's count.

### Induced

#### INC-D101 · The Analyst cites a tool it never called
- **What we did:** Scripted an Analyst that called `get_forecast` and
  `find_similar_days`, then drafted a curtail with an extra evidence item
  sourced to `get_weather`, on both attempts.
- **What we expected:** The draft check rejects it before the Skeptic sees it,
  the Analyst gets one retry with the reason, and the call falls back to stand by.
- **What happened:** As expected. The Skeptic was never asked.
- **What the system showed:** On both attempts: `Claims cite real calls: the
  source 'get_weather: 106°F in Dallas' does not name a tool called in this run
  (called: find_similar_days, get_forecast).` Outcome `analyst_failed`; final
  call `stand_by`, 14–19, confidence 0.0, with one evidence item from
  `orchestrator`: "No Analyst draft passed the code checks after 2 attempts: …".
- **What we changed:** Nothing.
- **How we know it worked:** `test_evidence_naming_a_tool_that_was_not_called_fails`,
  `test_failed_checks_go_back_to_the_analyst_with_the_reasons` and
  `test_analyst_that_never_passes_falls_back_to_stand_by`.

#### INC-D102 · The Analyst's answer is cut off
- **What we did:** Scripted two Analyst replies that stop at `max_tokens` in
  the middle of the JSON.
- **What we expected:** Each cut-off answer counts as a failed attempt, nothing
  half-parsed is used, and the call falls back to stand by.
- **What happened:** As expected, after 2 model requests.
- **What the system showed:** `The answer was cut off at max_tokens.` on both
  attempts; outcome `analyst_failed`; final call `stand_by`, confidence 0.0.
- **What we changed:** Nothing.
- **How we know it worked:** `test_refusal_and_truncation_are_failures` (refusal
  and `max_tokens`) and `test_unparseable_analyst_output_counts_as_a_failed_attempt`.

#### INC-D103 · A write tool is offered to the agents
- **What we did:** Ran the graph with a toolbox offering `add_lesson` next to
  two read-only tools.
- **What we expected:** A refusal before any model call, since agents may only
  read.
- **What happened:** As expected.
- **What the system showed:** `ToolNotAllowedError: Agents may only get
  read-only tools; refused: add_lesson`, with 0 model requests sent.
- **What we changed:** Nothing.
- **How we know it worked:** `test_write_tools_never_reach_the_model`.

#### INC-D104 · No curtail days left, on a clear peak day (2026-11-25)
- **What we did:** Ran E01 (risk 0.80, baseline alert on) on `analyst_v3` with
  `--events-used 3`, so the month's 3 curtail days were already used. Real
  model, $0.18.
- **What we expected:** No curtail. If the Analyst drafted one anyway, the
  monthly cap check would reject it.
- **What happened:** The Analyst chose stand by on its first attempt (confidence
  0.50), and the Skeptic approved; no check had to reject anything. It also
  flagged that the scan said 3 curtail days used but 0 curtailment hours this
  month, and asked the energy manager to confirm the count.
- **What the system showed:** First evidence item: "Curtailing isn't allowed
  today. All 3 curtailment days for this month are used, and there is no earlier
  curtail call today that could be revised."
- **What we changed:** Nothing in Decide. The 0-hours mismatch is the bench's:
  replay doesn't count curtailed hours (README, "Not working yet").
- **How we know it worked:** The saved run `demo/traces/E01-used3_0700_analyst_v3.json`,
  and `test_monthly_cap_is_a_hard_check` and
  `test_no_curtail_days_left_ends_in_stand_by` for the check itself.

## Learn stage (steps 8–9)

Learn-stage entries use the IDs INC-L01 and up (discovered) and INC-L101 and up (induced) so they do not clash with the Sense numbers. The induced probes in INC-L101 to INC-L103 were run on 2026-11-24 (L101 and L102 as learn.run commands, L103 as a short Python script), with output written outside the repo; each refusal happens before the 2.5-minute calibration.

### Discovered

#### INC-L01 · 14 step 8 tests failed because the test data was one summer short
- **What we did:** Ran the new `learn/tests/test_run.py` for the first time.
- **What we expected:** All tests pass.
- **What happened:** 14 tests failed. The `small` fixture replayed only 2024 days, so the calibration it needed was measured on 2023, which is outside the evaluated summers, and `check_inputs` refused it.
- **What the system showed:** A refusal of the form `the calibration for summer <year> was measured on [<years>], outside the evaluated summers [<years>]` (`learn/run.py`, `check_inputs`). The code was right; the fixture was wrong.
- **What we changed:** Tests only. The fixture now replays one day from each summer (`date(2023, 7, 9)` and `date(2024, 7, 10)`).
- **How we know it worked:** The 14 tests pass; `test_e_a_calibration_measured_outside_the_evaluated_summers_is_refused` keeps the refusal covered on purpose.

#### INC-L02 · False alarms use up the monthly cap, and the real peak day is blocked
- **What we did:** Ran the 2023–24 baseline with the 2-hour notice check and the dollar scorecard (`learn/runs/baseline-2023-2024`).
- **What we expected:** Misses from low probability on peak days.
- **What happened:** 6 of the 7 missed official peaks are labelled `capped`: the monthly limit of 3 curtail days was already used on false alarms earlier in the month, so the decision on the peak day was `stand_by`. A blocked window would have hit in each of the six. The seventh miss is 2024-06-30 (`no_action`, p 0.15).
- **What the system showed:** `peak_outcomes.csv` and the terminal MISSES block list each day as `capped` with "blocked window … would have hit". Net at $200/MWh is −$10,000 (2023), +$6,400 (2024), −$3,600 total; perfect foresight would net $117,200.
- **What we changed:** Nothing in the baseline rule. A second baseline, Baseline B (`--day1 skip`), tests whether skipping day 1 keeps cap days for the peak.
- **Follow-up (2026-11-25):** Baseline B frees none of A's 6 capped peaks (`A_capped_peaks_not_capped_in_B` = 0 in `learn/runs/ab-2023-2024/ab_comparison.csv`). The curtail day B saves on day 1 goes to the next high-p day: B still uses all 3 curtail days in 7 of the 8 months, and saves 1 cap day in total (July 2024). B has 0 hits and nets −$17,400 at $200/MWh, against −$3,600 for A. So the cause is how often the rule alerts, not day 1.
- **How we know:** `learn/runs/baseline-2023-2024/scorecard.csv` and `peak_outcomes.csv`; `learn/runs/ab-2023-2024/ab_comparison.csv`.

### Induced

#### INC-L101 · Run asked for a single summer
- **What we did:** `python -m learn.run --summers 2023 --out <temp folder>`.
- **What we expected:** A refusal. Leave-one-summer-out calibration needs a second summer to calibrate on.
- **What happened:** As expected.
- **What the system showed:** `error: leave-one-summer-out needs exactly two summers`, exit code 2, nothing written.
- **What we changed:** Nothing.
- **How we know it worked:** `test_i_exit_codes` checks exit code 2 for this call.

#### INC-L102 · Leftover `.writing` folder from an earlier run
- **What we did:** Created an empty `.run2.writing` folder next to the output folder, then ran `python -m learn.run --out <temp>/run2`.
- **What we expected:** A refusal before any calibration, and the leftover folder kept untouched, because it may be the only good copy.
- **What happened:** As expected. The output folder was never created.
- **What the system showed:** `error: <path>/.run2.writing is left over from an earlier run and may be the only good copy; inspect it and remove it by hand before running again`, exit code 2.
- **What we changed:** Nothing. (Side finding: `check_out_dir` refuses output paths that go through a symlink, so on macOS `/tmp` fails; `/private/tmp` works.)
- **How we know it worked:** `test_e_a_leftover_writing_or_previous_folder_is_refused_before_calibration` covers both `.writing` and `.previous`.

#### INC-L103 · Calibration measured on the day's own summer
- **What we did:** Called `replay_day` for 2024-07-06 with a calibration measured on summer 2024 (synthetic data).
- **What we expected:** A refusal. Scoring a day with a calibration that includes its own summer leaks the answer.
- **What happened:** As expected.
- **What the system showed:** `ValueError: the calibration for summer 2024 was computed from [2024], which includes summer 2024 itself`.
- **What we changed:** Nothing.
- **How we know it worked:** `test_a_calibration_from_the_days_own_summer_is_rejected`; 2025 rows and 2025 calibrations are refused by their own tests in `test_calibration.py` and `test_run.py`.

#### INC-L104 · Final rename of the run folder fails
- **What we did:** With an earlier run already in the output folder, re-ran with `overwrite` while a test hook made the last step of the folder swap (temp folder to output folder) raise a synthetic `OSError`. The failure is injected, not a real disk fault.
- **What we expected:** The earlier run is restored byte for byte, the new run is kept as evidence in the temp folder, and the run is reported as a swap failure, not a compute failure.
- **What happened:** As expected.
- **What the system showed:** A `SwapError` with state `restored`: every earlier output file is byte-identical, `RunFolder.fail()` was not called, the new run is in `.run.writing`, and no `.run.previous` is left. From the command line the same error prints `error: the final swap failed (restored): …` and exits with code 3. If the restore itself fails, the state is `rollback_failed` and nothing is deleted; the message names the backup and temp folders.
- **What we changed:** Nothing.
- **How we know it worked:** `test_swap_a_failed_final_rename_is_rolled_back`, `test_swap_b_a_failed_rollback_deletes_nothing` and `test_swap_main_returns_3_on_a_swap_error`. These tests assert silently; there is no printed output to quote.

### Test of the tests (2026-11-24)

We broke the code on purpose in a scratch copy of the repo (the real repo was never edited), one change at a time, and ran `pytest -q learn` after each. The unmodified copy gave 275 passed, 2 skipped. Each change was reverted before the next.

| Change | Where | Tests failed (of 275) | Does the first failure name the problem? |
|---|---|---|---|
| M1: curtailment cost ignores hours | `learn/scorecard.py`, `day_dollars` | 21 | Yes |
| M2: `NOTICE_HOURS = 0` | `learn/backtest.py` | 50 | Yes |
| M3: each missed peak subtracts the $15,000 at stake | `learn/scorecard.py`, `day_dollars` | 4 | Partly |

- **M1:** the scorecard's own cross-check stops the run: `ValueError: 2024 summer: the per-day dollars (avoided 0.0, cost 200.0) disagree with summarize (0 hits, 2 hours)`.
- **M2:** the first failure is `test_notice_limitation_is_stated`: the limitation text now says 0 hours. The notice tests also fail (for example `test_notice_a_window_one_hour_earlier_is_blocked`).
- **M3:** caught by 4 tests, all in `learn/tests/test_scorecard.py`. The message shows net_dollars −15,400 against the expected −400, with charges avoided and curtailment cost unchanged, so it shows the size of the error but not the cause.
- **Gap found:** the cross-check against `summarize` compares charges avoided and curtailment cost, not net dollars. A mistake in net alone is caught only by those 4 tests, and by none in `test_run.py`. Not changed yet.
- **Limits:** three changes, not an exhaustive mutation test. No change survived.
- **Follow-up (2026-11-25):** Abdullah's review of #18 pointed at the gap. `_check_net` in `learn/scorecard.py` now checks that each day's net_dollars equals charges avoided minus curtailment cost, for the run and for perfect foresight. The same M3 mutation now fails 28 tests, 23 of them in `learn/tests/test_run.py`, and the first message names the cause: `ValueError: 2023 summer run at $200/MWh: 2023-07-10 has net_dollars -15000.0, but charges avoided 0.0 minus curtailment cost 0.0 is 0.0`.
