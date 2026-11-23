"""Step 8 backtest, step 5: monthly and summer totals of ``run_backtest``'s output.

``summarize(df, fourcp, cfg)`` gives one "month" row for every month with at
least one supplied day, and one "summer" row per year, in date order (a year's
months, then its summer row). There is no all-years row.

Reading the totals:
- Unscored days (the scan could not score them) are never classified. They are
  left out of hits / misses / false_alarms / correct_passes and always counted
  in days_unscored, so days_scored + days_unscored = days_supplied. An official
  peak day the scan could not score is counted in peaks_unscored, not as a miss.
- A summer row is the sum of the months present in the input, not necessarily a
  complete four-month season. official_peaks and months_in_season stay tied to
  the full season in ``cfg``; months_supplied < months_in_season says the season
  is partial. A supplied month with no hits still has a row (of zeros); an
  omitted month has no row.
- cap_history_complete is the AND of cap_count_complete over the supplied rows of
  the period: the cap history before each supplied decision was complete. It does
  not require every season month to be present and does not mean the whole month
  was evaluated. period_days_complete says that: True only if every in-season day
  of the period was supplied (for a summer, every in-season day of every season
  month, so an omitted month makes it False).
- Labels are under whatever convention run_backtest used; its output does not
  record which. convention_sensitive_days counts scored days whose label the
  other convention would change.
- classify() labels a curtail whose window misses the peak interval "miss", so
  missed_with_curtail is part of misses, and every final curtail is a hit, a
  false alarm or a missed_with_curtail:
  curtail_days = hits + false_alarms + missed_with_curtail.
- ``_check_row`` checks consistency only: a scored row has a label, the label
  belongs to the peak or non-peak set for that day, it agrees with the decision,
  and a curtail has a window. It does NOT verify that a peak-day curtail
  labelled hit or miss is correct, because that depends on the window, the peak
  hour and the timestamp convention, and run_backtest's output does not record
  the convention. summarize trusts the labels classify() gave.
"""

from __future__ import annotations

import calendar
from collections import Counter, defaultdict
from datetime import date
from typing import Any

import pandas as pd

from learn.backtest import BACKTEST_COLUMNS, _peaks_by_month
from learn.reconcile import _interval_start
from sense.config import SenseConfig
from sense.schedule import scan_times

TOTALS_COLUMNS: list[str] = [
    "level",
    "period",
    "days_supplied",
    "days_scored",
    "days_unscored",
    "official_peaks",
    "peaks_supplied",
    "peaks_unscored",
    "hits",
    "misses",
    "false_alarms",
    "correct_passes",
    "curtail_days",
    "missed_with_curtail",
    "capped_days",
    "hours_curtailed",
    "convention_sensitive_days",
    "months_supplied",
    "months_in_season",
    "cap_history_complete",
    "period_days_complete",
]

SUMMED_COLUMNS: list[str] = [
    "days_supplied",
    "days_scored",
    "days_unscored",
    "peaks_supplied",
    "peaks_unscored",
    "hits",
    "misses",
    "false_alarms",
    "correct_passes",
    "curtail_days",
    "missed_with_curtail",
    "capped_days",
    "hours_curtailed",
    "convention_sensitive_days",
    "months_supplied",
]
"""A summer row is the sum of its month rows for these columns (every count
except official_peaks and months_in_season, which follow the full season)."""


def summarize(df: pd.DataFrame, fourcp: pd.DataFrame, cfg: SenseConfig) -> pd.DataFrame:
    """Monthly and summer totals of ``run_backtest``'s output ``df``.

    ``fourcp`` is the official 4CP table in the shape run_backtest takes; for
    every year in ``df`` it must have exactly one peak for each season month in
    ``cfg`` (other years are ignored). ``cfg`` gives the season. An empty ``df``
    with the backtest columns gives an empty table. See the module docstring for
    how to read each column.
    """
    missing = [c for c in BACKTEST_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"backtest output lacks column(s): {', '.join(missing)}")
    if df.empty:
        return pd.DataFrame(columns=TOTALS_COLUMNS)

    records = df.to_dict("records")
    days = [pd.Timestamp(r["day"]).date() for r in records]
    _check_days(days, cfg)
    years = sorted({d.year for d in days})
    peak_days = _peak_days(fourcp, years, cfg)

    by_month: dict[tuple[int, int], list[tuple[date, dict]]] = defaultdict(list)
    for day, rec in zip(days, records):
        _check_row(day, rec, peak_days[(day.year, day.month)])
        by_month[(day.year, day.month)].append((day, rec))

    rows = []
    for year in years:
        months = [_month_row(key, by_month[key], peak_days[key], cfg) for key in sorted(by_month) if key[0] == year]
        rows.extend(months)
        rows.append(_summer_row(year, months, cfg))
    return pd.DataFrame(rows, columns=TOTALS_COLUMNS)


def _missing(value: Any) -> bool:
    return value is None or pd.isna(value)


def _true(value: Any) -> bool:
    """True only for a real True (a missing value counts as False)."""
    return not _missing(value) and bool(value)


def _check_days(days: list[date], cfg: SenseConfig) -> None:
    seen: set[date] = set()
    for day in days:
        if day in seen:
            raise ValueError(f"{day} appears more than once in the backtest output")
        seen.add(day)
        if not scan_times(day, cfg):
            raise ValueError(f"{day} is outside the season")


