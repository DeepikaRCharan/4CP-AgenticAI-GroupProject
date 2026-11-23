# Holdout data: ERCOT and weather, summer 2025

The **final test set**: processed Sense data for **June 1 – September 30, 2025**
(US Central). Tune, calibrate and choose thresholds on `data/backtest/`
(2023–2024) only, then run on this once at the end. Pulled 2026-11-04 (June–July)
and 2026-11-21 (August–September). 77 files, 11.3 MB; `MANIFEST.csv` lists each
file's row count, size and SHA-256.

## Load it

```python
from pathlib import Path
from sense.store import SenseData

holdout = SenseData.load(Path("data/holdout"))   # never mixed with data/backtest
```

Use it the same way as the backtest set: through `build_snapshot(as_of)`, which
drops everything published after `as_of`. Columns, sources and time handling
are the same as in `data/backtest/README.md`.

## Coverage

| Folder | Rows |
| --- | --- |
| `actual_load/` | 2,928 (every hour) |
| `load_forecast/` | 562,176 (all 2,928 hourly postings, in-use model) |
| `wind/` | 632,196 (all 2,928 postings) |
| `solar/` | 632,448 (all 2,928 postings) |
| `weather/` | 23,424 (4 cities × forecast and observed × 2,928 hours) |

No missing hours, no missing postings, no duplicates. As in the other summers,
the last hour (Sept 30 23:00) has no wind or solar *actual*, because it is posted
after midnight on Oct 1.

Four wind postings are shorter than the usual 216 rows; they account for the 252
rows the wind total is short of 2,928 × 216. Solar has none. A snapshot takes each
hour from the latest posting that has it, so an hour a short posting lacks comes
from the posting before it. Only one of the four changes what a scan sees in the
7 a.m.–7 p.m. window:

| Wind posting (US Central) | Rows | Effect on scans |
| --- | --- | --- |
| 2025-07-03 14:55 | 156 | None: it lacks only hours on July 4, 5, 8 and 9, which later postings have |
| **2025-08-01 06:55** | **133** | **The 07:00 scan on Aug 1 uses the 05:55 forecast for 07:00–12:00 (6 hours)** |
| 2025-08-01 07:55 | 144 | None: it has every Aug 1 hour from 08:00 to 18:00 |
| 2025-08-23 14:55 | 179 | None: it lacks only hours on Aug 26–27, which later postings have |

Checked only for structure: snapshots at 07:00 on the four 2025 4CP days build
with every completed hour and no missing or stale flags, and the short postings
above were found by counting rows per posting (timestamps only). Nothing was
scored.

The official 2025 4CP intervals are not in this folder. They are in
`sense/reference/ercot_4cp_intervals.csv`, with 2023 and 2024.

## What has already been seen

**Only August–September 2025 is a clean test.** June and July 2025 have been
seen (below), so results on them don't count as holdout evidence.

Keep this list honest; anything added here is no longer a clean test.

- **June 2025** was used for the first forecast-error calibration during Sense
  development (sd 2,471 MW, bias −496 MW; Sense PR #2). Don't reuse those numbers.
- **July 2025** baseline results were looked at in Sense PR #2: alerts on 17 of 31
  days, and a 0.74 score on the July 4CP day (30 July). A small slice of 30 July
  is a test fixture in `sense/tests/fixtures/real_ercot_2025-07/`.
- **August and September 2025** have not been scored or examined.

## Rebuild

```bash
.venv/bin/python -m sense pull --start 2025-06-01 --end 2025-10-01
.venv/bin/python -m sense weather --start 2025-06-01 --end 2025-10-01
```
