"""Parsers for each source, run on saved responses (no network)."""

import json
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from sense.config import CT, SenseConfig
from sense.credentials import MissingCredentialsError, check_ercot_credentials, load_env_file
from sense.ercot import (
    SOLAR_FORECAST_COLUMN,
    WIND_FORECAST_COLUMN,
    normalize_load_forecast,
    normalize_renewables,
)
from sense.fourcp import CSV_PATH, load_4cp, parse_4cp_workbook
from sense.quality import coverage_report
from sense.schedule import next_scan_after, scan_times
from sense.weather import parse_nws_forecast, parse_nws_observations, parse_open_meteo, pull_weather

FX = Path(__file__).parent / "fixtures"


def _json(name):
    return json.loads((FX / name).read_text())


# ---------------------------------------------------------------- weather (real saved responses)


def test_open_meteo_forecast_is_stamped_24h_before_valid_time():
    payload = _json("openmeteo_previous_runs_dallas_2025-07-30.json")
    df = parse_open_meteo(payload, "Dallas", "forecast", "temperature_2m_previous_day1")
    assert len(df) == 24
    assert (df["valid_time"] - df["issued_at"] == pd.Timedelta(hours=24)).all()
    # 21:00 UTC is 16:00 CDT in July, and keeps the value Open-Meteo sent for 21:00 UTC
    row = df[df["valid_time"] == pd.Timestamp("2025-07-30 16:00", tz=CT)].iloc[0]
    assert row["temp_f"] == payload["hourly"]["temperature_2m_previous_day1"][21]


def test_open_meteo_local_time_responses_are_rejected():
    payload = _json("openmeteo_archive_dallas_2025-07-30.json")
    payload["utc_offset_seconds"] = -21600  # what timezone=America/Chicago returns
    with pytest.raises(ValueError, match="UTC"):
        parse_open_meteo(payload, "Dallas", "observed", "temperature_2m")


def test_open_meteo_observed_is_known_at_valid_time():
    df = parse_open_meteo(_json("openmeteo_archive_dallas_2025-07-30.json"), "Dallas", "observed", "temperature_2m")
    assert (df["issued_at"] == df["valid_time"]).all() and len(df) == 24


def test_nws_hourly_forecast_uses_update_time():
    payload = _json("nws_forecast_hourly_dallas.json")
    df = parse_nws_forecast(payload, "Dallas")
    assert len(df) == len(payload["properties"]["periods"])
    assert (df["issued_at"] == pd.Timestamp(payload["properties"]["updateTime"])).all()
    assert str(df["valid_time"].dt.tz) == "America/Chicago"


def test_nws_observations_round_to_the_hour_and_keep_reading_time():
    payload = _json("nws_observations_kdal.json")
    df = parse_nws_observations(payload, "Dallas")
    assert (df["valid_time"].dt.minute == 0).all()
    assert df["valid_time"].is_unique
    raw = {pd.Timestamp(f["properties"]["timestamp"]) for f in payload["features"]}
    assert set(df["issued_at"]) <= raw
    first = payload["features"][0]["properties"]
    row = df[df["issued_at"] == pd.Timestamp(first["timestamp"])].iloc[0]
    assert row["temp_f"] == pytest.approx(first["temperature"]["value"] * 9 / 5 + 32)


class _FakeSession:
    """Serves the saved Open-Meteo files for any city."""

    def get(self, url, params=None, headers=None, timeout=None):
        name = "openmeteo_previous_runs_dallas_2025-07-30.json" if "previous-runs" in url else "openmeteo_archive_dallas_2025-07-30.json"
        payload = _json(name)

        class R:
            def raise_for_status(self):
                pass

            def json(self):
                return payload

        return R()


