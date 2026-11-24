"""Checks learn/eval_cases.csv, the step 8 evaluation cases, against ERCOT's
official 4CP file (sense.fourcp.load_4cp).

The cases were chosen from the official 4CP list and the hourly actual load in
data/backtest/ only, before the system was run on any of them.

Columns:
- expected_decision: the outcome the evaluation counts as correct, with the
  official 4CP record as ground truth. It is not a claim about what the system
  could know at the 7 a.m. decision time; some peak days (e.g. 2024-06-30) may
  be misses for the baseline, and that is expected. For no_action cases,
  stand_by also counts as correct.
- must_include_hour_end / must_include_hour_start: the whole-hour bucket (0-23)
  containing the official 4CP interval's start time, when the published time is
  read as the interval END (start = published minus 15 minutes) or as the
  interval START. Blank on no_action cases.
- hour_depends_on_convention: true if those two hours differ, false if they are
  the same. Blank on no_action cases. This is NOT classify()'s
  convention_sensitive flag, which depends on a particular window.
"""

import csv
from datetime import date, timedelta
from pathlib import Path

import pytest

from sense.fourcp import load_4cp

CASES_PATH = Path(__file__).resolve().parents[1] / "eval_cases.csv"
COLUMNS = [
    "case_id",
    "day",
    "type",
    "expected_decision",
    "must_include_hour_end",
    "must_include_hour_start",
    "hour_depends_on_convention",
    "reason",
]
INTERVAL = timedelta(minutes=15)


def load_cases() -> list[dict]:
    with CASES_PATH.open(newline="") as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames == COLUMNS
        return list(reader)


CASES = load_cases()
PEAKS = [c for c in CASES if c["expected_decision"] == "curtail"]
NOT_PEAKS = [c for c in CASES if c["expected_decision"] == "no_action"]


@pytest.fixture(scope="module")
def official() -> dict:
    """Official 4CP published time, keyed by operating day."""
    df = load_4cp()
    return {t.date(): t for t in df["interval_time_published"]}


def test_nine_cases_with_unique_ids_and_days():
    assert len(CASES) == 9
    assert len({c["case_id"] for c in CASES}) == 9
    assert len({c["day"] for c in CASES}) == 9


# Changing, adding or removing a case means changing this list on purpose.
EXPECTED_CASES = [
    ("E01", "2023-06-27", "peak", "curtail"),
    ("E02", "2023-07-31", "peak", "curtail"),
    ("E03", "2024-08-20", "peak", "curtail"),
    ("E04", "2024-06-30", "peak", "curtail"),
    ("E05", "2023-06-05", "quiet", "no_action"),
    ("E06", "2024-09-08", "quiet", "no_action"),
    ("E07", "2024-06-27", "near_miss", "no_action"),
    ("E08", "2024-09-19", "near_miss", "no_action"),
    ("E09", "2024-07-02", "near_miss", "no_action"),
]


def test_the_nine_cases_are_exactly_the_agreed_ones():
    actual = [
        (c["case_id"], c["day"], c["type"], c["expected_decision"]) for c in CASES
    ]
    assert actual == EXPECTED_CASES


def test_types_and_decisions_are_consistent():
    for c in CASES:
        if c["type"] == "peak":
            assert c["expected_decision"] == "curtail", c["case_id"]
        else:
            assert c["type"] in {"quiet", "near_miss"}, c["case_id"]
            assert c["expected_decision"] == "no_action", c["case_id"]
    assert len(PEAKS) == 4
    assert len(NOT_PEAKS) == 5


def test_every_case_has_a_reason():
    assert all(c["reason"].strip() for c in CASES)


@pytest.mark.parametrize("case", PEAKS, ids=lambda c: c["case_id"])
def test_curtail_cases_are_official_4cp_days(case, official):
    assert date.fromisoformat(case["day"]) in official


@pytest.mark.parametrize("case", NOT_PEAKS, ids=lambda c: c["case_id"])
def test_no_action_cases_are_not_official_4cp_days(case, official):
    assert date.fromisoformat(case["day"]) not in official


@pytest.mark.parametrize("case", PEAKS, ids=lambda c: c["case_id"])
def test_hours_match_the_published_time_under_both_readings(case, official):
    published = official[date.fromisoformat(case["day"])]
    hour_if_end = (published - INTERVAL).hour
    hour_if_start = published.hour
    assert int(case["must_include_hour_end"]) == hour_if_end
    assert int(case["must_include_hour_start"]) == hour_if_start


@pytest.mark.parametrize("case", PEAKS, ids=lambda c: c["case_id"])
def test_hour_depends_on_convention_is_correct(case):
    differs = case["must_include_hour_end"] != case["must_include_hour_start"]
    assert case["hour_depends_on_convention"] == ("true" if differs else "false")


@pytest.mark.parametrize("case", NOT_PEAKS, ids=lambda c: c["case_id"])
def test_no_action_cases_leave_hour_columns_blank(case):
    for col in (
        "must_include_hour_end",
        "must_include_hour_start",
        "hour_depends_on_convention",
    ):
        assert case[col] == "", (case["case_id"], col)
