"""Demo viewer for the Decide stage. Reads saved runs and makes no model calls.

    pip install -r demo/requirements.txt
    streamlit run demo/app.py

Each JSON file in demo/traces/ is one saved run. Format: demo/README.md.
"""

import json
from pathlib import Path

import pandas as pd
import streamlit as st

TRACE_DIR = Path(__file__).parent / "traces"
LABELS = {"curtail": "Curtail", "stand_by": "Stand by", "no_action": "No action"}

st.set_page_config(page_title="4CP Peak Alert Agent", layout="wide")


def load_runs(folder: str) -> list[dict]:
    """Read every run file on each page load, so a run saved while the viewer is open shows up."""
    runs = []
    for path in sorted(Path(folder).glob("*.json")):
        run = json.loads(path.read_text(encoding="utf-8"))
        run["_file"] = path.name
        runs.append(run)
    return runs


def window(w: dict) -> str:
    return f"{w['start_hour']:02d}:00 to {w['end_hour']:02d}:00"


def final_decision(run: dict) -> str | None:
    return (run["case"].get("final_call") or {}).get("decision")


def baseline_decision(run: dict) -> str:
    return "curtail" if run["case"]["risk_record"]["baseline_alert"] else "no_action"


def analyst_version(run: dict) -> str:
    for item in run.get("trace", []):
        if item["agent"] == "analyst":
            return item["prompt_version"]
    return "?"


def is_right(decision: str | None, expected: str | None) -> bool:
    """Same tolerance as the eval grading: stand_by counts as right when no_action was expected."""
    return decision == expected or (expected == "no_action" and decision == "stand_by")


def agents_right(run: dict, expected: str | None) -> str:
    grade = run.get("grade")  # saved from decide.bench.grade_call, so the viewer uses the eval rule
    if grade and "agrees" in grade:
        return "yes" if grade["agrees"] else "no"
    return "yes" if is_right(final_decision(run), expected) else "no"


def window_covers_peak(run: dict) -> str:
    covers = (run.get("grade") or {}).get("window_covers_peak")
    if not covers:
        return ""
    yn = lambda value: "yes" if value else "no"  # noqa: E731
    return f"end {yn(covers['end_convention'])} / start {yn(covers['start_convention'])}"


def run_labels(runs: list[dict]) -> list[str]:
    labels = [f"{r['case_id']} · {r.get('scan_label', '')} · {analyst_version(r)}" for r in runs]
    return [lab if labels.count(lab) == 1 else f"{lab} ({r['_file']})" for lab, r in zip(labels, runs)]


def overview(runs: list[dict]) -> None:
    rows = []
    for r in runs:
        expected = (r.get("expected") or {}).get("decision")
        agents, baseline = final_decision(r), baseline_decision(r)
        rows.append(
            {
                "Case": r["case_id"],
                "Scan": r.get("scan_label", ""),
                "Analyst prompt": analyst_version(r),
                "Expected": expected or "",
                "Baseline rule": baseline,
                "Agents": agents or "",
                "Outcome": r.get("outcome", ""),
                "Baseline right": "" if not expected else ("yes" if is_right(baseline, expected) else "no"),
                "Agents right": "" if not expected else agents_right(r, expected),
                "Window covers 4CP": window_covers_peak(r),
            }
        )
    st.dataframe(pd.DataFrame(rows), hide_index=True)


def show_analyst(out: dict) -> None:
    cols = st.columns(3)
    cols[0].metric("Call", LABELS.get(out["decision"], out["decision"]))
    cols[1].metric("Confidence", f"{out['confidence']:.2f}")
    cols[2].metric("At stake", f"${out['dollars_at_stake']:,.0f}")
    st.markdown(f"Window: **{window(out['window'])}**")
    if out.get("evidence"):
        st.dataframe(pd.DataFrame(out["evidence"]), hide_index=True)
    if out.get("objection_responses"):
        st.caption("Answers to the Skeptic")
        st.dataframe(pd.DataFrame(out["objection_responses"]), hide_index=True)


def show_skeptic(out: dict) -> None:
    st.markdown(f"Verdict: **{out['verdict']}**")
    for objection in out.get("objections", []):
        st.markdown(f"- {objection}")


def show_agent_run(item: dict) -> None:
    title = f"{item['agent'].title()} · round {item['round']} · attempt {item['attempt']} · {item['prompt_version']}"
    with st.container(border=True):
        st.markdown(f"**{title}**")
        out = item.get("output")
        if out is None:
            st.error("No valid output from the agent.")
        elif item["agent"] == "analyst":
            show_analyst(out)
        else:
            show_skeptic(out)
        for message in item.get("failures", []):
            st.warning(f"Stopped by code: {message}")
        calls = item.get("tool_calls", [])
        if calls:
            names = ", ".join(c["name"] + ("" if c["ok"] else " (failed)") for c in calls)
            st.caption(f"Tools called: {names}")


def show_final(run: dict) -> None:
    case = run["case"]
    final = case.get("final_call")
    st.subheader("What the energy manager receives")
    with st.container(border=True):
        if not final:
            st.error("No final call was produced.")
            return
        cols = st.columns(3)
        cols[0].metric("Call", LABELS.get(final["decision"], final["decision"]))
        cols[1].metric("Confidence" if run.get("outcome") == "approved" else "Analyst's confidence", f"{final['confidence']:.2f}")
        cols[2].metric("At stake", f"${final['dollars_at_stake']:,.0f}")
        st.markdown(f"Window: **{window(final['window'])}**")
        if final.get("evidence"):
            st.dataframe(pd.DataFrame(final["evidence"]), hide_index=True)
        outcome = run.get("outcome", "")
        review = case.get("review") or {}
        if outcome in ("downgraded", "capped", "skeptic_failed") and review.get("objections"):
            st.info(f"Not sure yet. The Skeptic's main objection: {review['objections'][0]}")
        elif outcome == "analyst_failed":
            st.info("No draft passed the code checks, so the call defaults to stand by.")
        st.caption("The energy manager makes the final decision.")


def show_run(run: dict) -> None:
    if run.get("synthetic"):
        st.warning("SYNTHETIC SAMPLE. Invented numbers, not a real agent run.")
    record = run["case"]["risk_record"]
    st.subheader("1. Risk score (code, not an agent)")
    cols = st.columns(3)
    cols[0].metric("Peak probability", f"{record['peak_probability']:.0%}")
    cols[1].metric("Likely window", window(record["likely_window"]))
    cols[2].metric("Baseline rule", "Alert" if record["baseline_alert"] else "No alert")
    # Runs saved before #25 store "Â°", as the agents saw it; show "°" here and leave the files as they are.
    st.markdown("Top drivers: " + "; ".join(d.replace("Â°", "°") for d in record["top_drivers"]))

    st.subheader("2. Analyst and Skeptic")
    for item in run.get("trace", []):
        show_agent_run(item)

    show_final(run)

    versions = sorted({t["prompt_version"] for t in run.get("trace", [])})
    st.caption(f"Prompts: {', '.join(versions)} · Model: {run.get('model') or 'not recorded'} · Outcome: {run.get('outcome', '')}")


st.title("4CP Peak Alert Agent")
st.caption("Replay of saved runs. This page makes no model calls.")

runs = load_runs(str(TRACE_DIR))
if not runs:
    st.info("No saved runs yet. Put run files in demo/traces/ (format in demo/README.md).")
    st.stop()

st.subheader("All runs")
overview(runs)

labels = run_labels(runs)
choice = st.sidebar.selectbox("Run", labels)
st.divider()
show_run(runs[labels.index(choice)])
