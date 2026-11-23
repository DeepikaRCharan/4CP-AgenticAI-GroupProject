"""summarize(): monthly and summer totals of run_backtest's output. Every row is
SYNTHETIC and hand-built in BACKTEST_COLUMNS shape; scored rows are labelled by
the real classify(). No replay, no data loading."""

import calendar
from datetime import date

import pandas as pd
import pytest

from learn.backtest import BACKTEST_COLUMNS
from learn.reconcile import classify
from learn.totals import SUMMED_COLUMNS, TOTALS_COLUMNS, summarize
from schemas.window import TimeWindow
from sense.config import CT, SenseConfig
from sense.fourcp import load_4cp

# SYNTHETIC official 4CP times, the same every year: (day of month, published time).
PEAKS = {6: (20, "17:00"), 7: (15, "17:00"), 8: (18, "17:00"), 9: (4, "17:30")}
CURTAIL = (16, 18)  # covers the peak interval start under the default "end" reading


def _published(year: int, month: int) -> pd.Timestamp:
    day, hhmm = PEAKS[month]
    return pd.Timestamp(f"{year}-{month:02d}-{day:02d} {hhmm}", tz=CT)


def peak(year: int, month: int) -> date:
    return date(year, month, PEAKS[month][0])


def _fourcp(years=(2024,), drop=(), extra=()) -> pd.DataFrame:
    """SYNTHETIC official 4CP table in load_4cp()'s shape. ``drop``: (year, month)
    pairs to leave out; ``extra``: (year, month, published) rows to add."""
    keys = [(y, m) for y in years for m in PEAKS if (y, m) not in set(drop)]
    times = [_published(y, m) for y, m in keys] + [pd.Timestamp(t, tz=CT) for _, _, t in extra]
    keys += [(y, m) for y, m, _ in extra]
    n = len(keys)
    return pd.DataFrame(
        {
            "year": [y for y, _ in keys],
            "month": [m for _, m in keys],
            "interval_time_published": times,
            "interval_convention": ["unconfirmed (start or end of interval)"] * n,
            "demand_mw": [80_000.0] * n,
            "source_doc_id": ["synthetic"] * n,
            "source_published_at": ["2025-11-24T08:38:19-06:00"] * n,
        }
    )


def _row(day, decision="no_action", window=None, *, scored=True, cap_applied=False, uncapped=None, complete=True) -> dict:
    """One SYNTHETIC run_backtest row; a scored row is labelled by the real classify()."""
    outcome = None
    if scored:
        w = None if window is None else TimeWindow(start_hour=window[0], end_hour=window[1])
        outcome = classify(decision, w, day, _published(day.year, day.month).to_pydatetime())
    has_window = scored and window is not None
    return {
        "day": day,
        "as_of": pd.Timestamp(day.year, day.month, day.day, 7).tz_localize(CT),
        "scored": scored,
        "reason": None if scored else "NotScorableError: SYNTHETIC gap",
        "decision": decision if scored else None,
        "window_start": window[0] if has_window else None,
        "window_end": window[1] if has_window else None,
        "label": None if outcome is None else outcome.label,
        "convention_sensitive": None if outcome is None else outcome.convention_sensitive,
        "peak_probability": 0.5 if scored else None,
        "baseline_alert": (decision == "curtail") if scored else None,
        "forecast_peak_mw": 80_000.0,
        "forecast_peak_hour": 16,
        "month_to_date_peak_mw": 79_000.0,
        "cap_applied": cap_applied,
        "events_used_before": 0,
        "uncapped_window_start": None if uncapped is None else uncapped[0],
        "uncapped_window_end": None if uncapped is None else uncapped[1],
        "cap_count_complete": complete,
    }


def hit(day):
    return _row(day, "curtail", CURTAIL)


def curtail(day, window=CURTAIL):
    return _row(day, "curtail", window)


def no_action(day):
    return _row(day)


def unscored(day):
    return _row(day, scored=False)


def capped(day):
    """A curtail the cap turned into stand_by: no window, blocked window kept for audit."""
    return _row(day, "stand_by", cap_applied=True, uncapped=CURTAIL)


def _df(rows) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=BACKTEST_COLUMNS)


def _days_of(year: int, month: int) -> list[date]:
    return [date(year, month, k) for k in range(1, calendar.monthrange(year, month)[1] + 1)]


def _every_day(year: int, months) -> list[dict]:
    """Every day of ``months``: a hit on each peak day, no_action otherwise."""
    return [hit(d) if d == peak(year, d.month) else no_action(d) for m in months for d in _days_of(year, m)]


