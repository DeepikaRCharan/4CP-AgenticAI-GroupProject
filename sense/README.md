# Sense stage (Blueprint steps 1–3)

Pulls ERCOT and weather data, builds point-in-time snapshots, and scores the
chance that today beats the month-to-date peak.

## Run it

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest sense                        # offline; no keys needed
```

ERCOT needs three variables in `.env` (the names gridstatus reads):
`ERCOT_API_USERNAME`, `ERCOT_API_PASSWORD`, `ERCOT_PUBLIC_API_SUBSCRIPTION_KEY`.

```bash
.venv/bin/python -m sense check-env                                   # names only, never values
.venv/bin/python -m sense pull --start 2024-08-01 --end 2024-09-01    # ERCOT + coverage report
.venv/bin/python -m sense probe --date 2023-06-15                     # does the archive go back that far?
.venv/bin/python -m sense weather --start 2024-08-01 --end 2024-09-01 # Open-Meteo history
.venv/bin/python -m sense weather --start 2026-06-01 --end 2026-06-02 --mode live   # NWS
.venv/bin/python -m sense calibrate --start 2023-06-01 --end 2023-10-01   # summer 2023 (pull it first): sd 1638, bias -1123
SENSE_FORECAST_ERROR_SD_MW=1638 SENSE_FORECAST_ERROR_BIAS_MW=-1123 \
  .venv/bin/python -m sense score --as-of 2024-08-20T07:00-05:00
```

Data goes to `data/raw/` and `data/processed/` (both git-ignored). The examples
calibrate on 2023 and score 2024, never 2025: 2025 is the holdout
(`data/holdout/README.md`).

## What's where

| File | What it does |
| --- | --- |
| `config.py` | Window, season, scan interval, thresholds. Every field can be set with `SENSE_<FIELD>`. |
| `ercot.py` | `pull_ercot(start, end)`: load, load forecast, wind, solar, each row with its publish time. |
| `weather.py` | `pull_weather(start, end, mode)`: Open-Meteo (history) or NWS (live), with issue times. |
| `snapshot.py` | `build_snapshot(as_of)`: only data published by `as_of`; flags gaps, never fills them. |
| `risk.py` | Features, the baseline score, and `calibrate_forecast_error`. |
| `schedule.py` | Scan times and one end-to-end scan. |
| `fourcp.py` | Official ERCOT 4CP intervals → `reference/ercot_4cp_intervals.csv`. |
| `quality.py` | Coverage report for a pull: gaps, duplicates, late rows. |

## Point-in-time rule

`snapshot.known_at` is the only place data is filtered by time. ERCOT rows count
from their publish time. Weather forecasts count from issue time plus
`weather_publish_lag_hours`. Observed weather counts from its valid time.
`test_changing_future_data_does_not_change_the_snapshot` changes every later
value and checks that the snapshot stays the same.
