"""Step 6: leave-one-summer-out calibration, an opt-in. All data SYNTHETIC: two
short summers (July 2023 and July 2024) whose actual load is bumped by a
different amount each day, so the forecast error varies and the two summers'
calibrations differ."""

from dataclasses import fields, replace
from datetime import date

import pandas as pd
import pytest

import learn.backtest
import learn.calibration
from learn.backtest import BACKTEST_COLUMNS, CALIBRATION_NOTE, LIMITATIONS, replay_day, run_backtest
from learn.calibration import Calibration, leave_one_summer_out_calibrations
from sense.config import CT, SenseConfig
from sense.risk import score
from sense.snapshot import build_snapshot
from sense.store import SenseData
from sense.tests.synthetic import make_data

DAY_2023, DAY_2024 = date(2023, 7, 6), date(2024, 7, 6)


def _bumped(start: date, days: int, step: int, mod: int) -> SenseData:
    d = make_data(start, days)
    bump = d.actual_load["interval_start"].dt.day * step % mod
    return replace(d, actual_load=d.actual_load.assign(actual_load_mw=d.actual_load["actual_load_mw"] + bump))


def _concat(*parts: SenseData) -> SenseData:
    out = {}
    for f in fields(SenseData):
        frames = [getattr(p, f.name) for p in parts if getattr(p, f.name) is not None]
        out[f.name] = pd.concat(frames, ignore_index=True) if frames else None
    return SenseData(**out)


def _fourcp(years=(2023, 2024)) -> pd.DataFrame:
    """SYNTHETIC official 4CP table in load_4cp()'s shape: July 10, 17:00, each year."""
    n = len(years)
    return pd.DataFrame(
        {
            "year": list(years),
            "month": [7] * n,
            "interval_time_published": [pd.Timestamp(f"{y}-07-10 17:00", tz=CT) for y in years],
            "interval_convention": ["unconfirmed (start or end of interval)"] * n,
            "demand_mw": [80_000.0] * n,
            "source_doc_id": ["synthetic"] * n,
            "source_published_at": ["2025-11-24T08:38:19-06:00"] * n,
        }
    )


def _cal(summer: int, sd: float = 1_000.0) -> Calibration:
    """SYNTHETIC precomputed calibration measured on July of ``summer``."""
    return Calibration(
        sd_mw=sd, bias_mw=0.0, n_days=10, summers=(summer,),
        first_day=date(summer, 7, 1), last_day=date(summer, 7, 10),
    )


@pytest.fixture(scope="module")
def data() -> SenseData:
    return _concat(_bumped(date(2023, 7, 1), 12, 137, 900), _bumped(date(2024, 7, 1), 12, 251, 700))


@pytest.fixture(scope="module")
def cals(data) -> dict:
    return leave_one_summer_out_calibrations(data, SenseConfig())


@pytest.fixture
def cfg(tmp_path) -> SenseConfig:
    return SenseConfig(data_dir=tmp_path / "data", forecast_error_sd_mw=1_500.0)


def _p(day: date, data: SenseData, cfg: SenseConfig) -> float:
    snap = build_snapshot(pd.Timestamp(day.year, day.month, day.day, 7).tz_localize(CT), data, cfg)
    return score(snap, cfg).record.peak_probability


def _with(cfg: SenseConfig, cal: Calibration) -> SenseConfig:
    return replace(cfg, forecast_error_sd_mw=cal.sd_mw, forecast_error_bias_mw=cal.bias_mw)


# ---------------------------------------------------------------- default (config) path


def test_default_scores_with_cfg_and_is_labelled_config(data, cfg):
    days = [date(2024, 7, d) for d in (4, 6, 9)]
    default = run_backtest(data, _fourcp(), days, cfg)
    explicit = run_backtest(data, _fourcp(), days, cfg, calibrations=None)
    pd.testing.assert_frame_equal(default, explicit)
    for day, (_, row) in zip(days, default.iterrows()):
        assert row["peak_probability"] == _p(day, data, cfg)  # exactly what score(snap, cfg) gives
        assert row["calibration_kind"] == "config"
        assert pd.isna(row["calibration_year"])
        assert "unknown" in row["calibration_source"]
        assert "not a forward-time evaluation" in row["calibration_source"]


