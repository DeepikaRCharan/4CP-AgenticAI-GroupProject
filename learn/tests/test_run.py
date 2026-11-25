"""Step 8: python -m learn.run and run_full_backtest. All data SYNTHETIC: two short
summers (1-12 July 2023 and 2024); the real-data run is not part of these tests."""

import csv
import hashlib
import json
import os
from dataclasses import fields
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

import learn.run
import learn.scorecard
from decide.bench.tools import FACILITY_PATH, cost_sensitivity_facilities, load_facility
from learn.backtest import BACKTEST_COLUMNS, LIMITATIONS, run_backtest
from learn.calibration import Calibration, leave_one_summer_out_calibrations
from learn.run import (
    EVAL_COLUMNS, FALSE_ALARM_COLUMNS, KNOWN_FILES, MARKER, OUTPUT_FILES, PEAK_COLUMNS, PEAK_STATUSES,
    RunFolder, RunRefused, SwapError, eval_cases, main, peak_outcomes, run_full_backtest, terminal_report,
)
from learn.tests.test_calibration import _bumped, _concat
from learn.tests.test_totals import _df, _row, capped, curtail, hit, no_action, unscored
from learn.tests.test_totals import _fourcp as _fourcp_totals
from learn.scorecard import FACILITY_FIELDS, SCORECARD_ROWS, scorecard_columns
from learn.totals import summarize
from sense.config import CT, REPO_ROOT, SenseConfig
from sense.store import SenseData, dataset_path, save_frame
from sense.tests.synthetic import make_data

DAYS = [date(y, 7, d) for y in (2023, 2024) for d in range(1, 13)]
PEAK_2023, PEAK_2024 = date(2023, 7, 10), date(2024, 7, 10)


def _fourcp_season(years=(2023, 2024)) -> pd.DataFrame:
    """SYNTHETIC official 4CP table for every season month (summarize needs all four);
    July's peak is 10 July 17:00, inside the synthetic data."""
    rows = [(y, m, f"{y}-{m:02d}-{d:02d} 17:00") for y in years for m, d in ((6, 20), (7, 10), (8, 18), (9, 4))]
    n = len(rows)
    return pd.DataFrame({
        "year": [y for y, _, _ in rows], "month": [m for _, m, _ in rows],
        "interval_time_published": [pd.Timestamp(t, tz=CT) for _, _, t in rows],
        "interval_convention": ["unconfirmed (start or end of interval)"] * n, "demand_mw": [80_000.0] * n,
        "source_doc_id": ["synthetic"] * n, "source_published_at": ["2025-11-24T08:38:19-06:00"] * n,
    })


def _save(data: SenseData, folder: Path) -> Path:
    for f in fields(SenseData):
        df = getattr(data, f.name)
        if df is not None:
            save_frame(df, dataset_path(folder, f.name, pd.Timestamp("2023-07-01", tz=CT), pd.Timestamp("2025-07-13", tz=CT)))
    return folder


def _refuse(*args, **kwargs):
    raise AssertionError("must not be reached: the preflight should have refused first")


@pytest.fixture(scope="module")
def data() -> SenseData:
    return _concat(_bumped(date(2023, 7, 1), 12, 137, 900), _bumped(date(2024, 7, 1), 12, 251, 700))


@pytest.fixture(scope="module")
def cals(data):
    return leave_one_summer_out_calibrations(data, SenseConfig())


@pytest.fixture(scope="module")
def synthetic_folder(data, tmp_path_factory) -> Path:
    return _save(data, tmp_path_factory.mktemp("processed"))


@pytest.fixture
def cfg(tmp_path) -> SenseConfig:
    return SenseConfig(data_dir=tmp_path / "unused")


@pytest.fixture
def cases_file(tmp_path) -> Path:
    p = tmp_path / "cases.csv"
    p.write_text(
        "case_id,day,type,expected_decision,must_include_hour_end,must_include_hour_start,hour_depends_on_convention,reason\n"
        "S01,2024-07-10,peak,curtail,16,17,true,SYNTHETIC peak\n"
        "S02,2024-07-05,quiet,no_action,,,,SYNTHETIC quiet\n"
        "S03,2023-08-01,quiet,no_action,,,,SYNTHETIC day not in the run\n"
    )
    return p


def _run(data, cals, cfg, out, cases_file, **kw):
    return run_full_backtest(data, _fourcp_season(), DAYS, cfg, cals, out, eval_cases_path=cases_file, log=lambda s: None, **kw)


@pytest.fixture
def small(data, cals, cfg, cases_file):
    def go(out, **kw):
        return run_full_backtest(data, _fourcp_season(), [date(2023, 7, 9), date(2024, 7, 10)], cfg, cals, out,
                                 eval_cases_path=cases_file, log=lambda s: None, **kw)
    return go


