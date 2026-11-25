"""Step 9b: learn.scorecard. Synthetic rows come from learn.tests.test_totals
(SYNTHETIC peaks, labelled by the real classify()). Two tests read committed files:
the real official 4CP table (sense/reference) and the committed baseline run
(learn/runs/baseline-2023-2024). No replay, no data loading."""

import ast
import io
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

import learn.scorecard
from learn.backtest import MAX_CURTAIL_DAYS_PER_MONTH, NOTICE_HOURS
from learn.reconcile import classify
from learn.scorecard import (
    DAY_COLUMNS, DAY_INPUT_COLUMNS, FACILITY_FIELDS, SCORECARD_ROWS, check_facility, day_dollars,
    incomplete_warnings, perfect_foresight, perfect_foresight_window, scorecard, scorecard_columns,
)
from learn.tests.test_totals import _df, _every_day, _fourcp, _row, capped, curtail, hit, no_action, peak, unscored
from learn.totals import summarize
from sense.config import CT, REPO_ROOT, SenseConfig
from sense.fourcp import load_4cp

# The team's agreed facility, written out so the hand figures below are checkable;
# test_the_facility_file_is_the_single_source... ties it to facility.json.
FAC = {"charges_at_stake_per_peak_usd": 15000.0, "curtailable_mw": 1.0, "curtail_cost_per_mwh": 200.0,
       "notice_hours": 2, "max_events_per_month": 3}
SENS = [{**FAC, "curtail_cost_per_mwh": 100.0}, {**FAC, "curtail_cost_per_mwh": 400.0}]
SEASON = (6, 7, 8, 9)
BASELINE = REPO_ROOT / "learn" / "runs" / "baseline-2023-2024"
ZERO = {"charges_avoided": 0.0, "curtail_cost": 0.0, "net_dollars": 0.0}


@pytest.fixture
def cfg(tmp_path) -> SenseConfig:
    return SenseConfig(data_dir=tmp_path / "unused")


def _dollars(rows) -> list[dict]:
    return day_dollars(_df(rows), FAC)[DAY_COLUMNS].to_dict("records")


def _season(year: int, extra=()) -> list[dict]:
    """Every in-season day of ``year``: a hit (16-18) on each SYNTHETIC peak day and
    no_action otherwise; each row in ``extra`` replaces the row of its day."""
    by_day = {r["day"]: r for r in _every_day(year, SEASON)}
    for r in extra:
        by_day[r["day"]] = r
    return [by_day[d] for d in sorted(by_day)]


def _notice_blocked(day: date) -> dict:
    """A curtail the notice check turned into stand_by: no window, blocked window kept."""
    rec = _row(day, "stand_by")
    rec.update(notice_applied=True, notice_window_start=8, notice_window_end=12)
    return rec


def _get(card: pd.DataFrame, period: str, row: str) -> pd.Series:
    sel = card[(card["period"] == period) & (card["row"] == row)]
    assert len(sel) == 1, (period, row)
    return sel.iloc[0]


def _card(rows, years=(2024,), facility=FAC, sensitivity=SENS, convention="end", cfg=None) -> pd.DataFrame:
    return scorecard(_df(rows), _fourcp(years), cfg or SenseConfig(), convention, facility, sensitivity)


# ---------------------------------------------------------------- day_dollars: one value per row


def test_a_hit_saves_the_stake_minus_its_window_cost():
    assert _dollars([hit(peak(2024, 6))]) == [{"charges_avoided": 15000.0, "curtail_cost": 400.0, "net_dollars": 14600.0}]


def test_a_false_alarm_costs_only_its_hours():
    assert _dollars([curtail(date(2024, 6, 3), (14, 19))]) == [
        {"charges_avoided": 0.0, "curtail_cost": 1000.0, "net_dollars": -1000.0}
    ]


def test_a_peak_day_curtail_with_the_wrong_window_costs_and_saves_nothing():
    row = curtail(peak(2024, 9), (12, 14))
    assert row["label"] == "miss"
    assert _dollars([row]) == [{"charges_avoided": 0.0, "curtail_cost": 400.0, "net_dollars": -400.0}]


