"""Baseline B (no action on day 1) and the A/B comparison. SYNTHETIC data, except
the slow test, which reruns Baseline A on data/backtest."""

import os
from datetime import date

import pandas as pd
import pytest

import learn.run
from learn.backtest import BACKTEST_COLUMNS, baseline_b_policy, baseline_policy, replay_day, run_backtest, skip_day_one
from learn.compare import compare_runs, main as compare_main, write_comparison
from learn.run import DEFAULT_OUT, DEFAULT_OUT_B, OUTPUT_FILES, day1_choice, run_full_backtest
from learn.tests.test_backtest import CURTAIL, _cfg, _force, _fourcp, _without_forecast, july  # noqa: F401
from learn.tests.test_run import DAYS, _fourcp_season, cases_file, cals, cfg, data  # noqa: F401
from sense.config import REPO_ROOT

JULY = [date(2025, 7, d) for d in range(1, 6)]


# ---------------------------------------------------------------- the policy


def test_day_1_is_no_action_with_the_reason(tmp_path, july):
    row = run_backtest(july, _fourcp(), JULY, _cfg(tmp_path), policy=baseline_b_policy).iloc[0]
    assert row["decision"] == "no_action" and pd.isna(row["window_start"])
    assert row["reason"].startswith("day 1 skipped (Baseline B): no month-to-date peak yet, so p = 1.0 by rule")
    assert row["peak_probability"] == 1.0 and row["baseline_alert"]  # the score is kept; only the call changes


def test_every_other_day_gets_the_baseline_call_and_no_score_changes(tmp_path, july):
    cfg = _cfg(tmp_path)
    for day in JULY[1:]:
        result = replay_day(day, july, cfg).result
        for used in (0, 3):
            assert baseline_b_policy(result, None, used) == baseline_policy(result, None, used)
    a = run_backtest(july, _fourcp(), JULY, cfg)
    b = run_backtest(july, _fourcp(), JULY, cfg, policy=baseline_b_policy)
    assert a.iloc[0]["decision"] == "curtail"  # Baseline A curtails on day 1
    scores = ["as_of", "peak_probability", "baseline_alert", "forecast_peak_mw", "month_to_date_peak_mw", "calibration_source"]
    pd.testing.assert_frame_equal(a[scores], b[scores])  # only the calls change, never the scan
    # the cap day day 1 no longer uses goes to the next alerting day (4 July here)
    assert a.iloc[3]["cap_applied"] and not b.iloc[3]["cap_applied"] and b.iloc[3]["decision"] == "curtail"


def test_day_1_uses_no_cap_day_under_skip(tmp_path, july):
    a = run_backtest(july, _fourcp(), JULY, _cfg(tmp_path), policy=_force(*CURTAIL))
    b = run_backtest(july, _fourcp(), JULY, _cfg(tmp_path), policy=skip_day_one(_force(*CURTAIL)))
    assert list(a["decision"]) == ["curtail", "curtail", "curtail", "stand_by", "stand_by"]
    assert list(b["decision"]) == ["no_action", "curtail", "curtail", "curtail", "stand_by"]
    assert list(b["events_used_before"]) == [0, 0, 1, 2, 3]
    assert list(b["cap_applied"]) == [False, False, False, False, True]
    assert not b["notice_applied"].any()


def test_an_unscored_day_1_stays_unscored(tmp_path, july):
    gap = _without_forecast(july, JULY[0])
    row = run_backtest(gap, _fourcp(), JULY[:1], _cfg(tmp_path), policy=baseline_b_policy).iloc[0]
    assert not row["scored"] and row["reason"].startswith("NotScorableError")


def test_the_policy_name_is_what_run_json_records():
    assert baseline_b_policy.__name__ == "baseline_policy_skip_day1"


# ---------------------------------------------------------------- the command line


def test_day1_defaults_to_baseline_a_and_its_folder():
    assert day1_choice("run", None) == (baseline_policy, str(DEFAULT_OUT))
    assert day1_choice("skip", None) == (baseline_b_policy, str(DEFAULT_OUT_B))
    assert DEFAULT_OUT_B == REPO_ROOT / "learn" / "runs" / "baseline-b-2023-2024"
    assert day1_choice("skip", "elsewhere") == (baseline_b_policy, "elsewhere")


def test_main_passes_the_chosen_policy_and_folder(monkeypatch, tmp_path, capsys):
    seen = {}

    def stop(out, overwrite):
        seen["out"] = out
        raise learn.run.RunRefused("SYNTHETIC stop after preflight")

    monkeypatch.setattr(learn.run, "preflight", stop)
    assert learn.run.main(["--day1", "skip"]) == 2
    assert seen["out"] == str(DEFAULT_OUT_B)
    assert learn.run.main([]) == 2
    assert seen["out"] == str(DEFAULT_OUT)


