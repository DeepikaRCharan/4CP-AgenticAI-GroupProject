"""Step 9b: the dollar scorecard.

Money rule (docs/design_decisions.md, "Metrics for each"): net dollars = charges
avoided minus the cost of curtailing. Every number comes from the facility the
caller passes in; learn.run reads decide/bench/facility.json and records its
sha256 in run.json. This module reads no file and never imports decide.bench.

- Charges avoided: ``charges_at_stake_per_peak_usd`` for every hit, a final
  curtail whose window covers the month's official 4CP interval (the label
  learn.reconcile.classify gave), that holds under BOTH readings of ERCOT's
  time. A convention-sensitive hit earns $0 and is counted in
  hits_convention_sensitive.
- Cost of curtailing: ``curtailable_mw`` x hours x ``curtail_cost_per_mwh`` for
  every FINAL curtail window: a hit, a false alarm or a peak-day curtail with
  the wrong window.
- $0: a miss, an unscored peak, a peak day not supplied, stand_by, no_action, and
  a call the notice or the monthly cap blocked (run_backtest has already made it
  stand_by, so it has no window).
- Lost savings: ``charges_at_stake_per_peak_usd`` for every official peak not
  credited, unscored and unsupplied peaks and convention-sensitive hits included. Shown beside net dollars and
  never subtracted from them.

``day_dollars`` is the per-row core. It needs only ``DAY_INPUT_COLUMNS``, so it
works on any table of backtest rows, including a subset such as the nine
evaluation cases. ``scorecard`` aggregates it per summer and in total, and adds
two references, do nothing ($0) and perfect foresight, plus the regret (perfect
foresight minus this run). ``DOLLAR_NOTE`` in learn.backtest states the rule and
the reading of the Blueprint's "Miss one and they don't".
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from typing import Any

import pandas as pd

from learn.backtest import MAX_CURTAIL_DAYS_PER_MONTH, NOTICE_HOURS, _peaks_by_month, decision_time
from learn.outcome import Convention
from learn.reconcile import classify
from learn.totals import _missing, _peak_days, _true, summarize
from schemas.window import SCAN_WINDOW_END_HOUR, SCAN_WINDOW_START_HOUR, TimeWindow
from sense.config import CT, SenseConfig

FACILITY_FIELDS = (
    "charges_at_stake_per_peak_usd",
    "curtailable_mw",
    "curtail_cost_per_mwh",
    "notice_hours",
    "max_events_per_month",
)
"""The facility fields the scorecard reads (decide/bench/facility.json)."""

DAY_INPUT_COLUMNS = ["scored", "decision", "window_start", "window_end", "label", "convention_sensitive"]
DAY_COLUMNS = ["charges_avoided", "curtail_cost", "net_dollars"]

SCORECARD_ROWS = ("run", "do_nothing", "perfect_foresight", "regret")
"""Rows of each period, in this order. "regret" fills only the net columns."""

COUNT_COLUMNS = [
    "peaks",
    "hits",
    "misses",  # peaks - hits: unscored and unsupplied peaks count (unlike totals.csv's misses)
    "peaks_unscored",
    "peaks_not_supplied",
    "false_alarm_days",
    "curtail_days",
    "hours_curtailed",
    "hits_convention_sensitive",  # hits under the run's reading only: counted in hits, credited $0
]

PF_COLUMNS = ["day", "interval_time_published", "window_start", "window_end", "hours"]


def net_at(cost_per_mwh: float) -> str:
    """Column name of the net dollars at a sensitivity cost: net_at(100.0) is "net_at_100"."""
    return f"net_at_{cost_per_mwh:g}"


def scorecard_columns(sensitivity_costs: Iterable[float]) -> list[str]:
    return [
        "period", "row", *COUNT_COLUMNS,
        "charges_avoided", "curtail_cost", "net_dollars", "lost_savings",
        *(net_at(c) for c in sensitivity_costs),
        "period_days_complete",
    ]


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and value >= 0


def check_facility(facility: Mapping[str, Any]) -> None:
    """Refuse a facility without the fields the scorecard reads, with a negative or
    non-number amount, or whose notice or cap differs from the backtest's
    NOTICE_HOURS / MAX_CURTAIL_DAYS_PER_MONTH (the constants that produced the
    table being priced)."""
    missing = [f for f in FACILITY_FIELDS if f not in facility]
    if missing:
        raise ValueError(f"the facility lacks field(s): {', '.join(missing)}")
    for f in ("charges_at_stake_per_peak_usd", "curtailable_mw", "curtail_cost_per_mwh"):
        if not _number(facility[f]):
            raise ValueError(f"facility {f} must be a number >= 0, not {facility[f]!r}")
    if int(facility["notice_hours"]) != NOTICE_HOURS or int(facility["max_events_per_month"]) != MAX_CURTAIL_DAYS_PER_MONTH:
        raise ValueError(
            f"the facility (notice {facility['notice_hours']} h, cap {facility['max_events_per_month']}) does not "
            f"match the backtest's NOTICE_HOURS={NOTICE_HOURS} and "
            f"MAX_CURTAIL_DAYS_PER_MONTH={MAX_CURTAIL_DAYS_PER_MONTH}, which produced the table"
        )


def _sensitivity_costs(facility: Mapping[str, Any], sensitivity: Sequence[Mapping[str, Any]]) -> list[float]:
    """The curtailment cost of each sensitivity facility; each may differ from the
    base facility only in curtail_cost_per_mwh."""
    costs = []
    for alt in sensitivity:
        check_facility(alt)
        other = sorted(k for k in set(facility) | set(alt) if k != "curtail_cost_per_mwh" and facility.get(k) != alt.get(k))
        if other:
            raise ValueError(f"a sensitivity facility differs from the base in more than its curtailment cost: {other}")
        costs.append(float(alt["curtail_cost_per_mwh"]))
    if len(set(costs)) != len(costs):
        raise ValueError(f"the sensitivity costs repeat: {costs}")
    return costs


# ---------------------------------------------------------------- per row


def day_dollars(rows: pd.DataFrame, facility: Mapping[str, Any]) -> pd.DataFrame:
    """``rows`` with charges_avoided, curtail_cost and net_dollars added, one value
    per row (index kept), plus convention_sensitive_hit. Only a scored, final
    curtail costs money; only a hit that holds under both readings saves it. Needs
    only DAY_INPUT_COLUMNS, so any subset of backtest rows works."""
    check_facility(facility)
    missing = [c for c in DAY_INPUT_COLUMNS if c not in rows.columns]
    if missing:
        raise ValueError(f"the rows lack column(s): {', '.join(missing)}")
    stake = float(facility["charges_at_stake_per_peak_usd"])
    rate = float(facility["curtailable_mw"]) * float(facility["curtail_cost_per_mwh"])
    avoided, cost, sensitive = [], [], []
    for idx, rec in zip(rows.index, rows[DAY_INPUT_COLUMNS].to_dict("records")):
        curtail = _true(rec["scored"]) and rec["decision"] == "curtail"
        is_hit = rec["label"] == "hit"
        if is_hit and not curtail:
            raise ValueError(f"row {idx}: labelled 'hit' but it is not a scored curtail")
        hours = 0
        if curtail:
            if _missing(rec["window_start"]) or _missing(rec["window_end"]):
                raise ValueError(f"row {idx}: a curtail has no window")
            hours = int(rec["window_end"]) - int(rec["window_start"])
            if hours <= 0:
                raise ValueError(f"row {idx}: a curtail window must end after it starts")
        flagged = is_hit and _true(rec["convention_sensitive"])
        avoided.append(stake if is_hit and not flagged else 0.0)
        cost.append(round(rate * hours, 2))
        sensitive.append(flagged)
    out = rows.copy()
    out["charges_avoided"] = avoided
    out["curtail_cost"] = cost
    out["net_dollars"] = [round(a - c, 2) for a, c in zip(avoided, cost)]
    out["convention_sensitive_hit"] = sensitive
    return out


# ---------------------------------------------------------------- perfect foresight


def perfect_foresight_window(day: date, published: datetime, as_of) -> TimeWindow | None:
    """The shortest whole-hour window that classify labels a hit under BOTH readings
    of ERCOT's published time (the eval cases' conservative rule), starting no
    earlier than ``as_of`` + NOTICE_HOURS (the arithmetic of run_backtest's notice
    check) and inside the TimeWindow bounds. Earliest start on a tie; None if no
    window can."""
    local = pd.Timestamp(as_of)
    if local.tzinfo is None:
        raise ValueError("as_of needs a time zone")
    local = local.tz_convert(CT)
    earliest_minute = local.hour * 60 + local.minute + NOTICE_HOURS * 60
    first = max(SCAN_WINDOW_START_HOUR, -(-earliest_minute // 60))
    for length in range(1, SCAN_WINDOW_END_HOUR - SCAN_WINDOW_START_HOUR + 1):
        for start in range(first, SCAN_WINDOW_END_HOUR - length + 1):
            window = TimeWindow(start_hour=start, end_hour=start + length)
            outcome = classify("curtail", window, day, published, "end")
            if outcome.label == "hit" and not outcome.convention_sensitive:
                return window
    return None


def perfect_foresight(fourcp: pd.DataFrame, years: Iterable[int], cfg: SenseConfig) -> pd.DataFrame:
    """One row per official peak of ``years``: the perfect-foresight window, decided
    at the peak day's first scan (``decision_time``), and its hours (0 if none)."""
    years = sorted(set(years))
    peak_days = _peak_days(fourcp, years, cfg)
    published = _peaks_by_month(fourcp)
    rows = []
    for key in sorted(peak_days):
        day = peak_days[key]
        w = perfect_foresight_window(day, published[key], decision_time(day, cfg))
        rows.append({
            "day": day,
            "interval_time_published": published[key],
            "window_start": None if w is None else w.start_hour,
            "window_end": None if w is None else w.end_hour,
            "hours": 0 if w is None else w.end_hour - w.start_hour,
        })
    return pd.DataFrame(rows, columns=PF_COLUMNS)