def _get(out: pd.DataFrame, period: str) -> pd.Series:
    rows = out[out["period"] == period]
    assert len(rows) == 1, period
    return rows.iloc[0]


def _months_of(out: pd.DataFrame, year: int) -> pd.DataFrame:
    return out[(out["level"] == "month") & out["period"].str.startswith(f"{year}-")]


def _assert_identities(out: pd.DataFrame, cfg: SenseConfig) -> None:
    for _, r in out.iterrows():
        assert r["days_scored"] + r["days_unscored"] == r["days_supplied"]
        assert r["peaks_supplied"] == r["peaks_unscored"] + r["hits"] + r["misses"]
        assert r["curtail_days"] == r["hits"] + r["false_alarms"] + r["missed_with_curtail"]
        assert r["missed_with_curtail"] <= r["misses"]
    for period in out.loc[out["level"] == "summer", "period"]:
        year = int(period.split()[0])
        months, summer = _months_of(out, year), _get(out, period)
        for c in SUMMED_COLUMNS:
            assert summer[c] == months[c].sum(), c
        assert summer["official_peaks"] == summer["months_in_season"] == len(cfg.season_months)
        assert summer["cap_history_complete"] == months["cap_history_complete"].all()
        assert summer["period_days_complete"] == (
            len(months) == len(cfg.season_months) and months["period_days_complete"].all()
        )


@pytest.fixture
def cfg(tmp_path) -> SenseConfig:
    return SenseConfig(data_dir=tmp_path / "data")


def test_synthetic_4cp_table_has_the_load_4cp_shape():
    assert list(_fourcp().columns) == list(load_4cp().columns)


# ---------------------------------------------------------------- counts


def test_a_each_label_is_counted(cfg):
    """One month has one peak day, so it holds a hit or a miss, not both:
    June has a miss and a correct pass; July a hit, a false alarm and a correct pass."""
    rows = [
        no_action(peak(2024, 6)), no_action(date(2024, 6, 3)),
        hit(peak(2024, 7)), curtail(date(2024, 7, 2)), no_action(date(2024, 7, 3)),
    ]
    out = summarize(_df(rows), _fourcp(), cfg)
    assert list(out["period"]) == ["2024-06", "2024-07", "2024 summer"]
    june, july, summer = _get(out, "2024-06"), _get(out, "2024-07"), _get(out, "2024 summer")
    labels = ["hits", "misses", "false_alarms", "correct_passes"]
    assert list(june[labels]) == [0, 1, 0, 1]
    assert list(july[labels]) == [1, 0, 1, 1]
    assert list(summer[labels]) == [1, 1, 1, 2]
    assert (july["curtail_days"], july["hours_curtailed"]) == (2, 4)
    _assert_identities(out, cfg)


def test_b_an_unscored_non_peak_day_counts_only_in_days_unscored(cfg):
    july = _get(summarize(_df([no_action(date(2024, 7, 1)), unscored(date(2024, 7, 2))]), _fourcp(), cfg), "2024-07")
    assert (july["days_supplied"], july["days_scored"], july["days_unscored"]) == (2, 1, 1)
    assert list(july[["hits", "misses", "false_alarms", "correct_passes"]]) == [0, 0, 0, 1]
    assert (july["peaks_supplied"], july["peaks_unscored"]) == (0, 0)


def test_c_an_unscored_peak_day_is_neither_a_hit_nor_a_miss(cfg):
    july = _get(summarize(_df([no_action(date(2024, 7, 10)), unscored(peak(2024, 7))]), _fourcp(), cfg), "2024-07")
    assert (july["peaks_supplied"], july["peaks_unscored"], july["hits"], july["misses"]) == (1, 1, 0, 0)
    assert july["peaks_supplied"] == july["peaks_unscored"] + july["hits"] + july["misses"]


def test_d_a_curtail_that_misses_the_peak_is_a_miss_with_curtail(cfg):
    july = _get(summarize(_df([curtail(peak(2024, 7), (12, 14))]), _fourcp(), cfg), "2024-07")
    assert (july["misses"], july["missed_with_curtail"], july["curtail_days"], july["hits"]) == (1, 1, 1, 0)
    assert july["hours_curtailed"] == 2


def test_e_capped_days_add_no_hours(cfg):
    rows = [curtail(date(2024, 7, d)) for d in (2, 3, 4)] + [capped(date(2024, 7, d)) for d in (5, 6)]
    july = _get(summarize(_df(rows), _fourcp(), cfg), "2024-07")
    assert (july["curtail_days"], july["capped_days"], july["hours_curtailed"]) == (3, 2, 6)
    assert (july["false_alarms"], july["correct_passes"]) == (3, 2)