def _files(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir())}


# ---------------------------------------------------------------- (a), (b), (f)


def test_a_all_files_are_written_with_their_columns(data, cals, cfg, tmp_path, cases_file):
    res = _run(data, cals, cfg, tmp_path / "run", cases_file)
    assert sorted(p.name for p in res.out_dir.iterdir()) == sorted((*OUTPUT_FILES, "run.json"))
    cols = lambda name: list(pd.read_csv(res.out_dir / name).columns)  # noqa: E731
    assert cols("backtest.csv") == BACKTEST_COLUMNS
    assert cols("peak_outcomes.csv") == PEAK_COLUMNS
    assert cols("false_alarms.csv") == FALSE_ALARM_COLUMNS
    assert cols("eval_cases.csv") == EVAL_COLUMNS
    assert cols("totals.csv")[:2] == ["level", "period"]
    assert res.install_state == "installed"


def test_b_run_json_has_provenance_and_limitations_and_no_secrets(data, cals, cfg, tmp_path, cases_file):
    res = _run(data, cals, cfg, tmp_path / "run", cases_file)
    meta = json.loads((res.out_dir / "run.json").read_text())
    assert meta["kind"] == "learn-backtest-run" and meta["schema"] == 1 and meta["status"] == "complete"
    assert meta["calibration"]["2024"]["summers"] == [2023] and meta["calibration"]["2024"]["kind"] == "forward"
    assert meta["calibration"]["2023"]["summers"] == [2024] and meta["calibration"]["2023"]["kind"] == "retrospective"
    assert meta["limitations"] == list(LIMITATIONS)
    assert meta["cost"] == "no API calls, $0"
    text = (res.out_dir / "run.json").read_text()
    for word in ("KEY", "TOKEN", "PASSWORD", "SECRET", str(Path.home())):
        assert word not in text, word
    assert set(meta["files"]) == set(OUTPUT_FILES)
    for name, sha in meta["files"].items():
        assert hashlib.sha256((res.out_dir / name).read_bytes()).hexdigest() == sha
    dollars = meta["dollars"]
    assert dollars["facility"] == {"file": "decide/bench/facility.json",
                                   "sha256": hashlib.sha256(FACILITY_PATH.read_bytes()).hexdigest()}
    facility = load_facility()
    assert dollars["assumptions"] == {k: facility[k] for k in FACILITY_FIELDS}
    assert dollars["sensitivity_cost_per_mwh"] == [f["curtail_cost_per_mwh"] for f in cost_sensitivity_facilities()] == [100.0, 400.0]
    assert dollars["rules"] in meta["limitations"]


def test_f_two_runs_give_identical_csv_files(data, cals, cfg, tmp_path, cases_file):
    a = _run(data, cals, cfg, tmp_path / "a", cases_file).out_dir
    b = _run(data, cals, cfg, tmp_path / "b", cases_file).out_dir
    for name in OUTPUT_FILES:
        assert (a / name).read_bytes() == (b / name).read_bytes(), name


def test_month_by_month_replay_equals_one_run(data, cals, cfg, tmp_path, cases_file):
    res = _run(data, cals, cfg, tmp_path / "run", cases_file)
    whole = run_backtest(data, _fourcp_season(), DAYS, cfg, calibrations=cals)
    pd.testing.assert_frame_equal(res.backtest, whole)


def test_the_scorecard_is_written_reported_and_warns_on_a_partial_season(data, cals, cfg, tmp_path, cases_file):
    res = _run(data, cals, cfg, tmp_path / "run", cases_file)
    card = pd.read_csv(res.out_dir / "scorecard.csv")
    assert list(card.columns) == scorecard_columns([100.0, 400.0])
    assert list(card["row"].drop_duplicates()) == list(SCORECARD_ROWS)
    assert list(card["period"].drop_duplicates()) == ["2023 summer", "2024 summer", "total"]
    run = card[card["row"] == "run"].set_index("period")
    summers = ["2023 summer", "2024 summer"]
    assert (run.loc[summers, "peaks"] == 4).all() and run.loc["total", "peaks"] == 8
    assert (run.loc[summers, "peaks_not_supplied"] == 3).all()
    assert run.loc["total", "net_dollars"] == run.loc["2023 summer", "net_dollars"] + run.loc["2024 summer", "net_dollars"]
    dollars = res.run_json["dollars"]
    assert dollars["complete"] is False and len(dollars["warnings"]) == 3  # both summers and the total: 1-12 July only
    assert all("not every in-season day was supplied" in w for w in dollars["warnings"])
    assert len(dollars["scorecard"]) == len(card)
    assert "DOLLARS" in res.report and "WARNING: 2023 summer" in res.report


