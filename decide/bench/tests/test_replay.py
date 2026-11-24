"""Replay toolbox: any day, any scan hour, same guarantees as the scenario files. Offline."""

import json
import re
from dataclasses import replace
from datetime import date
from types import MappingProxyType

import pandas as pd
import pytest

from decide.bench.replay import ReplayData, combine
from learn.backtest import replay_day, run_backtest
from learn.calibration import leave_one_summer_out_calibrations
from sense.config import CT, SenseConfig
from sense.tests.synthetic import make_data

YEAR_OR_DATE = re.compile(r"\b(?:19|20)\d{2}\b|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4}")
VISIBLE = ("case_id", "scan", "risk_record", "context", "tools")


def _strings(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)
    elif isinstance(obj, str):
        yield obj


def _two_summers():
    """SYNTHETIC: 1-12 July 2024 and 1-12 July 2025. Each day's actual load is
    bumped by a different amount, so the forecast error varies and sd > 0."""
    data = combine(make_data(date(2024, 7, 1), 12), make_data(date(2025, 7, 1), 12))
    bump = data.actual_load["interval_start"].dt.day * 137 % 900
    return replace(data, actual_load=data.actual_load.assign(actual_load_mw=data.actual_load["actual_load_mw"] + bump))


def _bumped(start: date, step: int, mod: int):
    """SYNTHETIC: 12 days from ``start``, each day's actual load bumped by a different amount."""
    d = make_data(start, 12)
    bump = d.actual_load["interval_start"].dt.day * step % mod
    return replace(d, actual_load=d.actual_load.assign(actual_load_mw=d.actual_load["actual_load_mw"] + bump))


def _scored_with(cfg: SenseConfig, calib) -> SenseConfig:
    """cfg with a calibration's forecast error, the way the backtest scores a day."""
    return replace(cfg, forecast_error_sd_mw=calib["sd_mw"], forecast_error_bias_mw=calib["bias_mw"])


def _agents_view_and_backtests(tools, rec) -> tuple[dict, dict, dict]:
    """The risk record as the agents see it (scenario risk_record, get_risk_score)
    and as the backtest's RiskRecord has it, in the same rounded shape."""
    want = {
        "peak_probability": round(rec.peak_probability, 4),
        "likely_window": rec.likely_window.model_dump(),
        "top_drivers": rec.top_drivers,
        "baseline_alert": rec.baseline_alert,
    }
    tool = tools.call_data("get_risk_score", {})
    return tools.scenario["risk_record"], {k: tool[k] for k in want}, want


@pytest.fixture(scope="module")
def replay():
    return ReplayData(_two_summers())


def test_toolbox_for_any_day_and_scan_hour(replay):
    tools = replay.toolbox(date(2025, 7, 10), hour=9)
    sc = tools.scenario
    assert sc["scan"] == {"label": "D0 09:00", "current_hour": 9, "month": "July", "day_type": "weekday"}
    assert [r["hour"] for r in sc["tools"]["get_forecast"]] == [f"D0 {h:02d}:00" for h in range(9, 19)]
    assert all(int(r["load_issued"].split()[1][:2]) <= 9 for r in sc["tools"]["get_forecast"])
    assert not [s for s in _strings({k: sc[k] for k in VISIBLE}) if YEAR_OR_DATE.search(s)]
    assert json.loads(tools.call("get_month_peak", {}))["completed_days_this_month"] == 9


def test_history_includes_last_summer_with_its_published_4cp(replay):
    cands = replay.toolbox(date(2025, 7, 10)).scenario["tools"]["similar_day_candidates"]
    last_summer = [c for c in cands if int(c["day"][1:]) < -300]
    this_summer = [c for c in cands if int(c["day"][1:]) > -300]
    assert len(last_summer) == 12 and len(this_summer) == 9
    # ERCOT's July 2024 4CP was 2024-07-01, published 2024-11-25: known by July 2025.
    assert sum(c["official_4cp"] is True for c in last_summer) == 1
    assert all(c["official_4cp"] == "not published yet" for c in this_summer)


def test_a_day_is_never_calibrated_on_its_own_summer(replay):
    assert replay.calibration_for(2025)["summers"] == [2024]
    assert replay.calibration_for(2024)["summers"] == [2025]
    assert replay.toolbox(date(2025, 7, 5)).scenario["meta"]["calibration"]["summers"] == [2024]


def test_calibration_summers_keep_a_holdout_out_of_calibration():
    rd = ReplayData(_two_summers(), calibration_summers=[2024])
    assert rd.calibration_for(2025)["summers"] == [2024]
    with pytest.raises(ValueError, match="no summer other than 2024"):
        rd.calibration_for(2024)