def test_e2_a_capped_peak_day_is_a_miss_without_curtail(cfg):
    july = _get(summarize(_df([capped(peak(2024, 7))]), _fourcp(), cfg), "2024-07")
    assert (july["misses"], july["missed_with_curtail"], july["curtail_days"], july["capped_days"]) == (1, 0, 0, 1)


def test_f_summer_rows_are_the_sum_of_their_months(cfg):
    rows = [
        hit(peak(2023, 6)), no_action(date(2023, 6, 2)), unscored(date(2023, 7, 3)), curtail(date(2023, 7, 4)),
        no_action(peak(2024, 7)), curtail(peak(2024, 8), (12, 14)), capped(date(2024, 8, 30)),
        hit(peak(2024, 9)), unscored(date(2024, 9, 1)),
    ]
    out = summarize(_df(rows), _fourcp((2023, 2024)), cfg)
    assert list(out["period"]) == [
        "2023-06", "2023-07", "2023 summer", "2024-07", "2024-08", "2024-09", "2024 summer",
    ]
    for year in (2023, 2024):
        months, summer = _months_of(out, year), _get(out, f"{year} summer")
        for c in SUMMED_COLUMNS:
            assert summer[c] == months[c].sum(), c
        assert (summer["official_peaks"], summer["months_in_season"]) == (4, 4)
    assert (_get(out, "2023 summer")["months_supplied"], _get(out, "2024 summer")["months_supplied"]) == (2, 3)


def test_g_a_month_without_its_peak_day_supplied(cfg):
    out = summarize(_df([no_action(date(2024, 7, d)) for d in (1, 2, 3)]), _fourcp(), cfg)
    july = _get(out, "2024-07")
    assert (july["official_peaks"], july["peaks_supplied"], july["misses"]) == (1, 0, 0)
    assert _get(out, "2024 summer")["official_peaks"] == 4


def test_h_one_incomplete_cap_history_row_makes_its_periods_false(cfg):
    rows = [no_action(date(2024, 6, 1)), no_action(date(2024, 7, 1)), _row(date(2024, 7, 5), complete=False)]
    out = summarize(_df(rows), _fourcp(), cfg)
    assert _get(out, "2024-06")["cap_history_complete"]
    assert not _get(out, "2024-07")["cap_history_complete"]
    assert not _get(out, "2024 summer")["cap_history_complete"]


def test_i_the_identities_hold_on_every_row(cfg):
    rows = [
        hit(peak(2023, 6)), curtail(date(2023, 6, 2)), no_action(date(2023, 6, 3)), unscored(date(2023, 6, 4)),
        capped(date(2023, 6, 5)), curtail(peak(2023, 7), (12, 14)), no_action(date(2023, 7, 1)),
        _row(date(2023, 7, 2), complete=False), unscored(peak(2024, 8)), curtail(date(2024, 8, 1)),
        capped(date(2024, 8, 2)), capped(peak(2024, 9)), no_action(date(2024, 9, 1)),
    ]
    df = _df(rows)
    out = summarize(df, _fourcp((2023, 2024)), cfg)
    _assert_identities(out, cfg)
    for _, r in out.iterrows():  # scored non-peak days, counted straight from the input
        year = int(r["period"][:4])
        month = None if r["level"] == "summer" else int(r["period"][5:7])
        sel = [x for x in rows if x["day"].year == year and (month is None or x["day"].month == month)]
        scored_non_peak = sum(1 for x in sel if x["scored"] and x["day"] != peak(year, x["day"].month))
        assert r["false_alarms"] + r["correct_passes"] == scored_non_peak


# ---------------------------------------------------------------- guards and edge cases


@pytest.mark.parametrize("column", ["label", "cap_count_complete", "day"])
def test_j_a_missing_column_is_refused(cfg, column):
    df = _df([no_action(date(2024, 7, 1))]).drop(columns=column)
    with pytest.raises(ValueError, match=rf"lacks column\(s\): {column}"):
        summarize(df, _fourcp(), cfg)


def test_j_a_scored_row_without_a_label_is_refused(cfg):
    row = no_action(date(2024, 7, 1))
    row["label"] = None
    with pytest.raises(ValueError, match="scored row 2024-07-01 has no label"):
        summarize(_df([row]), _fourcp(), cfg)


def test_k_empty_input_gives_an_empty_table(cfg):
    out = summarize(pd.DataFrame(columns=BACKTEST_COLUMNS), _fourcp(), cfg)
    assert out.empty and list(out.columns) == TOTALS_COLUMNS