def test_a_facility_passed_in_needs_its_sensitivity_facilities_and_is_recorded_as_passed_in(
    data, cals, cfg, tmp_path, cases_file
):
    facility = load_facility()
    with pytest.raises(RunRefused, match="sensitivity"):
        _run(data, cals, cfg, tmp_path / "a", cases_file, facility=facility)
    assert not (tmp_path / "a").exists()
    with pytest.raises(RunRefused, match="NOTICE_HOURS"):
        _run(data, cals, cfg, tmp_path / "b", cases_file, facility={**facility, "notice_hours": 3},
             sensitivity=cost_sensitivity_facilities())
    assert not (tmp_path / "b").exists()
    res = _run(data, cals, cfg, tmp_path / "c", cases_file, facility=facility, sensitivity=cost_sensitivity_facilities())
    assert res.run_json["dollars"]["facility"]["sha256"] is None
    assert "passed in" in res.run_json["dollars"]["facility"]["note"]


# ---------------------------------------------------------------- (c), (d), (e) refusals


def test_c_a_run_without_a_mapping_is_refused(data, cfg, tmp_path, cases_file):
    with pytest.raises(RunRefused, match="mapping is required"):
        _run(data, None, cfg, tmp_path / "run", cases_file)
    assert not (tmp_path / "run").exists()


def test_d_a_2025_day_is_refused(data, cals, cfg, tmp_path, cases_file):
    with pytest.raises(RunRefused, match="separate, one-time step"):
        run_full_backtest(data, _fourcp_season((2023, 2024, 2025)), [*DAYS, date(2025, 7, 1)], cfg, cals,
                          tmp_path / "run", eval_cases_path=cases_file, log=lambda s: None)


def test_e_data_with_any_2025_row_is_refused(data, cals, cfg, tmp_path, cases_file):
    with pytest.raises(RunRefused, match="holdout rows"):
        _run(_concat(data, make_data(date(2025, 7, 1), 2)), cals, cfg, tmp_path / "run", cases_file)


def test_e_the_command_line_refuses_a_data_folder_with_2025_rows(data, tmp_path, capsys):
    folder = _save(_concat(data, make_data(date(2025, 7, 1), 2)), tmp_path / "processed")
    code = main(["--data", str(folder), "--out", str(tmp_path / "run")])
    assert code == 2 and "holdout rows" in capsys.readouterr().err
    assert not (tmp_path / "run").exists()


def test_e_a_calibration_measured_outside_the_evaluated_summers_is_refused(data, cals, cfg, tmp_path, cases_file):
    outside = Calibration(sd_mw=1_000.0, bias_mw=0.0, n_days=10, summers=(2022,),
                          first_day=date(2022, 7, 1), last_day=date(2022, 7, 10))
    with pytest.raises(RunRefused, match="outside the evaluated summers"):
        _run(data, {2023: cals[2023], 2024: outside}, cfg, tmp_path / "run", cases_file)


def test_e_the_provenance_check_fires_on_a_bad_run_json_entry():
    prov = {"2024": {"summers": [2023], "first_day": "2023-06-01", "last_day": "2025-06-30"}}
    with pytest.raises(RunRefused, match="outside"):
        learn.run.check_provenance(prov, [2023, 2024])


# ---------------------------------------------------------------- (g), (h) outcomes and eval cases


def test_g_each_peak_status_in_precedence_order(cfg):
    """One SYNTHETIC peak day per case (test_totals rows: peaks on 20 June, 15 July,
    18 Aug, 4 Sept 17:00 each year; real classify())."""
    rows = [
        hit(date(2024, 6, 20)),                                                    # hit
        unscored(date(2024, 7, 15)),                                               # unscored_peak
        capped(date(2024, 8, 18)),                                                 # capped, blocked 16-18 would hit
        curtail(date(2024, 9, 4), (12, 14)),                                       # curtail_wrong_window
        no_action(date(2023, 6, 20)),                                              # not_curtailed
        _row(date(2023, 7, 15), "stand_by", cap_applied=True, uncapped=(12, 14)),  # capped, would not hit
        _row(date(2023, 8, 18), "stand_by"),                                       # not_curtailed (policy's own stand_by)
        {**_row(date(2023, 9, 4), "stand_by"), "notice_applied": True,
         "notice_window_start": 16, "notice_window_end": 18},                      # notice_blocked, would hit
        curtail(date(2023, 8, 2)),                                                 # false alarm: never a peak row
    ]
    df = _df(rows)
    out = peak_outcomes(df, _fourcp_totals((2023, 2024)), cfg, "end").set_index("day")
    assert out.loc[date(2024, 6, 20), "status"] == "hit"
    assert out.loc[date(2024, 7, 15), "status"] == "unscored_peak"
    assert out.loc[date(2024, 8, 18), "status"] == "capped" and out.loc[date(2024, 8, 18), "blocked_window_would_hit"] == True  # noqa: E712
    assert out.loc[date(2023, 7, 15), "status"] == "capped" and out.loc[date(2023, 7, 15), "blocked_window_would_hit"] == False  # noqa: E712
    assert out.loc[date(2024, 9, 4), "status"] == "curtail_wrong_window"
    assert out.loc[date(2023, 6, 20), "status"] == "not_curtailed"
    assert out.loc[date(2023, 8, 18), "status"] == "not_curtailed"
    assert out.loc[date(2023, 9, 4), "status"] == "notice_blocked"
    assert out.loc[date(2023, 9, 4), "blocked_window_would_hit"] == True  # noqa: E712
    assert date(2023, 8, 2) not in out.index
    assert set(out["status"]) <= set(PEAK_STATUSES)
    totals = summarize(df, _fourcp_totals((2023, 2024)), cfg)
    peaks_supplied = int(totals.loc[totals["level"] == "summer", "peaks_supplied"].sum())
    assert len(out) == peaks_supplied == sum((out["status"] == s).sum() for s in PEAK_STATUSES)


