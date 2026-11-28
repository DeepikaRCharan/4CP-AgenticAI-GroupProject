"""Fake versions of the 11 read-only tools the Analyst and Skeptic prompts name.

``FakeTools`` answers from one scenario file instead of a live MCP server. It
implements the orchestrator's ``Toolbox`` interface (``tool_specs()`` and
``call(name, arguments) -> str``), so the agents run on it unchanged, and it
records every call as ``{name, input, ok}``, the shape of the orchestrator's
``ToolCall``, for the code checks in docs/code_checks.md.

What the fakes return:
- Grid data and weather (get_intervals, get_forecast, get_month_peak,
  get_risk_score, get_weather): real ERCOT and Open-Meteo data from
  data/backtest, as of the scan, with dates masked (see decide.bench.scenario).
- find_similar_days: past in-season days, as their own morning scan saw them,
  ranked by how close their forecast margin over the month's peak was to today's.
- get_past_calls, search_docs, search_lessons: empty, with a note. No calls are
  logged yet, and the knowledge base and lessons store are not built.
- get_profile, get_curtail_cost: the team's agreed facility in facility.json:
  1 MW curtailable, 2 hours' notice, $200/MWh to curtail, $15,000 saved per
  covered peak, at most 3 curtailment days a month. For the cost sensitivity
  runs ($100 and $400/MWh), see ``cost_sensitivity_facilities()``.

``TOOL_SPECS`` gives each tool's name, description and JSON input schema
(Anthropic tool definitions).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from schemas.window import SCAN_WINDOW_END_HOUR, SCAN_WINDOW_START_HOUR

FACILITY_PATH = Path(__file__).resolve().parent / "facility.json"
BENCH_ONLY = "bench"  # facility.json key the agents never see (source, sensitivity settings)


def load_facility(**overrides: Any) -> dict:
    """facility.json as a dict, with any field overridden, e.g. for a cost
    sensitivity run: ``load_facility(curtail_cost_per_mwh=400.0)``."""
    facility = json.loads(FACILITY_PATH.read_text(encoding="utf-8"))
    unknown = set(overrides) - set(facility)
    if unknown:
        raise KeyError(f"facility.json has no field(s) {sorted(unknown)}")
    return {**facility, **overrides}


def cost_sensitivity_facilities() -> list[dict]:
    """The facility at each sensitivity curtailment cost in facility.json
    ($100 and $400 per MWh); the base case is ``load_facility()``."""
    costs = load_facility()[BENCH_ONLY]["curtail_cost_sensitivity_per_mwh"]
    return [load_facility(curtail_cost_per_mwh=float(c)) for c in costs]


def _schema(props: dict | None = None, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props or {}, "required": required or [], "additionalProperties": False}


_HOUR = {"type": "integer", "minimum": SCAN_WINDOW_START_HOUR, "maximum": SCAN_WINDOW_END_HOUR}

TOOL_SPECS: list[dict] = [
    {"name": "get_intervals", "description": "Completed hours this month (7 a.m.-7 p.m.): actual load, the forecast made before the hour, wind, solar, net load, temperature and the month-to-date peak. Times are relative to today (D0); D-1 is yesterday.",
     "input_schema": _schema({"days_back": {"type": "integer", "minimum": 1, "maximum": 31, "description": "How many recent days to return (default 3)."}})},
    {"name": "get_forecast", "description": "ERCOT's latest load, wind, solar and net-load forecast for the hours still ahead today, with when each was issued.",
     "input_schema": _schema()},
    {"name": "get_month_peak", "description": "Highest completed hourly load this month so far, and when it happened.",
     "input_schema": _schema()},
    {"name": "get_risk_score", "description": "The risk model's record for this scan: peak probability, likely window, top drivers, baseline alert, the forecast-error calibration used, and data-quality flags.",
     "input_schema": _schema()},
    {"name": "get_weather", "description": "Temperature forecast (deg F) for Dallas, Houston, Austin and San Antonio for the hours still ahead today.",
     "input_schema": _schema()},
    {"name": "find_similar_days", "description": "Earlier summer days whose morning forecast margin over the month's peak was closest to today's, with what actually happened and whether the day was an official 4CP (when ERCOT had published it).",
     "input_schema": _schema({"k": {"type": "integer", "minimum": 1, "maximum": 20, "description": "How many days (default 5)."}})},
    {"name": "get_past_calls", "description": "Earlier calls this system made and how they turned out.",
     "input_schema": _schema({"days_back": {"type": "integer", "minimum": 1, "maximum": 400}})},
    {"name": "search_docs", "description": "Search ERCOT 4CP rules, tariff text and facility procedures.",
     "input_schema": _schema({"query": {"type": "string"}}, ["query"])},
    {"name": "search_lessons", "description": "Search lessons the team approved from past months.",
     "input_schema": _schema({"query": {"type": "string"}}, ["query"])},
    {"name": "get_profile", "description": "The facility's curtailable load, notice time, curtailment cost, transmission charges at stake per peak, and how many curtailment days it allows per month.",
     "input_schema": _schema()},
    {"name": "get_curtail_cost", "description": "Cost of curtailing for a window today, the transmission charges at stake if the window covers the month's 4CP, and how many of this month's curtailment days are left.",
     "input_schema": _schema({"start_hour": _HOUR, "end_hour": _HOUR}, ["start_hour", "end_hour"])},
]
TOOL_NAMES = [t["name"] for t in TOOL_SPECS]


@dataclass
class LogEntry:
    seq: int
    name: str
    input: dict
    ok: bool
    error: str | None = None


@dataclass
class FakeTools:
    """The bench's ``Toolbox`` for one scenario. Make a new one for each run.

    events_used_this_month: curtailment days already used this month, for the
    monthly cap (one curtail day is one event). Bench cases start at 0; a summer
    backtest passes its running count.
    earlier_calls_today: calls made at earlier scans today (``Call`` models or
    dicts). Default: the scenario's, which is none for every bench case. A
    curtail among them means today is already an event, so a revised window
    today does not use up another.
    """

    scenario: dict
    facility: dict = field(default_factory=load_facility)
    events_used_this_month: int = 0
    earlier_calls_today: list | None = None
    log: list[LogEntry] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.events_used_this_month < 0:
            raise ValueError("events_used_this_month cannot be negative")

    # ------------------------------------------------------------ Toolbox interface

    def tool_specs(self) -> list[dict[str, Any]]:
        """Tool definitions: name, description, input_schema."""
        return [dict(t) for t in TOOL_SPECS]

    def call(self, name: str, arguments: dict[str, Any] | None = None) -> str:
        """Run one tool and return its result as JSON text."""
        return tool_result_text(self.call_data(name, arguments))

    # ------------------------------------------------------------ bench helpers

    def call_data(self, name: str, arguments: dict[str, Any] | None = None) -> dict:
        """Run one tool and log it; the result as a dict. Bad calls are logged and
        returned as {"error": ...}, so an agent sees what went wrong."""
        args = dict(arguments or {})
        seq = len(self.log) + 1
        try:
            if name not in TOOL_NAMES:
                raise ValueError(f"unknown tool {name!r}")
            self._check_args(name, args)
            out = getattr(self, f"_t_{name}")(**args)
        except (ValueError, TypeError) as exc:
            self.log.append(LogEntry(seq, name, args, False, str(exc)))
            return {"error": str(exc)}
        self.log.append(LogEntry(seq, name, args, True))
        return out

    def tool_calls(self) -> list[dict[str, Any]]:
        """The call log as ``{name, input, ok}`` dicts (the orchestrator's ToolCall)."""
        return [{"name": e.name, "input": dict(e.input), "ok": e.ok} for e in self.log]

    def called(self) -> set[str]:
        """Names of tools that ran successfully in this run."""
        return {e.name for e in self.log if e.ok}

    def scan_context(self) -> dict[str, Any]:
        """The scan context, with the orchestrator's ScanContext fields:
        notice_hours (from facility.json), curtailment_used,
        events_used_this_month, earlier_calls_today, data_flags; plus
        events_left_this_month (the facility's cap minus the days used), which
        the Analyst prompt reads."""
        ctx = self.scenario["context"]
        return {
            "notice_hours": int(self.facility["notice_hours"]),
            "curtailment_used": dict(ctx["curtailment_used"]),
            "events_used_this_month": self.events_used_this_month,
            "events_left_this_month": self._events_left(),
            "earlier_calls_today": self._earlier_calls(),
            "data_flags": [dict(f) for f in ctx["data_flags"]],
        }

    def _earlier_calls(self) -> list[dict[str, Any]]:
        calls = self.scenario["context"]["earlier_calls_today"] if self.earlier_calls_today is None else self.earlier_calls_today
        return [c.model_dump(mode="json") if hasattr(c, "model_dump") else dict(c) for c in calls]

    def _events_left(self) -> int:
        return max(int(self.facility["max_events_per_month"]) - self.events_used_this_month, 0)

    def _curtailed_today(self) -> bool:
        return any(c.get("decision") == "curtail" for c in self._earlier_calls())

    @staticmethod
    def _check_args(name: str, args: dict) -> None:
        schema = next(t["input_schema"] for t in TOOL_SPECS if t["name"] == name)
        props = schema["properties"]
        extra = set(args) - set(props)
        if extra:
            raise ValueError(f"{name} takes no argument(s) {sorted(extra)}")
        missing = [k for k in schema["required"] if k not in args]
        if missing:
            raise ValueError(f"{name} needs {missing}")
        for key, value in args.items():
            spec = props[key]
            if spec["type"] == "integer":
                if not isinstance(value, int) or isinstance(value, bool):
                    raise ValueError(f"{key} must be an integer")
                if not spec.get("minimum", value) <= value <= spec.get("maximum", value):
                    raise ValueError(f"{key} must be between {spec.get('minimum')} and {spec.get('maximum')}")
            if spec["type"] == "string" and not isinstance(value, str):
                raise ValueError(f"{key} must be a string")

    # ------------------------------------------------------------ tools

    @property
    def _t(self) -> dict:
        return self.scenario["tools"]

    def _t_get_intervals(self, days_back: int = 3) -> dict:
        keep = {f"D-{n}" for n in range(1, days_back + 1)} | {"D0"}
        rows = [r for r in self._t["get_intervals"] if r["hour"].split()[0] in keep]
        return {"scan": self.scenario["scan"]["label"], "rows": rows}

    def _t_get_forecast(self) -> dict:
        return {"scan": self.scenario["scan"]["label"], "rows": self._t["get_forecast"]}

    def _t_get_month_peak(self) -> dict:
        return {"month": self.scenario["scan"]["month"], **self._t["get_month_peak"]}

    def _t_get_risk_score(self) -> dict:
        return self._t["get_risk_score"]

    def _t_get_weather(self) -> dict:
        return {"rows": self._t["get_weather"]}

    def _t_find_similar_days(self, k: int = 5) -> dict:
        today = self._t["today"]
        pool = self._t["similar_day_candidates"]

        def distance(c: dict) -> tuple:
            if today["margin_pct"] is None or c["margin_pct"] is None:
                gap = abs(c["forecast_peak_mw"] - today["forecast_peak_mw"]) / today["forecast_peak_mw"] * 100
            else:
                gap = abs(c["margin_pct"] - today["margin_pct"])
            return (c["day_type"] != today["day_type"], round(gap, 4), c["day"])

        ranked = sorted(pool, key=distance)[:k]
        return {
            "today": today,
            "ranked_by": "same weekday/weekend first, then closest forecast margin over the month-to-date peak",
            "days": ranked,
            "pool_size": len(pool),
        }

    def _t_get_past_calls(self, days_back: int = 30) -> dict:
        return {"calls": [], "note": "No past calls: the bench starts every case with an empty call history."}

    def _t_search_docs(self, query: str) -> dict:
        return {"query": query, "results": [], "note": "Knowledge base not built yet; no documents to search."}

    def _t_search_lessons(self, query: str) -> dict:
        return {"query": query, "results": [], "note": "No approved lessons yet."}

    def _t_get_profile(self) -> dict:
        return {k: v for k, v in self.facility.items() if k != BENCH_ONLY}

    def _t_get_curtail_cost(self, start_hour: int, end_hour: int) -> dict:
        if start_hour >= end_hour:
            raise ValueError("start_hour must be before end_hour")
        f = self.facility
        hours = end_hour - start_hour
        cap, used = int(f["max_events_per_month"]), self.events_used_this_month
        revision = self._curtailed_today()  # today is already an event; a new window today is not another
        return {
            "window": {"start_hour": start_hour, "end_hour": end_hour},
            "hours": hours,
            "curtailed_mwh": f["curtailable_mw"] * hours,
            "curtail_cost_usd": round(f["curtailable_mw"] * hours * f["curtail_cost_per_mwh"], 2),
            "charges_at_stake_usd": f["charges_at_stake_per_peak_usd"],
            "max_events_per_month": cap,
            "events_used_this_month": used,
            "events_left_this_month": self._events_left(),
            "revises_todays_curtail": revision,
            "within_monthly_cap": revision or used < cap,
        }


def tool_result_text(result: Any) -> str:
    """A tool result as the compact JSON string most model APIs expect."""
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))