# ---------------------------------------------------------------- the A/B comparison


@pytest.fixture
def ab(data, cals, cfg, cases_file, tmp_path):  # noqa: F811
    def go(name, policy):
        return run_full_backtest(data, _fourcp_season(), DAYS, cfg, cals, tmp_path / name, policy=policy,
                                 eval_cases_path=cases_file, log=lambda s: None).out_dir
    return go("a", baseline_policy), go("b", baseline_b_policy)


def test_the_comparison_shows_every_peak_and_both_runs_side_by_side(ab, tmp_path):
    a, b = ab
    peaks, table = write_comparison(a, b, tmp_path / "ab")
    assert sorted(p.name for p in (tmp_path / "ab").iterdir()) == ["ab_comparison.csv", "ab_peaks.csv"]
    assert list(peaks["day"]) == ["2023-07-10", "2024-07-10"]  # the synthetic peaks inside 1-12 July
    assert {"A_decision", "A_label", "B_decision", "B_label", "B_reason"} <= set(peaks.columns)
    assert list(table["period"]) == ["2023-07", "2024-07", "2023 summer", "2024 summer", "total"]
    total = table.set_index("period").loc["total"]
    for k in ("curtail_days", "capped_days", "false_alarm_days", "hits", "hits_convention_sensitive",
              "net_dollars", "net_at_100", "net_at_400"):
        assert f"A_{k}" in table.columns and f"B_{k}" in table.columns
    assert total["cap_days_saved"] == total["A_curtail_days"] - total["B_curtail_days"]
    bt_b = pd.read_csv(b / "backtest.csv")
    assert (bt_b.loc[bt_b["day"].str.endswith("-01"), "decision"] == "no_action").all()


def test_the_comparison_agrees_with_each_runs_scorecard(ab):
    a, b = ab
    _, table = compare_runs(a, b)
    for run, folder in (("A", a), ("B", b)):
        card = pd.read_csv(folder / "scorecard.csv")
        net = card[(card["row"] == "run") & (card["period"] == "total")]["net_dollars"].item()
        assert table.set_index("period").loc["total", f"{run}_net_dollars"] == net


def test_the_comparison_refuses_runs_that_differ_in_setup(ab, tmp_path):
    import json

    a, b = ab
    meta = json.loads((b / "run.json").read_text())
    (b / "run.json").write_text(json.dumps({**meta, "convention": "start"}))
    with pytest.raises(ValueError, match="convention"):
        compare_runs(a, b)


def test_the_comparison_refuses_an_edited_scorecard(ab):
    a, b = ab
    card = pd.read_csv(b / "scorecard.csv")
    card.loc[(card["row"] == "run") & (card["period"] == "total"), "net_dollars"] += 1
    card.to_csv(b / "scorecard.csv", index=False)
    with pytest.raises(ValueError, match="scorecard.csv"):
        compare_runs(a, b)


def test_the_comparison_refuses_a_scorecard_without_the_convention_sensitive_column(ab):
    a, b = ab
    card = pd.read_csv(b / "scorecard.csv").drop(columns="hits_convention_sensitive")
    card.to_csv(b / "scorecard.csv", index=False)
    with pytest.raises(ValueError, match="lacks hits_convention_sensitive; rerun learn.run"):
        compare_runs(a, b)


def test_the_comparison_never_writes_into_a_run_folder(ab):
    a, b = ab
    assert compare_main([str(a), str(b), "--out", str(a)]) == 2


# ---------------------------------------------------------------- Baseline A unchanged (slow)


@pytest.mark.skipif(os.environ.get("RUN_SLOW_TESTS") != "1", reason="real-data rerun of Baseline A; set RUN_SLOW_TESTS=1")
def test_the_default_run_is_byte_identical_to_the_committed_baseline(tmp_path):
    """Baseline A, the default, rerun on data/backtest: all six CSVs byte-identical."""
    from learn.calibration import leave_one_summer_out_calibrations
    from learn.run import season_days
    from sense.config import SenseConfig
    from sense.fourcp import load_4cp
    from sense.store import SenseData

    policy, _ = day1_choice("run", None)
    cfg = SenseConfig()
    data = SenseData.load(REPO_ROOT / "data" / "backtest")
    res = run_full_backtest(data, load_4cp(), season_days([2023, 2024], cfg), cfg,
                            leave_one_summer_out_calibrations(data, cfg), tmp_path / "a", policy=policy,
                            log=lambda s: None)
    committed = REPO_ROOT / "learn" / "runs" / "baseline-2023-2024"
    for name in OUTPUT_FILES:
        assert (res.out_dir / name).read_bytes() == (committed / name).read_bytes(), name
    assert list(pd.read_csv(res.out_dir / "backtest.csv").columns) == BACKTEST_COLUMNS