def test_legacy_cfg_with_the_june_2025_numbers_is_labelled_not_rejected(data, tmp_path):
    june = SenseConfig(data_dir=tmp_path / "data", forecast_error_sd_mw=2471.0, forecast_error_bias_mw=-496.0)
    row = run_backtest(data, _fourcp(), [DAY_2024], june).iloc[0]
    assert row["scored"] and row["calibration_kind"] == "config"
    source = row["calibration_source"]
    assert "equal the June 2025 numbers documented in sense/README.md" in source
    assert "a value match, not verified provenance" in source
    assert "if they came from June 2025" in source
    assert "match the June 2025 calibration" not in source and "are the June 2025" not in source
    replay = replay_day(date(2025, 7, 10), make_data(date(2025, 7, 1), 12), june)  # a 2025 day is fine here
    assert replay.call.scored and replay.calibration_kind == "config"


# ---------------------------------------------------------------- leave-one-summer-out


def test_the_mapping_pairs_each_summer_with_the_other(cals):
    assert set(cals) == {2023, 2024}
    assert cals[2024].summers == (2023,) and cals[2023].summers == (2024,)
    assert cals[2024].first_day == date(2023, 7, 1) and cals[2024].last_day == date(2023, 7, 12)
    assert cals[2023].sd_mw != cals[2024].sd_mw


def test_a_2024_day_uses_2023s_calibration_and_is_forward(data, cfg, cals):
    replay = replay_day(DAY_2024, data, cfg, calibrations=cals)
    assert (replay.calibration_kind, replay.calibration_year) == ("forward", 2023)
    assert replay.calibration_source == "summer 2023 (leave-one-summer-out)"
    assert replay.peak_probability == _p(DAY_2024, data, _with(cfg, cals[2024]))
    assert replay.peak_probability != _p(DAY_2024, data, _with(cfg, cals[2023]))  # not its own summer's


def test_a_2023_day_uses_2024s_calibration_and_is_retrospective(data, cfg, cals):
    replay = replay_day(DAY_2023, data, cfg, calibrations=cals)
    assert (replay.calibration_kind, replay.calibration_year) == ("retrospective", 2024)
    assert replay.calibration_source == "summer 2024 (leave-one-summer-out)"
    assert replay.peak_probability == _p(DAY_2023, data, _with(cfg, cals[2023]))


def test_no_day_is_scored_with_its_own_summer(data, cfg, cals):
    days = [date(y, 7, d) for y in (2023, 2024) for d in (3, 6, 9)]
    df = run_backtest(data, _fourcp(), days, cfg, calibrations=cals)
    assert all(row["calibration_year"] != row["day"].year for _, row in df.iterrows())
    assert list(df["calibration_kind"]) == ["retrospective"] * 3 + ["forward"] * 3


def test_run_backtest_and_replay_day_give_the_same_risk_score(data, cfg, cals):
    row = run_backtest(data, _fourcp(), [DAY_2024], cfg, calibrations=cals).iloc[0]
    replay = replay_day(DAY_2024, data, cfg, calibrations=cals)
    assert row["peak_probability"] == replay.peak_probability
    window = replay.call.window
    assert (row["window_start"], row["window_end"]) == (
        (window.start_hour, window.end_hour) if window else (None, None)
    )


def test_calibration_is_measured_once_per_summer_and_never_on_the_path(data, cfg, monkeypatch):
    calls = []
    real = learn.calibration.calibrate_forecast_error

    def counting(data_, days, cfg_):
        calls.append(sorted({d.year for d in days}))
        return real(data_, days, cfg_)

    monkeypatch.setattr(learn.calibration, "calibrate_forecast_error", counting)
    cals = leave_one_summer_out_calibrations(data, SenseConfig())
    assert sorted(calls) == [[2023], [2024]]

    def refuse(*args, **kwargs):
        raise AssertionError("nothing on the backtest path may recalibrate")

    monkeypatch.setattr(learn.calibration, "calibrate_forecast_error", refuse)
    run_backtest(data, _fourcp(), [DAY_2023, DAY_2024], cfg, calibrations=cals)
    replay_day(DAY_2024, data, cfg, calibrations=cals)