def _reference_rows(pf: pd.DataFrame) -> pd.DataFrame:
    """Perfect foresight as backtest rows, so day_dollars prices it like any run."""
    rows = []
    for r in pf.to_dict("records"):
        reached = not _missing(r["window_start"])
        rows.append({
            "day": r["day"], "scored": True, "decision": "curtail" if reached else "no_action",
            "window_start": r["window_start"] if reached else None,
            "window_end": r["window_end"] if reached else None,
            "label": "hit" if reached else "miss",
            "convention_sensitive": False,  # perfect_foresight_window needs a hit under both readings
        })
    return pd.DataFrame(rows, columns=["day", *DAY_INPUT_COLUMNS])


# ---------------------------------------------------------------- the scorecard


def _check_labels(bt: pd.DataFrame, fourcp: pd.DataFrame, convention: Convention) -> None:
    """Every scored row's label is the one classify gives under ``convention``, so
    the table is priced under the reading it was labelled with."""
    published = _peaks_by_month(fourcp)
    for rec in bt.to_dict("records"):
        if not _true(rec["scored"]):
            continue
        day = pd.Timestamp(rec["day"]).date()
        window = None
        if rec["decision"] == "curtail":
            window = TimeWindow(start_hour=int(rec["window_start"]), end_hour=int(rec["window_end"]))
        label = classify(rec["decision"], window, day, published[(day.year, day.month)], convention).label
        if label != rec["label"]:
            raise ValueError(
                f"{day} is labelled {rec['label']!r}, but classify gives {label!r} under the {convention!r} "
                "reading; pass the convention the backtest used"
            )


