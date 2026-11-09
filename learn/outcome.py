"""What Reconcile (step 8) says about one day's call.

Local to learn/ for now; the Reflector (step 9) will read it. Not a shared
hand-off schema yet.
"""

from datetime import date
from typing import Literal

from pydantic import AwareDatetime, BaseModel

from schemas.case import Call
from schemas.window import TimeWindow

# Same values as Call.decision ("curtail", "stand_by", "no_action"); reused so the
# two cannot drift apart.
Decision = Call.model_fields["decision"].annotation

Label = Literal["hit", "miss", "false_alarm", "correct_pass"]

# ERCOT publishes one time per 4CP interval but does not say whether it is the
# start or the end of the 15 minutes (see sense/fourcp.py).
Convention = Literal["start", "end"]


class Outcome(BaseModel):
    """One day's final call, scored against the month's official 4CP interval.

    Only "curtail" counts as acting; "stand_by" scores like "no_action".
    """

    label: Label
    day: date
    decision: Decision
    window: TimeWindow | None
    peak_interval_start: AwareDatetime  # under ``convention``, US Central
    convention: Convention
    convention_sensitive: bool  # True if the other convention gives a different label