def test_pull_weather_historical_covers_every_load_center(tmp_path):
    cfg = SenseConfig(data_dir=tmp_path)
    df = pull_weather(date(2025, 7, 30), date(2025, 7, 31), cfg=cfg, session=_FakeSession())
    assert set(df["city"]) == {c.name for c in cfg.load_centers}
    assert set(df["kind"]) == {"forecast", "observed"}
    assert df["valid_time"].min() >= pd.Timestamp("2025-07-30", tz=CT)
    assert (tmp_path / "processed" / "weather").exists()


# ---------------------------------------------------------------- official 4CP


def test_4cp_csv_has_every_month_2023_to_2025():
    df = load_4cp()
    assert len(df) == 12
    assert sorted(set(zip(df["year"], df["month"]))) == [(y, m) for y in (2023, 2024, 2025) for m in (6, 7, 8, 9)]
    assert (df["demand_mw"] > 0).all()
    assert (df["interval_time_published"].dt.month == df["month"]).all()


def test_every_4cp_falls_inside_the_scan_window():
    t = load_4cp()["interval_time_published"]
    cfg = SenseConfig()
    assert ((t.dt.hour >= cfg.window_start_hour) & (t.dt.hour < cfg.window_end_hour)).all()


def test_4cp_parser_matches_the_saved_ercot_file():
    rows = parse_4cp_workbook((FX / "ercot_4cp_2025.xlsx").read_bytes())
    csv = load_4cp()
    csv = csv[csv["year"] == 2025]
    assert [r["demand_mw"] for r in rows] == list(csv["demand_mw"])
    assert [pd.Timestamp(r["interval_time_published"]) for r in rows] == list(csv["interval_time_published"])
    assert CSV_PATH.stat().st_size < 10_000


# ---------------------------------------------------------------- credentials


def test_missing_credentials_name_the_variables_not_values():
    env = {"ERCOT_API_USERNAME": "someone@example.com"}
    with pytest.raises(MissingCredentialsError) as exc:
        check_ercot_credentials(env)
    msg = str(exc.value)
    assert "ERCOT_API_PASSWORD" in msg and "ERCOT_PUBLIC_API_SUBSCRIPTION_KEY" in msg
    assert "someone@example.com" not in msg


def test_old_env_names_get_a_rename_hint():
    env = {"ERCOT_USERNAME": "u", "ERCOT_PASSWORD": "p", "ERCOT_SUBSCRIPTION_KEY": "k"}
    with pytest.raises(MissingCredentialsError, match="older names .* rename them to ERCOT_API_USERNAME"):
        check_ercot_credentials(env)


def test_env_file_loader_returns_names_and_never_overrides(tmp_path):
    f = tmp_path / ".env"
    f.write_text("# comment\nERCOT_API_USERNAME='a'\nexport ERCOT_API_PASSWORD=b\nRUN_MODE=replay\n")
    env = {"RUN_MODE": "live"}
    assert load_env_file(f, env) == ["ERCOT_API_USERNAME", "ERCOT_API_PASSWORD"]
    assert env["RUN_MODE"] == "live" and env["ERCOT_API_USERNAME"] == "a"
    check_ercot_credentials({**env, "ERCOT_PUBLIC_API_SUBSCRIPTION_KEY": "c"})  # complete set passes


# ---------------------------------------------------------------- ERCOT normalizing (SYNTHETIC gridstatus-shaped input)


def _gs_times(n, posted="2025-07-30 06:30"):
    start = pd.date_range("2025-07-30 07:00", periods=n, freq="h", tz="US/Central")
    return {"Interval Start": start, "Interval End": start + pd.Timedelta(hours=1),
            "Publish Time": pd.Timestamp(posted, tz="US/Central")}


def test_load_forecast_keeps_only_the_model_in_use():
    raw = pd.DataFrame({**_gs_times(2), "Model": ["E", "E"], "System Total": [80_000.0, 81_000.0], "In Use Flag": [True, True]})
    other = raw.assign(Model="A3", **{"System Total": 1.0, "In Use Flag": False})
    df = normalize_load_forecast(pd.concat([raw, other]))
    assert list(df["model"]) == ["E", "E"] and list(df["forecast_load_mw"]) == [80_000.0, 81_000.0]
    assert str(df["interval_start"].dt.tz) == "America/Chicago"