def _total(part: pd.DataFrame, column: str) -> float:
    return round(float(part[column].sum()), 2)


def _money(parts: list[pd.DataFrame], costs: list[float], missed: int, stake: float) -> dict[str, float]:
    base, alts = parts[0], parts[1:]
    avoided, cost = _total(base, "charges_avoided"), _total(base, "curtail_cost")
    return {
        "charges_avoided": avoided,
        "curtail_cost": cost,
        "net_dollars": round(avoided - cost, 2),
        "lost_savings": round(missed * stake, 2),
        **{net_at(c): _total(a, "net_dollars") for c, a in zip(costs, alts)},
    }


def _check_net(period: str, name: str, parts: list[pd.DataFrame], costs: list[float],
               facility: Mapping[str, Any]) -> None:
    """Every day's net_dollars is its charges avoided minus its curtailment cost, for
    the base facility and each sensitivity cost (the net_at_* columns are summed
    from these daily values, so a wrong net would otherwise reach them unchecked)."""
    for cost_per_mwh, d in zip([float(facility["curtail_cost_per_mwh"]), *costs], parts):
        expected = (d["charges_avoided"] - d["curtail_cost"]).round(2)
        bad = d.index[d["net_dollars"].round(2) != expected]
        if len(bad):
            i = bad[0]
            day = d.loc[i, "day"] if "day" in d.columns else i
            raise ValueError(
                f"{period} {name} at ${cost_per_mwh:g}/MWh: {day} has net_dollars {d.loc[i, 'net_dollars']}, but "
                f"charges avoided {d.loc[i, 'charges_avoided']} minus curtailment cost {d.loc[i, 'curtail_cost']} "
                f"is {expected[i]}"
            )