def test_fixed_calibrations_are_used_as_given():
    # SYNTHETIC. A read-only mapping, like learn.calibration.Calibration.
    fixed = MappingProxyType({"summers": (2023,), "sd_mw": 1500.0, "bias_mw": -100.0, "n_days": 10})
    data = _two_summers()
    rd = ReplayData(data, calibrations={2025: fixed})
    tools = rd.toolbox(date(2025, 7, 5))
    assert tools.scenario["tools"]["get_risk_score"]["forecast_error_sd_mw"] == 1500.0
    # The backtest scoring the day with the same calibration gets the same record.
    rec = replay_day(date(2025, 7, 5), data, _scored_with(rd.cfg, fixed)).result.record
    scenario, tool, backtest = _agents_view_and_backtests(tools, rec)
    assert scenario == tool == backtest


def test_a_calibration_from_the_days_own_summer_is_refused():
    own = {"summers": [2024, 2025], "sd_mw": 1500.0, "bias_mw": 0.0, "n_days": 20}  # SYNTHETIC
    rd = ReplayData(_two_summers(), days=[date(2025, 7, 5)], calibrations={2025: own})
    with pytest.raises(ValueError, match="measured on 2025 itself"):
        rd.toolbox(date(2025, 7, 5))


def test_the_toolbox_scores_every_day_like_the_backtest(replay):
    """The agents and the backtest row must see the same peak_probability. Given
    the same calibration, every replayed day's risk record is the RiskResult that
    learn/backtest.py's replay_day scores."""
    for day in replay.days:
        out = replay_day(day, replay.data, _scored_with(replay.cfg, replay.calibration_for(day.year)))
        assert out.result is not None, f"{day}: {out.call.reason}"
        tools = replay.toolbox_at(out.result.record.timestamp)
        assert tools.scenario["meta"]["day"] == day.isoformat()
        scenario, tool, backtest = _agents_view_and_backtests(tools, out.result.record)
        assert scenario == tool == backtest, day


def test_the_toolbox_matches_run_backtest_with_the_same_calibrations(tmp_path):
    """With one leave-one-summer-out mapping, each backtest row's peak_probability
    is the agents'. SYNTHETIC July 2023 and July 2024: a calibration run refuses
    2025 rows."""
    data = combine(_bumped(date(2023, 7, 1), 137, 900), _bumped(date(2024, 7, 1), 251, 700))
    cfg = SenseConfig(data_dir=tmp_path / "data")
    cals = leave_one_summer_out_calibrations(data, cfg)
    replay = ReplayData(data, cfg, calibrations=cals)
    fourcp = pd.DataFrame(  # SYNTHETIC official 4CP table in load_4cp()'s shape: July 10, 17:00
        {
            "year": [2023, 2024],
            "month": [7, 7],
            "interval_time_published": [pd.Timestamp(f"{y}-07-10 17:00", tz=CT) for y in (2023, 2024)],
            "interval_convention": ["unconfirmed (start or end of interval)"] * 2,
            "demand_mw": [80_000.0] * 2,
            "source_doc_id": ["synthetic"] * 2,
            "source_published_at": ["2025-11-24T08:38:19-06:00"] * 2,
        }
    )
    rows = run_backtest(data, fourcp, replay.days, cfg, calibrations=cals)
    assert set(rows["calibration_kind"]) == {"forward", "retrospective"}
    assert rows["scored"].all()
    for row in rows.itertuples():
        risk = replay.toolbox(row.day).call_data("get_risk_score", {})
        assert risk["peak_probability"] == round(row.peak_probability, 4), row.day


def test_toolbox_at_reads_a_scan_timestamp(replay):
    a = replay.toolbox_at(pd.Timestamp("2025-07-10 09:00", tz=CT)).scenario
    assert a == replay.toolbox(date(2025, 7, 10), 9).scenario
    with pytest.raises(ValueError, match="on-the-hour"):
        replay.toolbox_at(pd.Timestamp("2025-07-10 09:30", tz=CT))
    with pytest.raises(ValueError, match="time zone"):
        replay.toolbox_at(pd.Timestamp("2025-07-10 09:00"))


def test_bad_days_and_hours_are_refused(replay):
    with pytest.raises(ValueError, match="outside the season"):
        replay.toolbox(date(2025, 10, 1))
    with pytest.raises(ValueError, match="no data loaded"):
        replay.toolbox(date(2025, 8, 15))
    with pytest.raises(ValueError, match="scan window"):
        replay.toolbox(date(2025, 7, 10), hour=19)