def test_renewables_split_actual_and_forecast():
    raw = pd.DataFrame({**_gs_times(2), "GEN SYSTEM WIDE": [6_000.0, None], WIND_FORECAST_COLUMN: [6_100.0, 6_200.0]})
    df = normalize_renewables(raw, WIND_FORECAST_COLUMN)
    assert df["actual_mw"].isna().tolist() == [False, True]
    assert list(df["forecast_mw"]) == [6_100.0, 6_200.0]
    assert SOLAR_FORECAST_COLUMN == "STPPF SYSTEM WIDE"


# ---------------------------------------------------------------- schedule and coverage


def test_default_schedule_is_hourly_7am_to_7pm_in_season():
    cfg = SenseConfig()
    assert [t.hour for t in scan_times(date(2025, 7, 30), cfg)] == list(range(7, 19))
    assert scan_times(date(2025, 10, 1), cfg) == []
    assert next_scan_after(pd.Timestamp("2025-09-30 18:30", tz=CT), cfg) == pd.Timestamp("2026-06-01 07:00", tz=CT)


def test_schedule_and_window_come_from_the_environment():
    cfg = SenseConfig.from_env({"SENSE_SCAN_EVERY_MINUTES": "15", "SENSE_WINDOW_START_HOUR": "13",
                                "SENSE_WINDOW_END_HOUR": "19", "SENSE_SEASON_MONTHS": "6,7"})
    scans = scan_times(date(2025, 7, 30), cfg)
    assert len(scans) == 24 and scans[0].hour == 13 and scans[1].minute == 15
    assert scan_times(date(2025, 8, 1), cfg) == []


def test_coverage_report_finds_gaps_duplicates_and_late_rows(july, cfg):
    start, end = pd.Timestamp("2025-07-01", tz=CT), pd.Timestamp("2025-07-03", tz=CT)
    actual = july.actual_load[july.actual_load["interval_start"] < end]
    actual = actual[actual["interval_start"] != pd.Timestamp("2025-07-02 03:00", tz=CT)]
    late_hour = pd.Timestamp("2025-07-01 12:00", tz=CT)
    actual.loc[actual["interval_start"] == late_hour, "published_at"] += pd.Timedelta(days=3)
    lf = pd.concat([july.load_forecast.head(3), july.load_forecast.head(1)])
    rep = coverage_report({"actual_load": actual, "load_forecast": lf}, start, end, cfg)
    assert rep["actual_load"]["missing_hours"] == ["2025-07-02 03:00 CDT"]
    assert rep["actual_load"]["late_hours"] == 1
    assert rep["load_forecast"]["duplicate_rows"] == 1


def test_gridstatus_imports_used_by_the_pull_exist():
    """INC-006: the pull failed because ErcotAPI is not exported from gridstatus's root."""
    from gridstatus import Ercot  # noqa: F401
    from gridstatus.ercot_api.ercot_api import (  # noqa: F401
        ACTUAL_SYSTEM_LOAD_BY_WEATHER_ZONE_ENDPOINT,
        ErcotAPI,
    )