def test_blocked_unscored_stand_by_and_no_action_rows_cost_nothing():
    rows = [capped(peak(2024, 6)), _notice_blocked(peak(2024, 7)), unscored(peak(2024, 8)),
            _row(date(2024, 9, 1), "stand_by"), no_action(date(2024, 9, 2))]
    assert _dollars(rows) == [ZERO] * 5


def test_day_dollars_works_on_a_subset_with_only_its_six_columns():
    full = _df([hit(peak(2024, 6)), curtail(date(2024, 6, 3), (14, 19)), no_action(date(2024, 6, 4))])
    subset = full.iloc[[0, 1]][DAY_INPUT_COLUMNS]
    out = day_dollars(subset, FAC)
    assert list(out.columns) == [*DAY_INPUT_COLUMNS, *DAY_COLUMNS, "convention_sensitive_hit"]
    assert list(out["net_dollars"]) == [14600.0, -1000.0]
    assert list(out.index) == [0, 1]
    with pytest.raises(ValueError, match="window_end"):
        day_dollars(subset.drop(columns="window_end"), FAC)
    with pytest.raises(ValueError, match="convention_sensitive"):
        day_dollars(subset.drop(columns="convention_sensitive"), FAC)


def _sensitive_hit(day: date) -> dict:
    """A 16-17 curtail on a SYNTHETIC 17:00 peak: a hit under "end" (16:45), a miss under "start" (17:00)."""
    row = _row(day, "curtail", (16, 17))
    assert row["label"] == "hit" and row["convention_sensitive"]
    return row


def test_a_convention_sensitive_hit_earns_nothing_and_is_flagged():
    out = day_dollars(_df([_sensitive_hit(peak(2024, 6)), hit(peak(2024, 7))]), FAC)
    assert out[DAY_COLUMNS].to_dict("records") == [
        {"charges_avoided": 0.0, "curtail_cost": 200.0, "net_dollars": -200.0},
        {"charges_avoided": 15000.0, "curtail_cost": 400.0, "net_dollars": 14600.0},
    ]
    assert list(out["convention_sensitive_hit"]) == [True, False]


def test_the_scorecard_counts_a_convention_sensitive_hit_but_credits_nothing(cfg):
    card = _card(_season(2024, [_sensitive_hit(peak(2024, 6))]), cfg=cfg)
    run = _get(card, "2024 summer", "run")
    assert (run["hits"], run["hits_convention_sensitive"], run["misses"]) == (4, 1, 0)
    assert (run["charges_avoided"], run["lost_savings"]) == (45000.0, 15000.0)  # credited 3; avoided + lost = 4 peaks
    for row in ("do_nothing", "perfect_foresight"):
        assert _get(card, "2024 summer", row)["hits_convention_sensitive"] == 0
    assert _get(card, "total", "run")["hits_convention_sensitive"] == 1


def test_the_summarize_cross_check_catches_a_credited_convention_sensitive_hit(cfg, monkeypatch):
    real = learn.scorecard.day_dollars

    def credits_it(rows, facility):
        out = real(rows, facility)
        flagged = out["convention_sensitive_hit"].to_numpy()
        out.loc[flagged, "charges_avoided"] = facility["charges_at_stake_per_peak_usd"]
        out["net_dollars"] = (out["charges_avoided"] - out["curtail_cost"]).round(2)
        return out

    monkeypatch.setattr(learn.scorecard, "day_dollars", credits_it)
    with pytest.raises(ValueError, match="1 of them convention-sensitive"):
        _card(_season(2024, [_sensitive_hit(peak(2024, 6))]), cfg=cfg)


def test_day_dollars_refuses_rows_it_cannot_price():
    bad_hit = _row(date(2024, 6, 3), "no_action")
    bad_hit["label"] = "hit"
    with pytest.raises(ValueError, match="hit"):
        day_dollars(_df([bad_hit]), FAC)
    no_window = curtail(date(2024, 6, 3))
    no_window["window_end"] = None
    with pytest.raises(ValueError, match="window"):
        day_dollars(_df([no_window]), FAC)


