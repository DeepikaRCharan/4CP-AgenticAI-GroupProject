"""Step 8 (Reconcile): score one day's call against ERCOT's official 4CP interval.

Pure: no I/O, no clock. The caller loads the official interval
(``sense.fourcp.load_4cp``) and picks the day's final call (``select_final_call``,
not written yet; a Skeptic downgrade is passed in as "stand_by").

Labels:
- hit:          peak day, curtail, and the window covers the 4CP interval
- miss:         peak day, and no curtail, or a curtail whose window misses it
- false_alarm:  curtail on a day that is not the month's 4CP day
- correct_pass: no curtail on a day that is not the month's 4CP day
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from learn.outcome import Convention, Decision, Label, Outcome
from schemas.window import TimeWindow
from sense.config import CT

INTERVAL = timedelta(minutes=15)


def _interval_start(published: datetime, convention: Convention) -> datetime:
    """Start of the 15-minute interval ERCOT's published time refers to, in US Central."""
    if published.tzinfo is None:
        raise ValueError("peak interval time must carry a time zone")
    if published.minute % 15 or published.second or published.microsecond:
        raise ValueError("peak interval time must fall on a 15-minute boundary")
    if convention == "start":
        return published.astimezone(CT)
    # Subtract in UTC so a DST change can't shift the result.
    return (published.astimezone(timezone.utc) - INTERVAL).astimezone(CT)


def _label(decision: Decision, window: TimeWindow | None, day: date, start: datetime) -> Label:
    acted = decision == "curtail"
    if start.date() != day:
        return "false_alarm" if acted else "correct_pass"
    covered = acted and window.start_hour <= start.hour < window.end_hour
    return "hit" if covered else "miss"


def classify(
    decision: Decision,
    window: TimeWindow | None,
    day: date,
    peak_interval_published: datetime,
    convention: Convention = "end",
) -> Outcome:
    """Score one day's final call.

    ``peak_interval_published`` is the month's official 4CP time exactly as ERCOT
    published it (``interval_time_published`` in the reference CSV). Both
    conventions are checked; ``convention`` picks the label, and
    ``convention_sensitive`` says whether the other one would disagree.
    """
    if decision == "curtail" and window is None:
        raise ValueError("a curtail call needs a window")
    if peak_interval_published.tzinfo is None:
        raise ValueError("peak interval time must carry a time zone")
    published_ct = peak_interval_published.astimezone(CT)
    if (day.year, day.month) != (published_ct.year, published_ct.month):
        raise ValueError(f"{day} is not in the same month as the 4CP interval {published_ct}")

    starts = {c: _interval_start(peak_interval_published, c) for c in ("start", "end")}
    labels = {c: _label(decision, window, day, s) for c, s in starts.items()}
    return Outcome(
        label=labels[convention],
        day=day,
        decision=decision,
        window=window,
        peak_interval_start=starts[convention],
        convention=convention,
        convention_sensitive=labels["start"] != labels["end"],
    )