def _summer_rows(period: str, s: pd.Series, run: list[pd.DataFrame], ref: list[pd.DataFrame],
                 costs: list[float], facility: Mapping[str, Any]) -> dict[str, dict]:
    _check_net(period, "run", run, costs, facility)
    _check_net(period, "perfect foresight", ref, costs, facility)
    stake = float(facility["charges_at_stake_per_peak_usd"])
    rate = float(facility["curtailable_mw"]) * float(facility["curtail_cost_per_mwh"])
    peaks, hits, hours = int(s["official_peaks"]), int(s["hits"]), int(s["hours_curtailed"])
    sens = int(run[0]["convention_sensitive_hit"].sum())
    credited = hits - sens
    avoided, cost = _total(run[0], "charges_avoided"), _total(run[0], "curtail_cost")
    if avoided != round(credited * stake, 2) or cost != round(hours * rate, 2):
        raise ValueError(
            f"{period}: the per-day dollars (avoided {avoided}, cost {cost}) disagree with summarize "
            f"({hits} hits, {sens} of them convention-sensitive, {hours} hours)"
        )
    ref_base = ref[0]
    ref_hits = int((ref_base["label"] == "hit").sum())
    ref_hours = sum(int(e) - int(b) for b, e, d in zip(ref_base["window_start"], ref_base["window_end"], ref_base["decision"])
                    if d == "curtail")
    out = {
        "run": {
            "peaks": peaks, "hits": hits, "misses": peaks - hits,
            "peaks_unscored": int(s["peaks_unscored"]), "peaks_not_supplied": peaks - int(s["peaks_supplied"]),
            "false_alarm_days": int(s["false_alarms"]), "curtail_days": int(s["curtail_days"]),
            "hours_curtailed": hours, "hits_convention_sensitive": sens,
            **_money(run, costs, peaks - credited, stake),
        },
        "do_nothing": {
            "peaks": peaks, "hits": 0, "misses": peaks, **{c: 0 for c in COUNT_COLUMNS[3:]},
            "charges_avoided": 0.0, "curtail_cost": 0.0, "net_dollars": 0.0, "lost_savings": round(peaks * stake, 2),
            **{net_at(c): 0.0 for c in costs},
        },
        "perfect_foresight": {
            "peaks": peaks, "hits": ref_hits, "misses": peaks - ref_hits, "peaks_unscored": 0, "peaks_not_supplied": 0,
            "false_alarm_days": 0, "curtail_days": ref_hits, "hours_curtailed": ref_hours,
            "hits_convention_sensitive": 0,
            **_money(ref, costs, peaks - ref_hits, stake),
        },
    }
    for row in out.values():
        row["period_days_complete"] = bool(s["period_days_complete"])
    return out