def test_g_false_alarm_days_appear_only_in_false_alarms_csv(data, cals, cfg, tmp_path, cases_file):
    res = _run(data, cals, cfg, tmp_path / "run", cases_file)
    alarms = set(pd.read_csv(res.out_dir / "false_alarms.csv")["day"])
    peaks = set(pd.read_csv(res.out_dir / "peak_outcomes.csv")["day"])
    assert alarms and not alarms & peaks
    assert peaks == {str(PEAK_2023), str(PEAK_2024)}
    assert res.run_json["peak_outcomes"]["official_peaks_supplied"] == 2
    assert sum(res.run_json["peak_outcomes"][s] for s in PEAK_STATUSES) == 2


def test_h_eval_case_agreement_accepts_stand_by_on_no_action(cases_file):
    df = _df([curtail(date(2024, 7, 10)), _row(date(2024, 7, 5), "stand_by")])
    out = eval_cases(df, cases_file).set_index("case_id")
    assert out.loc["S01", "agree"] == True and out.loc["S01", "window_ok"] == True  # noqa: E712
    assert out.loc["S02", "agree"] == True and "stand_by accepted" in out.loc["S02", "note"]  # noqa: E712
    assert out.loc["S02", "window_ok"] is None
    assert out.loc["S03", "agree"] is None and out.loc["S03", "note"] == "day not in this run"
    df2 = _df([no_action(date(2024, 7, 10)), curtail(date(2024, 7, 5))])
    out2 = eval_cases(df2, cases_file).set_index("case_id")
    assert out2.loc["S01", "agree"] == False and out2.loc["S02", "agree"] == False  # noqa: E712


@pytest.mark.parametrize(
    "case_id, window, agree",
    [
        ("P1", (12, 14), False),  # misses the required hour
        ("P1", (16, 18), True),   # covers 16 and 17 (convention-dependent: both needed)
        ("P1", (16, 17), False),  # covers 16 only: a convention-dependent case needs both hours
        ("P2", (16, 18), True),   # not convention-dependent: hour 17 only
    ],
)
def test_h_a_curtail_case_agrees_only_if_its_window_covers_the_required_hours(tmp_path, case_id, window, agree):
    cases = tmp_path / "cases.csv"
    cases.write_text(
        "case_id,day,type,expected_decision,must_include_hour_end,must_include_hour_start,hour_depends_on_convention,reason\n"
        "P1,2024-07-15,peak,curtail,16,17,true,SYNTHETIC convention-dependent\n"
        "P2,2024-07-16,peak,curtail,17,17,false,SYNTHETIC one hour\n"
    )
    day = date(2024, 7, 15) if case_id == "P1" else date(2024, 7, 16)
    out = eval_cases(_df([curtail(day, window)]), cases).set_index("case_id")
    assert out.loc[case_id, "agree"] == agree
    assert out.loc[case_id, "window_ok"] == agree
    assert out.loc[case_id, "required_hours"] == ("16, 17" if case_id == "P1" else "17")


