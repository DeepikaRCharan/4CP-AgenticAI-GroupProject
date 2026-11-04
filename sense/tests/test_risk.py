"""The baseline risk score: transparent, bounded, and checked on a real 4CP day."""

import math
from dataclasses import replace
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from schemas import RiskRecord
from sense.config import CT, SenseConfig
from sense.risk import NotCalibratedError, NotScorableError, calibrate_forecast_error, score
from sense.snapshot import build_snapshot

FIXTURES = Path(__file__).parent / "fixtures"
REAL_4CP_DAY = FIXTURES / "real_ercot_2025-07"  # captured from the July 2025 pull


def _phi(z):
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def test_score_matches_the_published_formula(july, cfg):
    snap = build_snapshot(pd.Timestamp("2025-07-15 07:00", tz=CT), july, cfg)
    result = score(snap, cfg)
    F = max(r.forecast_load_mw for r in snap.forecast_today)
    M = snap.month_to_date_peak_mw
    assert result.record.peak_probability == pytest.approx(_phi((F - M) / cfg.forecast_error_sd_mw))
    assert result.method == "normal-forecast-error"


def test_record_is_a_valid_hand_off(july, cfg):
    result = score(build_snapshot(pd.Timestamp("2025-07-15 07:00", tz=CT), july, cfg), cfg)
    RiskRecord.model_validate(result.record.model_dump())
    assert len(result.record.top_drivers) == 3
    w = result.record.likely_window
    assert 7 <= w.start_hour < w.end_hour <= 19
    assert w.start_hour <= result.features["forecast_peak_hour"] < w.end_hour
    assert all(isinstance(r, str) and r for r in result.reasons)


def test_probability_rises_with_the_forecast_margin(july, cfg):
    snap = build_snapshot(pd.Timestamp("2025-07-15 07:00", tz=CT), july, cfg)
    probs = []
    for shift in (-5_000, -1_000, 0, 1_000, 5_000):
        rows = [r.model_copy(update={"forecast_load_mw": r.forecast_load_mw + shift}) for r in snap.forecast_today]
        probs.append(score(snap.model_copy(update={"forecast_today": rows}), cfg).record.peak_probability)
    assert probs == sorted(probs) and 0 <= probs[0] < 0.01 and probs[-1] > 0.99


def test_baseline_rule_is_forecast_vs_month_peak(july, cfg):
    snap = build_snapshot(pd.Timestamp("2025-07-15 07:00", tz=CT), july, cfg)
    M = snap.month_to_date_peak_mw
    gap = max(r.forecast_load_mw for r in snap.forecast_today) - M

    def alert(shift, margin=0.0):
        rows = [r.model_copy(update={"forecast_load_mw": r.forecast_load_mw + shift}) for r in snap.forecast_today]
        return score(snap.model_copy(update={"forecast_today": rows}), replace(cfg, baseline_margin_mw=margin)).record.baseline_alert

    assert alert(-gap) is True  # exactly equal fires
    assert alert(-gap - 1) is False
    assert alert(-gap - 400, margin=500) is True


def test_no_month_peak_yet_scores_one(july, cfg):
    result = score(build_snapshot(pd.Timestamp("2025-07-01 07:00", tz=CT), july, cfg), cfg)
    assert result.record.peak_probability == 1.0 and result.record.baseline_alert
    assert result.method == "no-month-peak"


def test_uncalibrated_score_refuses_to_guess(july, cfg):
    snap = build_snapshot(pd.Timestamp("2025-07-15 07:00", tz=CT), july, cfg)
    with pytest.raises(NotCalibratedError):
        score(snap, replace(cfg, forecast_error_sd_mw=None))


def test_no_forecast_is_not_scorable(july, cfg):
    snap = build_snapshot(pd.Timestamp("2025-07-15 07:00", tz=CT), july, cfg)
    with pytest.raises(NotScorableError):
        score(snap.model_copy(update={"forecast_today": []}), cfg)


def test_calibration_measures_the_synthetic_error(july, cfg):
    days = [date(2025, 7, d) for d in range(2, 16)]
    out = calibrate_forecast_error(july, days, cfg)
    # SYNTHETIC forecasts over-shoot by 10 MW per hour of lead: the 17:00 peak is
    # forecast by the 06:30 posting, 10.5 h ahead, every day.
    assert out["bias_mw"] == pytest.approx(-105.0)
    assert out["sd_mw"] == pytest.approx(0.0, abs=1e-6)
    assert out["n_days"] == len(days)


@pytest.mark.skipif(not REAL_4CP_DAY.exists(), reason="real July 2025 fixture not captured yet (needs the ERCOT pull)")
def test_score_on_a_known_4cp_day():
    """ERCOT's July 2025 4CP was 2025-07-30 at 17:00 (sense/reference). Score that
    morning with only what was public at 07:00 and compare with the result recorded
    when the fixture was captured. Whether the baseline caught the peak is a finding
    for the evaluation, not something this test assumes."""
    import json

    from sense.store import SenseData

    expected = json.loads((REAL_4CP_DAY / "expected.json").read_text())
    cfg = SenseConfig(
        forecast_error_sd_mw=expected["forecast_error_sd_mw"],
        forecast_error_bias_mw=expected["forecast_error_bias_mw"],
    )
    as_of = pd.Timestamp("2025-07-30 07:00", tz=CT)
    snap = build_snapshot(as_of, SenseData.load(REAL_4CP_DAY), cfg)
    result = score(snap, cfg)

    RiskRecord.model_validate(result.record.model_dump())
    assert all(r.load_forecast_issued_at <= as_of for r in snap.forecast_today)
    assert 17 in {r.timestamp.hour for r in snap.forecast_today}
    assert result.record.peak_probability == pytest.approx(expected["peak_probability"])
    assert result.record.baseline_alert == expected["baseline_alert"]
    assert result.record.likely_window.model_dump() == expected["likely_window"]


def test_fixture_slice_reproduces_the_full_snapshot(cfg):
    """The real-data fixture keeps only the rows the 30 July 07:00 snapshot uses."""
    from sense.tests.capture_real_fixture import AS_OF, _slice
    from sense.tests.synthetic import make_data

    full = make_data(date(2025, 7, 1), 31)  # SYNTHETIC stand-in for the real pull
    small = _slice(full, cfg)
    assert build_snapshot(AS_OF, small, cfg).model_dump() == build_snapshot(AS_OF, full, cfg).model_dump()
    assert len(small.load_forecast) < len(full.load_forecast) / 20