def _peak_days(fourcp: pd.DataFrame, years: list[int], cfg: SenseConfig) -> dict[tuple[int, int], date]:
    """The official peak day of each season month of ``years``.

    Refuses a missing or duplicated month (``_peaks_by_month`` refuses the
    duplicate); other years and months of the table are ignored. Also refuses a
    peak whose day depends on the start/end reading (published at midnight),
    because the backtest output does not say which reading it used."""
    keep = fourcp["year"].astype(int).isin(years) & fourcp["month"].astype(int).isin(cfg.season_months)
    peaks = _peaks_by_month(fourcp[keep])
    out: dict[tuple[int, int], date] = {}
    for year in years:
        for month in cfg.season_months:
            if (year, month) not in peaks:
                raise ValueError(f"the 4CP table has no official peak for {year}-{month:02d}")
            published = peaks[(year, month)]
            days = {_interval_start(published, c).date() for c in ("start", "end")}
            if len(days) != 1:
                raise ValueError(
                    f"the {year}-{month:02d} peak ({published}) falls on a different day "
                    "under the start and end readings"
                )
            out[(year, month)] = days.pop()
    return out


def _check_row(day: date, rec: dict, peak_day: date) -> None:
    """Consistency checks on one scored row, and nothing more.

    Checks that a scored row has a label, that the label belongs to the peak or
    non-peak set for that day, that it agrees with the decision, and that a
    curtail has a window. It does NOT verify that a peak-day curtail labelled hit
    or miss is correct: that depends on the window, the peak hour and the
    timestamp convention, and run_backtest's output does not record the
    convention. summarize trusts the labels classify() gave."""
    if not _true(rec["scored"]):
        return
    label = rec["label"]
    if _missing(label):
        raise ValueError(f"scored row {day} has no label")
    is_peak = day == peak_day
    if label not in ({"hit", "miss"} if is_peak else {"false_alarm", "correct_pass"}):
        raise ValueError(
            f"{day} is labelled {label!r}, but the 4CP table says it is "
            f"{'' if is_peak else 'not '}its month's peak day"
        )
    curtail = rec["decision"] == "curtail"
    if curtail and (_missing(rec["window_start"]) or _missing(rec["window_end"])):
        raise ValueError(f"curtail row {day} has no window")
    if label != "miss" and (label in {"hit", "false_alarm"}) != curtail:
        raise ValueError(f"{day} is labelled {label!r} but its decision is {rec['decision']!r}")


def _in_season_days(year: int, month: int, cfg: SenseConfig) -> set[date]:
    """In-season days of one month: the days ``scan_times`` gives scans for, the
    same check run_backtest's ``_check_days`` and ``_cap_count_complete`` use."""
    n = calendar.monthrange(year, month)[1]
    return {d for d in (date(year, month, k) for k in range(1, n + 1)) if scan_times(d, cfg)}


def _month_row(
    key: tuple[int, int], entries: list[tuple[date, dict]], peak_day: date, cfg: SenseConfig
) -> dict[str, Any]:
    year, month = key
    supplied = {day for day, _ in entries}
    scored = [rec for _, rec in entries if _true(rec["scored"])]
    labels = Counter(rec["label"] for rec in scored)
    curtails = [rec for rec in scored if rec["decision"] == "curtail"]  # final calls; capped days are stand_by
    return {
        "level": "month",
        "period": f"{year}-{month:02d}",
        "days_supplied": len(entries),
        "days_scored": len(scored),
        "days_unscored": len(entries) - len(scored),
        "official_peaks": 1,
        "peaks_supplied": int(peak_day in supplied),
        "peaks_unscored": sum(1 for day, rec in entries if day == peak_day and not _true(rec["scored"])),
        "hits": labels["hit"],
        "misses": labels["miss"],
        "false_alarms": labels["false_alarm"],
        "correct_passes": labels["correct_pass"],
        "curtail_days": len(curtails),
        "missed_with_curtail": sum(1 for rec in curtails if rec["label"] == "miss"),
        "capped_days": sum(1 for _, rec in entries if _true(rec["cap_applied"])),
        # classify() covers hours start_hour <= h < end_hour, so a window spans end - start hours.
        "hours_curtailed": sum(int(rec["window_end"]) - int(rec["window_start"]) for rec in curtails),
        "convention_sensitive_days": sum(1 for rec in scored if _true(rec["convention_sensitive"])),
        "months_supplied": 1,
        "months_in_season": 1,
        "cap_history_complete": all(_true(rec["cap_count_complete"]) for _, rec in entries),
        "period_days_complete": _in_season_days(year, month, cfg) <= supplied,
    }


def _summer_row(year: int, months: list[dict[str, Any]], cfg: SenseConfig) -> dict[str, Any]:
    """The sum of the month rows present; official_peaks and months_in_season
    follow the full season (``_peak_days`` has checked every season month)."""
    season = len(cfg.season_months)
    row: dict[str, Any] = {"level": "summer", "period": f"{year} summer"}
    row.update({c: sum(m[c] for m in months) for c in SUMMED_COLUMNS})
    row["official_peaks"] = season
    row["months_in_season"] = season
    row["cap_history_complete"] = all(m["cap_history_complete"] for m in months)
    row["period_days_complete"] = len(months) == season and all(m["period_days_complete"] for m in months)
    return row