def test_h_a_stand_by_row_carrying_a_window_has_window_ok_false(tmp_path):
    """A blocked or downgraded call may keep its window; it still does not cover the
    peak. window_ok and agree are False, the same as grade_call."""
    from decide.bench.grading import grade_call

    cases = tmp_path / "cases.csv"
    cases.write_text(
        "case_id,day,type,expected_decision,must_include_hour_end,must_include_hour_start,hour_depends_on_convention,reason\n"
        "P1,2024-07-15,peak,curtail,16,17,true,SYNTHETIC convention-dependent\n"
    )
    case = next(csv.DictReader(cases.open()))
    for decision in ("stand_by", "no_action"):
        out = eval_cases(_df([_row(date(2024, 7, 15), decision, (16, 18))]), cases).set_index("case_id")
        assert out.loc["P1", "window_start"] == 16 and out.loc["P1", "window_end"] == 18
        assert out.loc["P1", "window_ok"] == False and out.loc["P1", "agree"] == False  # noqa: E712
        g = grade_call({"decision": decision, "window": {"start_hour": 16, "end_hour": 18}, "confidence": 0.5,
                        "dollars_at_stake": 0.0, "evidence": []}, case)
        assert (g["window_ok"], g["agrees"]) == (out.loc["P1", "window_ok"], out.loc["P1", "agree"])


def _m3(monkeypatch):
    """Mutation M3 from docs/incident_log.md: each missed peak also subtracts the stake
    from net_dollars, leaving charges avoided and curtailment cost unchanged."""
    real = learn.scorecard.day_dollars

    def mutated(rows, facility):
        out = real(rows, facility)
        miss = (out["label"] == "miss").to_numpy()
        out.loc[miss, "net_dollars"] = out.loc[miss, "net_dollars"] - float(facility["charges_at_stake_per_peak_usd"])
        return out

    monkeypatch.setattr(learn.scorecard, "day_dollars", mutated)


def test_the_scorecard_refuses_a_net_that_is_not_avoided_minus_cost(data, cals, cfg, tmp_path, cases_file, monkeypatch):
    res = _run(data, cals, cfg, tmp_path / "clean", cases_file)
    assert (res.backtest["label"] == "miss").any()  # the mutation has a row to act on
    _m3(monkeypatch)
    with pytest.raises(ValueError, match=r"run at \$200/MWh: .* has net_dollars .* minus curtailment cost"):
        _run(data, cals, cfg, tmp_path / "m3", cases_file)


def test_the_net_check_covers_perfect_foresight_too(data, cals, cfg, tmp_path, cases_file, monkeypatch):
    real = learn.scorecard.day_dollars

    def pf_only(rows, facility):
        out = real(rows, facility)
        if "as_of" not in rows.columns:  # perfect-foresight rows (_reference_rows) have no as_of
            out["net_dollars"] = out["net_dollars"] + 1.0
        return out

    monkeypatch.setattr(learn.scorecard, "day_dollars", pf_only)
    with pytest.raises(ValueError, match="perfect foresight at"):
        _run(data, cals, cfg, tmp_path / "pf", cases_file)


# ---------------------------------------------------------------- (i), (j) command line


def test_i_help_works():
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0


def test_i_exit_codes(tmp_path, capsys):
    assert main(["--summers", "2024", "2025", "--out", str(tmp_path / "run")]) == 2
    assert "separate, one-time step" in capsys.readouterr().err
    assert main(["--summers", "2023", "--out", str(tmp_path / "run")]) == 2


def test_i_the_command_line_succeeds_on_a_synthetic_folder(synthetic_folder, tmp_path):
    assert main(["--data", str(synthetic_folder), "--out", str(tmp_path / "run")]) == 0
    meta = json.loads((tmp_path / "run" / "run.json").read_text())
    assert meta["command"].startswith("python -m learn.run --data")
    assert meta["days"]["count"] == 244 and meta["manifest"] is None


def test_j_with_honesty_adds_the_summary(data, cals, cfg, tmp_path, cases_file):
    res = _run(data, cals, cfg, tmp_path / "run", cases_file, honesty_days=[date(2023, 7, 1), date(2024, 7, 10)])
    h = res.run_json["honesty"]
    assert h["status"].startswith("pass") and h["summary"].startswith("row unchanged on 2 of 2 days")
    assert {r["dataset"] for r in h["coverage"]} >= {"actual_load", "load_forecast"}


# ---------------------------------------------------------------- git (correction 2)


def test_git_state_excludes_the_run_folders(monkeypatch):
    calls = []

    def recorder(*args):
        calls.append(args)
        return "" if args[0] == "status" else "abc123"

    monkeypatch.setattr(learn.run, "_git_run", recorder)
    out = REPO_ROOT / "learn" / "runs" / "x"
    state = learn.run.git_state([out, learn.run._tmp_path(out), learn.run._prev_path(out)])
    status = next(a for a in calls if a[0] == "status")
    assert ":(exclude)learn/runs/x" in status and ":(exclude)learn/runs/.x.writing" in status
    assert ":(exclude)learn/runs/.x.previous" in status and "--untracked-files=all" in status
    assert state == {"commit": "abc123", "dirty": False}