def test_the_new_columns_are_last_in_the_output(data, cfg, cals):
    assert BACKTEST_COLUMNS[-3:] == ["calibration_kind", "calibration_year", "calibration_source"]
    df = run_backtest(data, _fourcp(), [DAY_2024], cfg, calibrations=cals)
    assert list(df.columns) == BACKTEST_COLUMNS


# ---------------------------------------------------------------- the 2025 holdout and provenance


def test_historical_data_with_a_2025_row_is_rejected(data):
    with pytest.raises(ValueError, match="2025 or later"):
        leave_one_summer_out_calibrations(_concat(data, make_data(date(2025, 7, 1), 2)), SenseConfig())


def test_a_2025_summer_is_rejected_as_a_calibration_input(data):
    with pytest.raises(ValueError, match="holdout"):
        leave_one_summer_out_calibrations(data, SenseConfig(), summers=(2024, 2025))


def test_a_precomputed_calibration_from_2025_is_rejected(data, cfg):
    with pytest.raises(ValueError, match="includes 2025 or later"):
        run_backtest(data, _fourcp(), [DAY_2024], cfg, calibrations={2024: _cal(2025)})


@pytest.mark.parametrize(
    "bad",
    [{"sd_mw": 1_000.0, "bias_mw": 0.0, "summers": [2023]}, 1_000.0, None],
    ids=["plain_dict", "number", "none"],
)
def test_a_calibration_without_provenance_is_rejected(data, cfg, bad):
    with pytest.raises(ValueError, match="no provenance"):
        run_backtest(data, _fourcp(), [DAY_2024], cfg, calibrations={2024: bad})


def test_a_calibration_from_the_days_own_summer_is_rejected(data, cfg):
    with pytest.raises(ValueError, match="includes summer 2024 itself"):
        replay_day(DAY_2024, data, cfg, calibrations={2024: _cal(2024)})


def test_a_2025_day_with_a_mapping_is_refused_before_any_replay(cfg, cals, monkeypatch):
    def no_replay(*args, **kwargs):
        raise AssertionError("no replay may run")

    monkeypatch.setattr(learn.backtest, "replay_day", no_replay)
    july_2025 = make_data(date(2025, 7, 1), 12)
    with pytest.raises(ValueError, match="separate, one-time step"):
        run_backtest(july_2025, _fourcp((2025,)), [date(2025, 7, 6)], cfg, calibrations=cals)


def test_a_mapping_without_the_days_summer_is_refused(data, cfg, cals):
    with pytest.raises(ValueError, match="no entry for summer 2024"):
        run_backtest(data, _fourcp(), [DAY_2024], cfg, calibrations={2023: cals[2023]})


@pytest.mark.parametrize(
    "kwargs, match",
    [
        ({"sd_mw": 0.0}, "sd_mw > 0"),
        ({"n_days": 1}, "two measured days"),
        ({"summers": ()}, "non-empty"),
        ({"first_day": date(2023, 7, 11)}, "after last_day"),
        ({"last_day": date(2024, 7, 10)}, "listed summers"),
    ],
)
def test_an_inconsistent_calibration_is_refused(kwargs, match):
    base = {
        "sd_mw": 1_000.0, "bias_mw": 0.0, "n_days": 10, "summers": (2023,),
        "first_day": date(2023, 7, 1), "last_day": date(2023, 7, 10),
    }
    with pytest.raises(ValueError, match=match):
        Calibration(**{**base, **kwargs})


def test_a_calibration_reads_like_a_mapping_for_pr_11():
    cal = _cal(2023)
    assert cal["sd_mw"] == 1_000.0 and cal["bias_mw"] == 0.0 and cal["summers"] == (2023,)


def test_the_calibration_limitation_is_stated():
    assert CALIBRATION_NOTE in LIMITATIONS
    for phrase in (
        "June 2025",
        "a value match, not verified provenance",
        "if they came from June 2025 they are later than every 2023-2024 day",
        "not forward-time evaluations",
        "retrospective check",
        "replay toolbox's tests",
    ):
        assert phrase in CALIBRATION_NOTE
    assert "the only real calibration on record is June 2025" not in CALIBRATION_NOTE
    assert "PR #" not in CALIBRATION_NOTE and "cannot be written" not in CALIBRATION_NOTE