def test_the_facility_is_checked():
    with pytest.raises(ValueError, match="curtailable_mw"):
        check_facility({k: v for k, v in FAC.items() if k != "curtailable_mw"})
    with pytest.raises(ValueError, match="curtail_cost_per_mwh"):
        check_facility({**FAC, "curtail_cost_per_mwh": -1.0})
    with pytest.raises(ValueError, match="NOTICE_HOURS"):
        check_facility({**FAC, "notice_hours": 3})
    with pytest.raises(ValueError, match="MAX_CURTAIL_DAYS_PER_MONTH"):
        check_facility({**FAC, "max_events_per_month": 4})


# ---------------------------------------------------------------- one source of truth


def test_the_facility_file_is_the_single_source_and_matches_the_backtest_constants():
    from decide.bench.tools import cost_sensitivity_facilities, load_facility

    facility = load_facility()
    assert {k: facility[k] for k in FACILITY_FIELDS} == FAC
    assert facility["notice_hours"] == NOTICE_HOURS
    assert facility["max_events_per_month"] == MAX_CURTAIL_DAYS_PER_MONTH
    assert [f["curtail_cost_per_mwh"] for f in cost_sensitivity_facilities()] == [100.0, 400.0]
    check_facility(facility)


def test_the_scorecard_module_reads_no_file_and_does_not_import_decide():
    tree = ast.parse(Path(learn.scorecard.__file__).read_text())
    modules = [n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module]
    modules += [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    assert not any(m.split(".")[0] == "decide" for m in modules), modules
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    names |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert not names & {"open", "read_text", "read_bytes", "read_csv", "load_4cp", "load_facility"}


# ---------------------------------------------------------------- perfect foresight


def _pub(text: str):
    return pd.Timestamp(text, tz=CT).to_pydatetime()


@pytest.mark.parametrize("published, scan, expected", [
    ("17:00", "07:00", (16, 18)),  # end reads hour 16, start reads hour 17
    ("17:30", "07:00", (17, 18)),  # both read hour 17
    ("16:45", "07:00", (16, 17)),  # both read hour 16
    ("16:00", "07:00", (15, 17)),  # end 15, start 16
    ("10:00", "07:00", (9, 11)),   # end 9, start 10; 9 is the earliest start
    ("09:00", "07:00", None),      # would need hour 8, before the notice allows
    ("17:00", "13:30", (16, 18)),  # earliest 15:30, so start 16
    ("17:00", "14:30", None),      # earliest 16:30, so start 17: hour 16 cannot be covered
    ("17:00", "15:00", None),
])
def test_perfect_foresight_is_the_shortest_window_hit_under_both_readings(published, scan, expected):
    day = date(2024, 7, 15)
    w = perfect_foresight_window(day, _pub(f"2024-07-15 {published}"), pd.Timestamp(f"2024-07-15 {scan}", tz=CT))
    assert (None if w is None else (w.start_hour, w.end_hour)) == expected
    if w is not None:
        for convention in ("end", "start"):
            assert classify("curtail", w, day, _pub(f"2024-07-15 {published}"), convention).label == "hit"


def test_perfect_foresight_on_the_real_2023_2024_peaks(cfg):
    pf = perfect_foresight(load_4cp(), [2023, 2024], cfg)
    got = {str(d): (int(s), int(e)) for d, s, e in zip(pf["day"], pf["window_start"], pf["window_end"])}
    assert got == {
        "2023-06-27": (16, 18), "2023-07-31": (16, 18), "2023-08-10": (16, 18), "2023-09-08": (16, 17),
        "2024-06-30": (17, 18), "2024-07-01": (16, 18), "2024-08-20": (16, 18), "2024-09-20": (15, 17),
    }
    assert pf.groupby([d.year for d in pf["day"]])["hours"].sum().to_dict() == {2023: 7, 2024: 7}


# ---------------------------------------------------------------- the scorecard


def test_a_full_summer_hand_checked(cfg):
    card = _card(_season(2024, [curtail(date(2024, 6, 3), (14, 19))]), cfg=cfg)
    assert list(card.columns) == scorecard_columns([100.0, 400.0])
    assert list(zip(card["period"], card["row"])) == [(p, r) for p in ("2024 summer", "total") for r in SCORECARD_ROWS]
    run = _get(card, "2024 summer", "run")
    assert (run["peaks"], run["hits"], run["misses"], run["false_alarm_days"], run["curtail_days"],
            run["hours_curtailed"]) == (4, 4, 0, 1, 5, 13)
    assert (run["charges_avoided"], run["curtail_cost"], run["net_dollars"], run["lost_savings"]) == (
        60000.0, 2600.0, 57400.0, 0.0)
    assert (run["net_at_100"], run["net_at_400"]) == (58700.0, 54800.0)
    pf = _get(card, "2024 summer", "perfect_foresight")  # three 17:00 peaks (16-18) and one 17:30 (17-18)
    assert (pf["hits"], pf["hours_curtailed"], pf["curtail_cost"], pf["net_dollars"]) == (4, 7, 1400.0, 58600.0)
    assert (pf["net_at_100"], pf["net_at_400"]) == (59300.0, 57200.0)
    nothing = _get(card, "2024 summer", "do_nothing")
    assert (nothing["hits"], nothing["net_dollars"], nothing["lost_savings"]) == (0, 0.0, 60000.0)
    regret = _get(card, "2024 summer", "regret")
    assert (regret["net_dollars"], regret["net_at_100"], regret["net_at_400"]) == (1200.0, 600.0, 2400.0)
    assert pd.isna(regret["hits"]) and pd.isna(regret["lost_savings"])
    assert run["period_days_complete"] and incomplete_warnings(card) == []


def test_unscored_and_unsupplied_peaks_are_missed_and_lost_but_cost_nothing(cfg):
    rows = [r for r in _season(2024, [unscored(peak(2024, 6))]) if r["day"] != peak(2024, 7)]
    card = _card(rows, cfg=cfg)
    run = _get(card, "2024 summer", "run")
    assert (run["hits"], run["misses"], run["peaks_unscored"], run["peaks_not_supplied"]) == (2, 2, 1, 1)
    assert (run["charges_avoided"], run["curtail_cost"], run["net_dollars"], run["lost_savings"]) == (
        30000.0, 800.0, 29200.0, 30000.0)
    assert not run["period_days_complete"]
    warnings = incomplete_warnings(card)
    assert len(warnings) == 2 and warnings[0].startswith("2024 summer:") and warnings[1].startswith("total:")
    assert "1 official peak(s) not supplied" in warnings[0]


def test_sensitivity_changes_only_the_cost(cfg):
    rows = _season(2024, [curtail(date(2024, 7, 2), (13, 19)), curtail(peak(2024, 8), (12, 14))])
    base = _card(rows, cfg=cfg)
    keep = ["peaks", "hits", "misses", "false_alarm_days", "curtail_days", "hours_curtailed", "charges_avoided",
            "lost_savings"]
    for alt in SENS:
        c = alt["curtail_cost_per_mwh"]
        other = _card(rows, facility=alt, sensitivity=[FAC], cfg=cfg)
        for row in ("run", "do_nothing", "perfect_foresight"):
            a, b = _get(base, "2024 summer", row), _get(other, "2024 summer", row)
            assert [a[k] for k in keep] == [b[k] for k in keep], row
            assert b["curtail_cost"] == a["curtail_cost"] * c / 200
            assert b["net_dollars"] == a[f"net_at_{c:g}"] == a["charges_avoided"] - b["curtail_cost"]


def test_a_sensitivity_facility_may_differ_only_in_its_cost(cfg):
    with pytest.raises(ValueError, match="charges_at_stake_per_peak_usd"):
        _card(_season(2024), sensitivity=[{**FAC, "charges_at_stake_per_peak_usd": 1.0}], cfg=cfg)


def test_labels_must_match_the_convention_passed_in(cfg):
    rows = _season(2024, [_row(peak(2024, 6), "curtail", (16, 17))])  # a hit under "end" only
    _card(rows, cfg=cfg)
    with pytest.raises(ValueError, match="'start' reading"):
        _card(rows, convention="start", cfg=cfg)


def test_the_total_sums_the_summers_and_regret_is_perfect_minus_run(cfg):
    rows = _season(2023, [curtail(date(2023, 6, 1), (15, 19))]) + _season(2024, [no_action(peak(2024, 9))])
    card = _card(rows, years=(2023, 2024), cfg=cfg)
    summed = ["peaks", "hits", "misses", "false_alarm_days", "curtail_days", "hours_curtailed",
              "charges_avoided", "curtail_cost", "net_dollars", "lost_savings", "net_at_100", "net_at_400"]
    for row in ("run", "do_nothing", "perfect_foresight"):
        total, a, b = (_get(card, p, row) for p in ("total", "2023 summer", "2024 summer"))
        for k in summed:
            assert total[k] == a[k] + b[k], (row, k)
    for period in ("2023 summer", "2024 summer", "total"):
        run, pf, regret = (_get(card, period, r) for r in ("run", "perfect_foresight", "regret"))
        for k in ("net_dollars", "net_at_100", "net_at_400"):
            assert regret[k] == pf[k] - run[k], (period, k)
    # 2023: 4 hits (8 h) and a 4 h false alarm; 2024: 3 hits (6 h)
    assert _get(card, "total", "run")["net_dollars"] == (60000 - 1600 - 800) + (45000 - 1200)


def test_an_empty_table_gives_an_empty_scorecard(cfg):
    card = _card([], cfg=cfg)
    assert card.empty and list(card.columns) == scorecard_columns([100.0, 400.0])


# ---------------------------------------------------------------- per-day sums agree with summarize


def test_per_day_sums_equal_summarizes_hits_and_hours_on_synthetic_rows(cfg):
    rows = (_season(2023, [curtail(date(2023, 7, 3), (14, 19)), capped(peak(2023, 8)), curtail(peak(2023, 9), (12, 14))])
            + _season(2024, [unscored(peak(2024, 6)), _notice_blocked(peak(2024, 7))]))
    df = _df(rows)
    dollars = day_dollars(df, FAC)
    totals = summarize(df, _fourcp((2023, 2024)), cfg).set_index("period")
    for year in (2023, 2024):
        d = dollars[[r["day"].year == year for r in rows]]
        assert int((d["charges_avoided"] > 0).sum()) == totals.loc[f"{year} summer", "hits"]
        assert d["curtail_cost"].sum() == totals.loc[f"{year} summer", "hours_curtailed"] * 200


def test_the_committed_baseline_scorecard_numbers_do_not_change():
    """The committed backtest.csv, rescored without any replay: every column the
    committed scorecard.csv has is unchanged, and the new one is 0 (A has no
    convention-sensitive day)."""
    bt = pd.read_csv(BASELINE / "backtest.csv")
    assert not bt["convention_sensitive"].any()
    bt["day"] = pd.to_datetime(bt["day"]).dt.date
    card = scorecard(bt, load_4cp(), SenseConfig(), "end", FAC, SENS)
    committed = pd.read_csv(BASELINE / "scorecard.csv")
    fresh = pd.read_csv(io.BytesIO(card.to_csv(index=False).encode()))
    pd.testing.assert_frame_equal(fresh[list(committed.columns)], committed)
    assert (card.loc[card["row"] != "regret", "hits_convention_sensitive"] == 0).all()


def test_the_committed_baseline_rows_give_the_hand_checked_dollars():
    bt = pd.read_csv(BASELINE / "backtest.csv")
    totals = pd.read_csv(BASELINE / "totals.csv").set_index("period")
    year = bt["day"].str[:4].astype(int)
    expected = {2023: (0, 50, -10000.0, -5000.0, -20000.0), 2024: (1, 43, 6400.0, 10700.0, -2200.0)}
    for y, (hits, hours, net, net100, net400) in expected.items():
        rows = bt[year == y]
        d = day_dollars(rows, FAC)
        assert int((d["charges_avoided"] > 0).sum()) == hits == totals.loc[f"{y} summer", "hits"]
        assert d["curtail_cost"].sum() / 200 == hours == totals.loc[f"{y} summer", "hours_curtailed"]
        assert d["net_dollars"].sum() == net
        assert day_dollars(rows, SENS[0])["net_dollars"].sum() == net100
        assert day_dollars(rows, SENS[1])["net_dollars"].sum() == net400