def test_git_state_is_taken_before_the_temp_folder_exists(small, tmp_path, monkeypatch):
    out = tmp_path / "run"
    seen = {}

    def spy(exclude):
        seen["tmp_existed"] = learn.run._tmp_path(out).exists()
        return {"commit": "abc123", "dirty": False}

    monkeypatch.setattr(learn.run, "git_state", spy)
    res = small(out)
    assert seen["tmp_existed"] is False
    assert res.run_json["git"] == {"commit": "abc123", "dirty": False}
    real = learn.run._git_run("rev-parse", "HEAD")  # one real read-only call
    assert real is None or len(real) == 40


# ---------------------------------------------------------------- preflight (correction 3)


def test_preflight_refuses_an_existing_run_before_loading_or_calibrating(small, synthetic_folder, tmp_path, monkeypatch, capsys):
    out = tmp_path / "run"
    small(out)
    monkeypatch.setattr(learn.run, "leave_one_summer_out_calibrations", _refuse)
    monkeypatch.setattr(learn.run.SenseData, "load", classmethod(lambda cls, *a: _refuse()))
    assert main(["--data", str(synthetic_folder), "--out", str(out)]) == 2
    assert "--overwrite" in capsys.readouterr().err


@pytest.mark.parametrize("leftover", ["writing", "previous"])
def test_e_a_leftover_writing_or_previous_folder_is_refused_before_calibration(synthetic_folder, tmp_path, monkeypatch, capsys, leftover):
    out = tmp_path / "run"
    side = tmp_path / f".run.{leftover}"
    side.mkdir()
    (side / "run.json").write_text("{}")
    monkeypatch.setattr(learn.run, "leave_one_summer_out_calibrations", _refuse)
    assert main(["--data", str(synthetic_folder), "--out", str(out), "--overwrite"]) == 2
    assert f".run.{leftover}" in capsys.readouterr().err
    assert (side / "run.json").read_text() == "{}"  # never deleted


# ---------------------------------------------------------------- (k) folder safety


def test_k_an_unrelated_non_empty_folder_is_refused_even_with_overwrite(small, tmp_path):
    out = tmp_path / "notes"
    out.mkdir()
    (out / "thesis.docx").write_text("mine")
    with pytest.raises(RunRefused, match="thesis.docx"):
        small(out, overwrite=True)
    assert (out / "thesis.docx").read_text() == "mine"


def test_k_a_run_with_an_extra_file_is_refused(small, tmp_path):
    out = tmp_path / "run"
    small(out)
    (out / "notes.txt").write_text("extra")
    with pytest.raises(RunRefused, match="notes.txt"):
        small(out, overwrite=True)
    assert (out / "run.json").exists() and (out / "notes.txt").exists()


def test_k_a_symlink_output_path_is_refused(small, tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(RunRefused, match="symlink"):
        small(link)
    with pytest.raises(RunRefused, match="symlink"):
        small(link / "run")


@pytest.mark.parametrize("where", ["repo", "home", "cwd", "learn", "data", "inside_backtest"])
def test_k_protected_folders_are_refused(small, monkeypatch, tmp_path, where):
    target = {
        "repo": REPO_ROOT, "home": Path.home(), "cwd": tmp_path, "learn": REPO_ROOT / "learn",
        "data": REPO_ROOT / "data", "inside_backtest": REPO_ROOT / "data" / "backtest" / "run",
    }[where]
    if where == "cwd":
        monkeypatch.chdir(tmp_path)
    with pytest.raises(RunRefused):
        small(target)


def test_k_a_parent_of_the_repo_is_refused(small):
    with pytest.raises(RunRefused):
        small(REPO_ROOT.parent)


def test_c_a_successful_overwrite_leaves_no_previous_folder(small, tmp_path):
    out = tmp_path / "run"
    first = small(out)
    with pytest.raises(RunRefused, match="--overwrite"):
        small(out)
    second = small(out, overwrite=True)
    assert second.install_state == "installed"
    assert sorted(p.name for p in out.iterdir()) == sorted((*OUTPUT_FILES, "run.json"))
    assert json.loads((out / "run.json").read_text())["created_at"] >= first.run_json["created_at"]
    assert not (tmp_path / ".run.writing").exists() and not (tmp_path / ".run.previous").exists()


# ---------------------------------------------------------------- (l), (m), (g) compute-phase failures


def test_l_a_failed_run_leaves_a_recognized_partial_run(small, tmp_path, monkeypatch):
    out = tmp_path / "run"

    def boom(*args, **kwargs):
        raise RuntimeError("SYNTHETIC failure while summarizing")

    monkeypatch.setattr(learn.run, "summarize", boom)
    with pytest.raises(RuntimeError):
        small(out)
    names = sorted(p.name for p in out.iterdir())
    assert MARKER in names and "run.json" not in names and set(names) <= set(KNOWN_FILES)
    marker = json.loads((out / MARKER).read_text())
    assert marker["kind"] == "learn-backtest-run" and marker["error_type"] == "RuntimeError"
    assert not (tmp_path / ".run.writing").exists()
    monkeypatch.undo()
    with pytest.raises(RunRefused, match="partial run; pass --overwrite"):
        small(out)
    small(out, overwrite=True)
    assert (out / "run.json").exists() and not (out / MARKER).exists()


def test_m_the_final_folder_never_holds_a_half_written_run_json(small, tmp_path, monkeypatch):
    out = tmp_path / "run"
    real_replace = os.replace

    def fail_on_run_json(src, dst):
        if Path(dst).name == "run.json":
            raise OSError("SYNTHETIC failure while writing run.json")
        return real_replace(src, dst)

    monkeypatch.setattr(learn.run.os, "replace", fail_on_run_json)
    with pytest.raises(OSError):
        small(out)
    names = {p.name for p in out.iterdir()}
    assert "run.json" not in names and not any(n.startswith("run.json") for n in names)
    assert MARKER in names


def test_g_a_compute_failure_keeps_the_earlier_run_and_cleans_only_the_temp_folder(small, tmp_path, monkeypatch):
    out = tmp_path / "run"
    small(out)
    before = _files(out)
    monkeypatch.setattr(learn.run, "summarize", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("SYNTHETIC")))
    with pytest.raises(RuntimeError):
        small(out, overwrite=True)
    assert _files(out) == before  # every earlier file byte-identical, no marker
    assert not (tmp_path / ".run.writing").exists() and not (tmp_path / ".run.previous").exists()


