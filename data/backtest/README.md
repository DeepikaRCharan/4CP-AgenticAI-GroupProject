# Backtest data: ERCOT and weather, summers 2023 and 2024

Processed Sense data for the Step 8 backtest, **June 1 – September 30** of 2023
and 2024 (US Central). It is the only data committed to the repo (see
`CLAUDE.md`). Pulled 2026-11-10 and 2026-11-11 with `python -m sense pull` and
`python -m sense weather`. 146 files, 23.7 MB; `MANIFEST.csv` lists each file's
row count, size and SHA-256.

## Load it

```python
from pathlib import Path
import pandas as pd
from sense.config import CT
from sense.store import SenseData
from sense.snapshot import build_snapshot

data = SenseData.load(Path("data/backtest"))
snap = build_snapshot(pd.Timestamp("2024-08-20 07:00", tz=CT), data)
```

**Always go through `build_snapshot(as_of)`** (or `sense.snapshot.known_at`) in a
replay. It drops every row published after `as_of`. Filtering on
`interval_start` alone would let later actuals and forecast revisions leak in.

## What's here

| Folder | Source | Rows (2023 / 2024) | Columns |
| --- | --- | --- | --- |
| `actual_load/` | ERCOT NP6-345-CD, hourly system load | 2,928 / 2,928 | interval_start, interval_end, published_at, actual_load_mw |
| `load_forecast/` | ERCOT NP3-565-CD, hourly 8-day forecast, in-use model only | 562,176 / 562,176 | interval_start, interval_end, published_at, model, forecast_load_mw |
| `wind/` | ERCOT NP4-732-CD, hourly | 632,662 / 632,401 | interval_start, interval_end, published_at, actual_mw, forecast_mw (STWPF) |
| `solar/` | ERCOT NP4-737-CD, hourly | 632,662 / 632,185 | same as wind (forecast = STPPF) |
| `weather/` | Open-Meteo, Dallas, Houston, Austin, San Antonio | 23,424 / 23,424 | city, kind (forecast/observed), valid_time, issued_at, temp_f, source |

- Times are ISO 8601 with their UTC offset, read back as US Central by `sense.store.load_frame`.
- Each ERCOT row has `published_at`, the time ERCOT posted it. Actual load is posted once a day at 05:50 for the day before.
- Weather forecasts are GFS (`temperature_2m_previous_day1`), with `issued_at` 24 h before `valid_time`. Snapshots also add `weather_publish_lag_hours` (6 h) before a forecast counts as known.
- Files keep full days, 00:00–24:00. Snapshots and scoring use only 7 a.m.–7 p.m.

## Coverage

Every hour from June 1 to September 30 has actual load, and every hour has a load,
wind and solar forecast. No duplicate rows. The gaps below are hourly postings
ERCOT did not publish. The hours they would have updated are covered by the
postings before and after.

- 2023-07-14 07:00 CDT: no load forecast, wind or solar posting
- 2023-07-27 16:00 CDT: no load forecast posting
- 2024-07-18 15:00 CDT: no wind or solar posting
- The last hour of each season (Sept 30 23:00) has no wind or solar *actual*, because it is posted after midnight on Oct 1, outside the pulled range.

ERCOT renamed the wind report's actual-generation columns on 2024-09-26
(INC-010 in `docs/incident_log.md`). The files here are already merged across
the rename.

## Ground truth and caveats

- Score calls against the official 4CP intervals in
  `sense/reference/ercot_4cp_intervals.csv`, not the hourly maximum in
  `actual_load/`. Hourly data can rank a different day first (INC-009).
- History is hourly only. ERCOT keeps 15-minute load for just a few days.
- The baseline risk score needs a forecast error sd and bias from
  `python -m sense calibrate`. Measure them on a summer you are not testing on.

## Rebuild or extend

```bash
.venv/bin/python -m sense pull --start 2023-06-01 --end 2023-10-01
.venv/bin/python -m sense weather --start 2023-06-01 --end 2023-10-01
```

This writes to `data/processed/`. It needs your own ERCOT API login in `.env`;
see `sense/README.md`.