def _sum_rows(per_summer: list[dict[str, dict]]) -> dict[str, dict]:
    out = {}
    for row in ("run", "do_nothing", "perfect_foresight"):
        parts = [p[row] for p in per_summer]
        summed = {}
        for k in parts[0]:
            if k == "period_days_complete":
                summed[k] = all(p[k] for p in parts)
            elif isinstance(parts[0][k], float):
                summed[k] = round(sum(p[k] for p in parts), 2)
            else:
                summed[k] = sum(p[k] for p in parts)
        out[row] = summed
    return out


def _with_regret(rows: dict[str, dict], costs: list[float]) -> dict[str, dict]:
    pf, run = rows["perfect_foresight"], rows["run"]
    rows["regret"] = {
        "net_dollars": round(pf["net_dollars"] - run["net_dollars"], 2),
        **{net_at(c): round(pf[net_at(c)] - run[net_at(c)], 2) for c in costs},
        "period_days_complete": run["period_days_complete"],
    }
    return rows


def scorecard(
    bt: pd.DataFrame,
    fourcp: pd.DataFrame,
    cfg: SenseConfig,
    convention: Convention,
    facility: Mapping[str, Any],
    sensitivity: Sequence[Mapping[str, Any]],
) -> pd.DataFrame:
    """The dollar scorecard of a backtest table: for each summer in ``bt`` and a
    "total" period, the rows SCORECARD_ROWS in that order.

    ``bt`` is run_backtest's output (any policy); ``fourcp`` the official 4CP
    table; ``convention`` the reading ``bt`` was labelled with (checked row by
    row). ``facility`` and the ``sensitivity`` facilities (same facility, other
    curtailment costs) are passed in by the caller. Counts come from
    ``summarize``; dollars from ``day_dollars``, and the two must agree; each
    day's net must be its charges avoided minus its cost (run and perfect foresight).
    "misses" is peaks - hits, so unscored and unsupplied peaks count as missed
    and in lost_savings; period_days_complete says when a period is partial
    (see ``incomplete_warnings``)."""
    check_facility(facility)
    costs = _sensitivity_costs(facility, sensitivity)
    columns = scorecard_columns(costs)
    totals = summarize(bt, fourcp, cfg)
    if totals.empty:
        return pd.DataFrame(columns=columns)
    _check_labels(bt, fourcp, convention)
    summers = totals[totals["level"] == "summer"]
    years = [int(p[:4]) for p in summers["period"]]
    pf = perfect_foresight(fourcp, years, cfg)
    facilities = [facility, *sensitivity]
    run_all = [day_dollars(bt, f) for f in facilities]
    ref_all = [day_dollars(_reference_rows(pf), f) for f in facilities]
    run_year = [pd.Timestamp(d).year for d in bt["day"]]
    ref_year = [d.year for d in pf["day"]]

    per_summer, periods = [], []
    for (_, s), year in zip(summers.iterrows(), years):
        run = [d[[y == year for y in run_year]] for d in run_all]
        ref = [d[[y == year for y in ref_year]] for d in ref_all]
        rows = _summer_rows(s["period"], s, run, ref, costs, facility)
        per_summer.append(rows)
        periods.append((s["period"], _with_regret(dict(rows), costs)))
    periods.append(("total", _with_regret(_sum_rows(per_summer), costs)))

    records = [{"period": p, "row": r, **rows[r]} for p, rows in periods for r in SCORECARD_ROWS]
    out = pd.DataFrame(records, columns=columns)
    for c in COUNT_COLUMNS:
        out[c] = out[c].astype("Int64")
    return out


def incomplete_warnings(card: pd.DataFrame) -> list[str]:
    """One warning per period whose run row is not a full season."""
    out = []
    for _, r in card[card["row"] == "run"].iterrows():
        if not r["period_days_complete"]:
            out.append(
                f"{r['period']}: not every in-season day was supplied; {int(r['peaks_not_supplied'])} official "
                "peak(s) not supplied count as misses and lost savings, so the dollars are not a full-season result"
            )
    return out