def test_toolbox_carries_the_months_curtailment_days(replay):
    cost = replay.toolbox(date(2025, 7, 10), events_used_this_month=3).call_data(
        "get_curtail_cost", {"start_hour": 15, "end_hour": 18}
    )
    assert cost["events_left_this_month"] == 0 and not cost["within_monthly_cap"]
    morning = {"decision": "curtail", "window": {"start_hour": 15, "end_hour": 18}}
    at = replay.toolbox_at(pd.Timestamp("2025-07-10 12:00", tz=CT), events_used_this_month=3, earlier_calls_today=[morning])
    assert at.scan_context()["events_used_this_month"] == 3
    assert at.call_data("get_curtail_cost", {"start_hour": 15, "end_hour": 19})["within_monthly_cap"]  # a revision


@pytest.mark.parametrize(
    "build",
    [
        lambda r, **state: r.toolbox(date(2025, 7, 10), 12, **state),
        lambda r, **state: r.toolbox_at(pd.Timestamp("2025-07-10 12:00", tz=CT), **state),
    ],
    ids=["toolbox", "toolbox_at"],
)
def test_both_builders_pass_the_months_state_to_the_tools(replay, build):
    fresh = build(replay).scan_context()
    assert (fresh["events_used_this_month"], fresh["events_left_this_month"], fresh["earlier_calls_today"]) == (0, 3, [])

    morning = {"decision": "curtail", "window": {"start_hour": 15, "end_hour": 18}}
    tools = build(replay, events_used_this_month=2, earlier_calls_today=[morning])
    ctx = tools.scan_context()
    assert ctx["events_used_this_month"] == 2 and ctx["events_left_this_month"] == 1
    assert ctx["earlier_calls_today"] == [morning]
    cost = tools.call_data("get_curtail_cost", {"start_hour": 15, "end_hour": 19})
    assert (cost["events_used_this_month"], cost["events_left_this_month"], cost["revises_todays_curtail"]) == (2, 1, True)


def test_replayed_tools_never_return_meta(replay):
    from decide.bench.tests.test_bench import EVERY_TOOL

    tools = replay.toolbox(date(2025, 7, 10), hour=12)
    out = {name: tools.call(name, args) for name, args in EVERY_TOOL.items()}
    assert all(e.ok for e in tools.log)
    assert tools.scenario["meta"]["day"] not in "".join(out.values())
    blind = replace(tools, scenario={k: v for k, v in tools.scenario.items() if k != "meta"}, log=[])
    assert {name: blind.call(name, args) for name, args in EVERY_TOOL.items()} == out


def test_a_stale_forecast_flag_does_not_leak_the_date():
    """SYNTHETIC: no load forecast published in the 5 hours before a 07:00 scan, so
    Sense flags it stale and names the newest publish time. Neither the tools nor
    the scan context may give that time as a date."""
    from decide.bench.tests.test_bench import EVERY_TOOL

    data = _two_summers()
    scan = pd.Timestamp("2025-07-10 07:00", tz=CT)
    published = pd.to_datetime(data.load_forecast["published_at"], utc=True).dt.tz_convert(CT)
    recent = (published > scan - pd.Timedelta(hours=5)) & (published <= scan)
    tools = ReplayData(replace(data, load_forecast=data.load_forecast[~recent])).toolbox(date(2025, 7, 10), 7)

    stale = [f for f in tools.scan_context()["data_flags"] if f["kind"] == "stale"]
    assert len(stale) == 1 and re.fullmatch(r"newest published D0 \d\d:\d\d; older than 3 h", stale[0]["detail"])
    out = {name: tools.call(name, args) for name, args in EVERY_TOOL.items()}
    assert "newest published D0" in out["get_risk_score"]
    assert not [s for s in _strings({"context": tools.scan_context(), "tools": out}) if YEAR_OR_DATE.search(s)]


def test_each_toolbox_has_its_own_call_log(replay):
    a, b = replay.toolbox(date(2025, 7, 10)), replay.toolbox(date(2025, 7, 10))
    a.call("get_forecast", {})
    assert len(a.tool_calls()) == 1 and b.tool_calls() == []


def test_combine_keeps_rows_once():
    one = make_data(date(2025, 7, 1), 3)  # SYNTHETIC
    both = combine(one, one)
    assert len(both.actual_load) == len(one.actual_load)
    assert len(both.load_forecast) == len(one.load_forecast)