# ---------------------------------------------------------------- (a)-(f) safe swap


def _spy_fail(monkeypatch):
    calls = []
    real = RunFolder.fail

    def spy(self, exc):
        calls.append(exc)
        return real(self, exc)

    monkeypatch.setattr(RunFolder, "fail", spy)
    return calls


def _flaky_rename(monkeypatch, out: Path, fail_rollback: bool):
    real = os.rename
    tmp, prev = learn.run._tmp_path(out), learn.run._prev_path(out)

    def rename(src, dst):
        if Path(src) == tmp and Path(dst) == out:
            raise OSError("SYNTHETIC final rename failure")
        if fail_rollback and Path(src) == prev and Path(dst) == out:
            raise OSError("SYNTHETIC rollback failure")
        return real(src, dst)

    monkeypatch.setattr(learn.run.os, "rename", rename)


def test_swap_a_failed_final_rename_is_rolled_back(small, tmp_path, monkeypatch):
    out = tmp_path / "run"
    small(out)
    before = _files(out)
    calls = _spy_fail(monkeypatch)
    _flaky_rename(monkeypatch, out, fail_rollback=False)
    with pytest.raises(SwapError) as exc:
        small(out, overwrite=True)
    assert exc.value.state == "restored"
    assert _files(out) == before and MARKER not in before  # run.json and every output byte-identical
    assert calls == []  # fail() was not called
    tmp = tmp_path / ".run.writing"
    assert tmp.exists() and (tmp / "run.json").exists()  # the new run kept as evidence
    assert not (tmp_path / ".run.previous").exists()


def test_swap_b_a_failed_rollback_deletes_nothing(small, tmp_path, monkeypatch):
    out = tmp_path / "run"
    small(out)
    before = _files(out)
    calls = _spy_fail(monkeypatch)
    _flaky_rename(monkeypatch, out, fail_rollback=True)
    with pytest.raises(SwapError) as exc:
        small(out, overwrite=True)
    assert exc.value.state == "rollback_failed"
    assert ".run.previous" in str(exc.value) and ".run.writing" in str(exc.value)
    assert calls == []
    prev, tmp = tmp_path / ".run.previous", tmp_path / ".run.writing"
    assert _files(prev) == before  # the earlier run, intact, in the backup
    assert (tmp / "run.json").exists()  # the new run, intact, in the temp folder


def test_swap_d_a_cleanup_failure_after_install_is_a_warning_not_a_failure(small, synthetic_folder, tmp_path, monkeypatch, capsys):
    out = tmp_path / "run"
    small(out)
    calls = _spy_fail(monkeypatch)

    def no_cleanup(prev):
        raise OSError("SYNTHETIC cleanup failure")

    monkeypatch.setattr(learn.run, "_remove_previous", no_cleanup)
    assert main(["--data", str(synthetic_folder), "--out", str(out), "--overwrite"]) == 0
    meta = json.loads((out / "run.json").read_text())
    assert meta["status"] == "complete" and meta["days"]["count"] == 244
    printed = capsys.readouterr().out
    assert "WARNING" in printed and "valid" in printed and ".run.previous" in printed
    assert calls == [] and (tmp_path / ".run.previous" / "run.json").exists()
    monkeypatch.setattr(learn.run, "leave_one_summer_out_calibrations", _refuse)
    assert main(["--data", str(synthetic_folder), "--out", str(out), "--overwrite"]) == 2
    assert ".run.previous" in capsys.readouterr().err