def test_l_a_partial_summer(cfg):
    rows = [no_action(date(2024, 6, d)) for d in (1, 2)] + [hit(peak(2024, 7))]
    summer = _get(summarize(_df(rows), _fourcp(), cfg), "2024 summer")
    assert (summer["months_supplied"], summer["months_in_season"], summer["official_peaks"]) == (2, 4, 4)
    assert not summer["period_days_complete"]


def test_m_a_supplied_month_without_hits_has_zeros_and_an_omitted_month_no_row(cfg):
    out = summarize(_df([no_action(date(2024, 6, 1)), hit(peak(2024, 7))]), _fourcp(), cfg)
    june = _get(out, "2024-06")
    zeros = [
        "days_unscored", "peaks_supplied", "peaks_unscored", "hits", "misses", "false_alarms",
        "curtail_days", "missed_with_curtail", "capped_days", "hours_curtailed", "convention_sensitive_days",
    ]
    assert all(june[c] == 0 for c in zeros)
    assert (june["days_supplied"], june["correct_passes"]) == (1, 1)
    assert not {"2024-08", "2024-09"} & set(out["period"])


def test_n_the_first_ten_days_of_july(cfg):
    july = _get(summarize(_df([no_action(date(2024, 7, d)) for d in range(1, 11)]), _fourcp(), cfg), "2024-07")
    assert july["cap_history_complete"] and not july["period_days_complete"]


def test_o_every_day_supplied_is_complete(cfg):
    july = _get(summarize(_df(_every_day(2024, [7])), _fourcp(), cfg), "2024-07")
    assert july["cap_history_complete"] and july["period_days_complete"]
    summer = _get(summarize(_df(_every_day(2024, cfg.season_months)), _fourcp(), cfg), "2024 summer")
    assert summer["cap_history_complete"] and summer["period_days_complete"]
    assert (summer["days_supplied"], summer["hits"], summer["correct_passes"]) == (122, 4, 118)


def test_p_every_day_of_june_and_july_only(cfg):
    out = summarize(_df(_every_day(2024, [6, 7])), _fourcp(), cfg)
    assert _get(out, "2024-06")["period_days_complete"] and _get(out, "2024-07")["period_days_complete"]
    summer = _get(out, "2024 summer")
    assert summer["cap_history_complete"] and not summer["period_days_complete"]


def test_q_a_missing_peak_for_a_year_in_the_input_is_refused(cfg):
    with pytest.raises(ValueError, match="no official peak for 2024-09"):
        summarize(_df([no_action(date(2024, 7, 1))]), _fourcp(drop=[(2024, 9)]), cfg)


def test_q_a_month_with_two_peaks_is_refused(cfg):
    with pytest.raises(ValueError, match="more than one row for 2024-07"):
        summarize(_df([no_action(date(2024, 7, 1))]), _fourcp(extra=[(2024, 7, "2024-07-16 17:00")]), cfg)


def test_q_years_not_in_the_input_are_ignored(cfg):
    fourcp = _fourcp((2023, 2024), drop=[(2023, 9)], extra=[(2023, 7, "2023-07-16 17:00")])
    out = summarize(_df([no_action(date(2024, 7, 1))]), fourcp, cfg)
    assert list(out["period"]) == ["2024-07", "2024 summer"]


def test_a_label_that_disagrees_with_the_4cp_table_is_refused(cfg):
    row = no_action(date(2024, 7, 10))
    row["label"] = "miss"
    with pytest.raises(ValueError, match="not its month's peak day"):
        summarize(_df([row]), _fourcp(), cfg)


def test_a_label_that_disagrees_with_the_decision_is_refused(cfg):
    row = no_action(date(2024, 7, 10))
    row["label"] = "false_alarm"
    with pytest.raises(ValueError, match="decision is 'no_action'"):
        summarize(_df([row]), _fourcp(), cfg)


def test_a_duplicate_day_is_refused(cfg):
    with pytest.raises(ValueError, match="more than once"):
        summarize(_df([no_action(date(2024, 7, 1))] * 2), _fourcp(), cfg)


def test_a_day_outside_the_season_is_refused(cfg):
    row = no_action(date(2024, 6, 1))
    row["day"] = date(2024, 5, 31)
    with pytest.raises(ValueError, match="outside the season"):
        summarize(_df([row]), _fourcp(), cfg)


def test_a_peak_whose_day_depends_on_the_reading_is_refused(cfg):
    """Published at 00:00 on 16 July: read as the interval end, it starts 23:45 on 15 July."""
    fourcp = _fourcp(drop=[(2024, 7)], extra=[(2024, 7, "2024-07-16 00:00")])
    with pytest.raises(ValueError, match="different day"):
        summarize(_df([no_action(date(2024, 7, 1))]), fourcp, cfg)