class _FakeErcotAPI:
    """SYNTHETIC stand-in for gridstatus ErcotAPI; records each call's date range."""

    def __init__(self):
        self.calls = []

    def _times(self, lo, hi):
        start = pd.date_range(lo, hi, freq="h", inclusive="left")
        return {"Interval Start": start, "Interval End": start + pd.Timedelta(hours=1),
                "Publish Time": start - pd.Timedelta(minutes=30)}

    def get_historical_data(self, endpoint, start_date, end_date, add_post_datetime=False, **kw):
        self.calls.append(("actual", start_date, end_date))
        days = pd.date_range(start_date - pd.Timedelta(days=1), end_date - pd.Timedelta(days=1), freq="D", inclusive="left")
        rows = [{"OperDay": d.strftime("%m/%d/%Y"), "HourEnding": f"{he:02d}:00", "TOTAL": 70_000.0 + he, "DSTFlag": "N",
                 "postDatetime": (d + pd.Timedelta(days=1, hours=5, minutes=50)).strftime("%Y-%m-%dT%H:%M:%S")}
                for d in days for he in range(1, 25)]
        return pd.DataFrame(rows)

    def get_load_forecast_by_model(self, lo, end):
        self.calls.append(("forecast", lo, end))
        t = self._times(lo, end)
        return pd.DataFrame({**t, "Model": "E", "System Total": 80_000.0, "In Use Flag": True})

    def _renew(self, lo, end, col):
        t = self._times(lo, end)
        return pd.DataFrame({**t, "GEN SYSTEM WIDE": 5_000.0, col: 5_100.0})

    def get_wind_actual_and_forecast_hourly(self, lo, end):
        self.calls.append(("wind", lo, end))
        return self._renew(lo, end, WIND_FORECAST_COLUMN)

    def get_solar_actual_and_forecast_hourly(self, lo, end):
        self.calls.append(("solar", lo, end))
        return self._renew(lo, end, SOLAR_FORECAST_COLUMN)


def test_pull_runs_in_weekly_chunks_saves_each_and_resumes(tmp_path):
    from sense.ercot import pull_ercot

    cfg = SenseConfig(data_dir=tmp_path)
    api = _FakeErcotAPI()
    frames = pull_ercot(date(2025, 7, 1), date(2025, 8, 1), cfg, api=api)
    forecast_calls = [c for c in api.calls if c[0] == "forecast"]
    assert [c[1].day for c in forecast_calls] == [1, 8, 15, 22, 29]
    assert len(frames["actual_load"]) == 31 * 24
    assert frames["actual_load"]["interval_start"].is_unique
    assert len(list((tmp_path / "processed" / "load_forecast").glob("*.csv.gz"))) == 5

    again = _FakeErcotAPI()
    frames2 = pull_ercot(date(2025, 7, 1), date(2025, 8, 1), cfg, api=again)
    assert again.calls == []  # everything reused from disk
    assert len(frames2["load_forecast"]) == len(frames["load_forecast"])


def _renamed_mid_pull(second_gen):
    """SYNTHETIC: gridstatus output for a pull spanning ERCOT's 2024-09-26 column
    rename, with two columns both labelled 'GEN SYSTEM WIDE'."""
    t = _gs_times(4)
    df = pd.DataFrame({**t, "A": [6_000.0, 6_100.0, None, None], "B": second_gen, WIND_FORECAST_COLUMN: 6_500.0})
    return df.rename(columns={"A": "GEN SYSTEM WIDE", "B": "GEN SYSTEM WIDE"})


def test_renamed_columns_are_merged_inc010():
    df = normalize_renewables(_renamed_mid_pull([None, None, 6_200.0, None]), WIND_FORECAST_COLUMN)
    assert df["actual_mw"].tolist()[:3] == [6_000.0, 6_100.0, 6_200.0]
    assert pd.isna(df["actual_mw"].iloc[3])  # still missing, not filled


def test_renamed_columns_that_disagree_are_refused():
    with pytest.raises(ValueError, match="conflicting"):
        normalize_renewables(_renamed_mid_pull([5_000.0, None, 6_200.0, None]), WIND_FORECAST_COLUMN)


def test_raw_frames_with_repeated_column_names_can_be_saved(tmp_path):
    from sense.store import load_frame, save_frame

    path = save_frame(_renamed_mid_pull([None, None, 6_200.0, None]), tmp_path / "raw.csv.gz")
    back = load_frame(path)
    assert len(back) == 4 and back["Interval Start"].dt.tz is not None
