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
- **How we know it worked:** INC-103 and INC-103b below; `test_env_example_names_get_a_hint`.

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
  (offline), and the July 2025 rerun below.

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

### Still to log

- Step 1 test pull of July 2025: blocked until `.env` has the ERCOT
  credentials. Its gaps, duplicates and publish delays go here when it runs.
