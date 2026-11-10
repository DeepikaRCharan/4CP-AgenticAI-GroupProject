"""classify(): one test per label, the decision rules, the exclusive window end,
and the start/end timestamp question.

Peak times are copied from sense/reference/ercot_4cp_intervals.csv.
"""

from datetime import date, datetime, timezone

import pytest

from learn.reconcile import classify
from schemas.window import TimeWindow
from sense.config import CT

AUG_2024 = datetime(2024, 8, 20, 17, 0, tzinfo=CT)  # on the hour: hour 16 or 17
AUG_2024_DAY = date(2024, 8, 20)
SEP_2023 = datetime(2023, 9, 8, 16, 45, tzinfo=CT)  # hour 16 under both conventions
SEP_2023_DAY = date(2023, 9, 8)
OTHER_DAY = date(2024, 8, 19)


def w(start: int, end: int) -> TimeWindow:
    return TimeWindow(start_hour=start, end_hour=end)


# ---------------------------------------------------------------- one per label


def test_hit():
    out = classify("curtail", w(16, 18), AUG_2024_DAY, AUG_2024)
    assert out.label == "hit"
    assert not out.convention_sensitive


def test_miss_when_not_curtailing_on_peak_day():
    assert classify("no_action", None, AUG_2024_DAY, AUG_2024).label == "miss"


def test_false_alarm():
    out = classify("curtail", w(16, 18), OTHER_DAY, AUG_2024)
    assert out.label == "false_alarm"
    assert not out.convention_sensitive


def test_correct_pass():
    assert classify("no_action", None, OTHER_DAY, AUG_2024).label == "correct_pass"


# ---------------------------------------------------------------- decision rules


def test_wrong_window_on_peak_day_is_a_miss():
    assert classify("curtail", w(13, 15), AUG_2024_DAY, AUG_2024).label == "miss"


@pytest.mark.parametrize("day, expected", [(AUG_2024_DAY, "miss"), (OTHER_DAY, "correct_pass")])
def test_stand_by_scores_like_no_action(day, expected):
    window = w(16, 18)  # a window on stand_by must not count as acting
    assert classify("stand_by", window, day, AUG_2024).label == expected
    assert classify("no_action", None, day, AUG_2024).label == expected


# ---------------------------------------------------------------- window edges


def test_end_hour_is_exclusive():
    # 17:00 read as a start is hour 17; a {15, 17} window stops at 17:00.
    assert classify("curtail", w(15, 17), AUG_2024_DAY, AUG_2024, convention="start").label == "miss"


def test_start_hour_is_inclusive():
    assert classify("curtail", w(17, 18), AUG_2024_DAY, AUG_2024, convention="start").label == "hit"


# ---------------------------------------------------------------- start or end of interval


def test_on_the_hour_peak_is_convention_sensitive():
    end = classify("curtail", w(17, 19), AUG_2024_DAY, AUG_2024, convention="end")
    start = classify("curtail", w(17, 19), AUG_2024_DAY, AUG_2024, convention="start")
    assert (end.label, start.label) == ("miss", "hit")
    assert end.convention_sensitive and start.convention_sensitive
    assert end.peak_interval_start == datetime(2024, 8, 20, 16, 45, tzinfo=CT)
    assert start.peak_interval_start == datetime(2024, 8, 20, 17, 0, tzinfo=CT)


def test_quarter_hour_peak_is_not_convention_sensitive():
    for convention in ("start", "end"):
        out = classify("curtail", w(16, 17), SEP_2023_DAY, SEP_2023, convention=convention)
        assert out.label == "hit"
        assert not out.convention_sensitive


def test_not_acting_is_never_convention_sensitive():
    assert not classify("no_action", None, AUG_2024_DAY, AUG_2024).convention_sensitive


def test_default_convention_is_end():
    assert classify("no_action", None, AUG_2024_DAY, AUG_2024).convention == "end"


def test_utc_input_is_read_in_central_time():
    utc = datetime(2024, 8, 20, 22, 0, tzinfo=timezone.utc)  # 17:00 CDT
    assert classify("curtail", w(17, 18), AUG_2024_DAY, utc, convention="start").label == "hit"


# ---------------------------------------------------------------- bad input


def test_rejects_naive_peak_time():
    with pytest.raises(ValueError, match="time zone"):
        classify("no_action", None, AUG_2024_DAY, datetime(2024, 8, 20, 17, 0))


def test_rejects_curtail_without_window():
    with pytest.raises(ValueError, match="window"):
        classify("curtail", None, AUG_2024_DAY, AUG_2024)


def test_rejects_day_in_another_month():
    with pytest.raises(ValueError, match="same month"):
        classify("no_action", None, date(2024, 7, 1), AUG_2024)


def test_rejects_time_off_the_quarter_hour():
    with pytest.raises(ValueError, match="15-minute"):
        classify("no_action", None, AUG_2024_DAY, datetime(2024, 8, 20, 17, 5, tzinfo=CT))