def test_swap_f_fail_refuses_to_touch_the_real_output_path(small, tmp_path):
    out = tmp_path / "run"
    small(out)
    before = _files(out)
    folder = RunFolder(out, overwrite=True)
    folder.tmp = folder.out  # misuse: point fail() at the real output folder
    with pytest.raises(ValueError, match="only touches the temp folder"):
        folder.fail(RuntimeError("SYNTHETIC"))
    assert _files(out) == before


def test_swap_main_returns_3_on_a_swap_error(synthetic_folder, tmp_path, monkeypatch, capsys):
    def swap_fails(*args, **kwargs):
        raise SwapError("restored", "SYNTHETIC")

    monkeypatch.setattr(learn.run, "run_full_backtest", swap_fails)
    assert main(["--data", str(synthetic_folder), "--out", str(tmp_path / "run")]) == 3
    assert "final swap failed (restored)" in capsys.readouterr().err


def test_swap_a_compute_failure_plus_a_swap_failure_keeps_the_partial_run_in_the_temp_folder(
    data, cals, cfg, tmp_path, cases_file, monkeypatch
):
    out = tmp_path / "run"
    lines = []

    def boom(*args, **kwargs):
        raise RuntimeError("SYNTHETIC failure while summarizing")

    monkeypatch.setattr(learn.run, "summarize", boom)
    _flaky_rename(monkeypatch, out, fail_rollback=False)  # no earlier run: only the final rename fails
    with pytest.raises(RuntimeError, match="SYNTHETIC failure while summarizing"):
        run_full_backtest(data, _fourcp_season(), [date(2023, 7, 9), date(2024, 7, 10)], cfg, cals, out,
                          eval_cases_path=cases_file, log=lines.append)
    tmp = tmp_path / ".run.writing"
    assert (tmp / MARKER).exists() and not (tmp / "run.json").exists()
    assert not os.path.lexists(out)
    assert any("partial run stays in" in line and ".run.writing" in line for line in lines)


# ---------------------------------------------------------------- (n) the report


def test_n_the_misses_section_lists_only_misses(cfg):
    rows = [hit(date(2024, 6, 20)), unscored(date(2024, 7, 15)), capped(date(2024, 8, 18)),
            curtail(date(2024, 9, 4), (12, 14)), curtail(date(2024, 6, 3))]
    df = _df(rows)
    fourcp = _fourcp_totals((2024,))
    peaks = peak_outcomes(df, fourcp, cfg, "end")
    report = terminal_report(summarize(df, fourcp, cfg), peaks, learn.run.false_alarms(df),
                             pd.DataFrame(columns=EVAL_COLUMNS), df)
    misses = report.split("MISSES")[1].split("EVALUATION CASES")[0]
    assert "2024-06-20" not in misses  # the hit appears only in the per-month table
    for day in ("2024-07-15", "2024-08-18", "2024-09-04"):
        assert day in misses
    assert all(s in misses for s in ("unscored_peak", "capped", "curtail_wrong_window"))
    table = report.split("MISSES")[0]
    assert "2024-06" in table and "hit" in table


def test_a_notice_blocked_peak_is_counted_reported_and_listed_as_a_miss(data, cals, cfg, tmp_path, cases_file):
    from learn.tests.test_backtest import _force

    res = run_full_backtest(data, _fourcp_season(), [PEAK_2023, PEAK_2024], cfg, cals, tmp_path / "run",
                            policy=_force("curtail", (8, 12)), eval_cases_path=cases_file, log=lambda s: None)
    peaks = res.peaks.set_index("day")
    assert set(peaks["status"]) == {"notice_blocked"}
    assert (peaks["notice_window_start"] == 8).all() and (peaks["blocked_window_would_hit"] == False).all()  # noqa: E712
    assert res.run_json["peak_outcomes"]["notice_blocked"] == 2
    assert res.run_json["notice_applied_days"] == 2 and res.run_json["cap_applied_days"] == 0
    assert sum(res.run_json["peak_outcomes"][s] for s in PEAK_STATUSES) == res.run_json["peak_outcomes"]["official_peaks_supplied"]
    misses = res.report.split("MISSES")[1].split("EVALUATION CASES")[0]
    assert "notice_blocked" in misses and "notice blocked window 8-12, which would not have hit" in misses
    assert "notice-blocked days: 2" in res.report
    assert list(pd.read_csv(res.out_dir / "peak_outcomes.csv").columns) == PEAK_COLUMNS
