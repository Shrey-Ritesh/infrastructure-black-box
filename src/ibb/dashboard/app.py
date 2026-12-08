"""Streamlit dashboard: live plant overview, incident investigation with fix approval, and history.

Run:  ibb dashboard
"""

from __future__ import annotations

import datetime as dt
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # allow `streamlit run` without install

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from ibb.agent.coordinator import investigate
from ibb.agent.report import render_markdown
from ibb.config import load_config
from ibb.investigation_tools.knowledge import causes_for
from ibb.memory.db import Memory
from ibb.pipeline import approve_fix, load_baseline
from ibb.schema import UNIT_NAMES, UNITS, asset_id, unit_of

st.set_page_config(page_title="Steel Plant", page_icon="⬛", layout="wide")

KEY_SIGNALS = {   # unit -> [(signal, label, unit of measure)]
    "eaf": [("active_power_mw", "Arc power", "MW"), ("offgas_h2_pct", "Off-gas hydrogen", "%")],
    "lf": [("lf_arc_power_mw", "Arc power", "MW"), ("argon_flow_nlmin", "Argon flow", "NL/min")],
    "caster": [("casting_speed_mpm", "Casting speed", "m/min"), ("superheat_c", "Superheat", "°C")],
    "reheat": [("zone_temp_c_heating_top", "Heating zone", "°C"), ("flue_o2_pct", "Flue oxygen", "%")],
    "mill": [("finish_temp_c", "Finishing temperature", "°C"), ("stand_vibration_mms_f1", "F1 vibration", "mm/s")],
    "utilities": [("cw_supply_temp_c", "Cooling water", "°C"), ("plant_power_mw", "Plant power", "MW")],
}
OPEN_COLOR, OK_COLOR = "red", "green"


@st.cache_resource
def _cfg():
    return load_config()


cfg = _cfg()
mem = Memory(cfg.db_path)


def when(ts: float | None) -> str:
    return "-" if ts is None else dt.datetime.fromtimestamp(ts).strftime("%d %b %H:%M")


def nice(s: str) -> str:
    return s.replace("_", " ").capitalize()


def to_time(ts):
    return [dt.datetime.fromtimestamp(t) for t in ts]


def trend(wins, names: list[str], baseline=None, events=(), height=210) -> go.Figure:
    fig = make_subplots(rows=len(names), cols=1, shared_xaxes=True, vertical_spacing=0.08, subplot_titles=names)
    x = to_time(w.start for w in wins)
    for i, n in enumerate(names, 1):
        fig.add_trace(go.Scatter(x=x, y=[w.features.get(n, w.signals.get(n)) for w in wins], mode="lines", name=n), row=i, col=1)
        if baseline and n in baseline.normal:
            fig.add_hline(y=baseline.normal[n], line={"dash": "dot", "color": "gray"}, row=i, col=1)
        for e in events:
            if e.feature == n and wins:
                fig.add_vrect(x0=to_time([e.start_time])[0], x1=to_time([e.end_time or wins[-1].end])[0],
                              fillcolor="red", opacity=0.12, line_width=0, row=i, col=1)
    fig.update_layout(height=height * len(names) + 40, showlegend=False, margin={"l": 10, "r": 10, "t": 30, "b": 10})
    return fig


incidents = mem.incidents()
runs = {e["experiment_id"]: e for e in mem.experiments(split="live")}
live_incidents = [i for i in incidents if i["experiment_id"] in runs]

st.sidebar.title("Steel Plant")
view = st.sidebar.radio("View", ["Plant", "Incidents", "History"])
st.sidebar.caption("All data comes from the steelsim simulator. Times are simulated plant time.")

# ------------------------------------------------------------------------- plant
if view == "Plant":
    st.title("Plant overview")
    if not runs:
        st.info("No live run yet. Start one with `ibb live`.")
        st.stop()
    # a run that has not finished yet has no start time, so order by name suffix (wall-clock stamp)
    order = sorted(runs, key=lambda r: r[-15:], reverse=True)
    eid = st.sidebar.selectbox("Run", order)
    running = runs[eid]["ended_at"] is None
    auto = st.sidebar.checkbox("Refresh every 2 s", value=running)
    active = {unit_of(i["asset_id"]): i for i in live_incidents if i["experiment_id"] == eid and i["end_time"] is None}
    cols = st.columns(3)
    latest = None
    for k, u in enumerate(UNITS):
        w = mem.windows(eid, asset_id(cfg.plant_id, u), limit=1)
        latest = w[0].end if w else latest
        with cols[k % 3].container(border=True):
            inc = active.get(u)
            st.markdown(f"**{UNIT_NAMES[u]}** " + (f":{OPEN_COLOR}[● incident #{inc['incident_id']}]" if inc
                                                   else f":{OK_COLOR}[● no active incident]"))
            for sig, lab, uom in KEY_SIGNALS[u]:
                v = w[0].signals.get(sig) if w else None
                st.markdown(f"{lab}: **{'-' if v is None else f'{v:,.4g} {uom}'}**")
    st.caption(f"{'Running' if running else 'Finished'} • plant time {when(latest)}")
    unit = st.selectbox("Trends for", UNITS, format_func=UNIT_NAMES.get, index=UNITS.index(next(iter(active), "caster")))
    wins = mem.windows(eid, asset_id(cfg.plant_id, unit), limit=480)
    if wins:
        names = sorted({n for w in wins for n in (*w.features, *w.signals)})
        pick = st.multiselect("Signals and indicators", names, default=[s for s, *_ in KEY_SIGNALS[unit] if s in names],
                              key=f"sig-{unit}")
        if pick:
            st.plotly_chart(trend(wins, pick, load_baseline(mem, asset_id(cfg.plant_id, unit)), mem.events(eid)), width="stretch")
    if auto:
        time.sleep(2)
        st.rerun()
    st.stop()

# ------------------------------------------------------------------------- history
if view == "History":
    st.title("Incident memory")
    rows = []
    for i in incidents:
        inv = mem.latest_investigation(i["incident_id"])
        rows.append({"#": i["incident_id"], "unit": UNIT_NAMES[unit_of(i["asset_id"])], "start": when(i["start_time"]),
                     "status": nice(i["status"]), "first signs": " → ".join(i["signature"].get("sequence", [])[:4]),
                     "AI hypothesis": nice(inv["report"]["hypotheses"][0]["cause"]) if inv else None,
                     "confirmed cause": nice(i["confirmed_cause"]) if i["confirmed_cause"] else None})
    st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
    st.caption("Only causes confirmed by a person are used as evidence in later investigations.")
    st.stop()

# ------------------------------------------------------------------------- incidents
st.title("Incidents")
only_live = st.sidebar.checkbox("Live runs only", value=bool(live_incidents))
shown = live_incidents if only_live else incidents
if not shown:
    st.info("No incidents yet. Run `ibb demo` once, then `ibb live`.")
    st.stop()
labels = {i["incident_id"]: f"#{i['incident_id']} {UNIT_NAMES[unit_of(i['asset_id'])]} • {when(i['start_time'])}" for i in shown}
iid = st.sidebar.selectbox("Incident", list(labels), format_func=labels.get)
inc = mem.incident(iid)
unit = unit_of(inc["asset_id"])
events = mem.events_by_ids(inc["event_ids"])
inv = mem.latest_investigation(iid)
report = inv["report"] if inv else None
baseline = load_baseline(mem, inc["asset_id"])

st.subheader(f"#{iid} {UNIT_NAMES[unit]}: {nice(inc['trigger'])}")
st.caption(f"{when(inc['start_time'])} → {when(inc['end_time']) if inc['end_time'] else 'still active'} • "
           f"{inc['severity']} • {nice(inc['status'])}")

left, right = st.columns([3, 2])
with left:
    pre = st.slider("Minutes before the incident", 0, 360, 60, step=30)
    wins = mem.windows(inc["experiment_id"], inc["asset_id"], inc["start_time"] - pre * 60,
                       inc["end_time"] + 1800 if inc["end_time"] else None)
    names = list(dict.fromkeys(e.feature for e in events))[:4]
    st.plotly_chart(trend(wins, names, baseline, events), width="stretch")
    st.caption("Dotted line = normal value. Shaded = past the limit.")
    st.dataframe(pd.DataFrame([{"event": f"E{e.event_id}", "start": when(e.start_time), "end": when(e.end_time),
                                "type": nice(e.event_type), "component": e.component,
                                "peak": e.details.get("peak_value"), "normal": e.baseline_value,
                                "× limit": round(e.score, 2)} for e in events]), width="stretch", hide_index=True)

with right:
    if not report:
        st.warning("Not investigated yet. This happens about 20 plant minutes after an incident opens.")
    else:
        top = report["hypotheses"][0]
        if report["verdict"] == "diagnosed":
            st.success(f"**{nice(top['cause'])}** (confidence {top['confidence']:.0%})")
        else:
            st.warning(f"**Inconclusive.** Best guess: {nice(top['cause'])} ({top['confidence']:.0%})")
        st.write(report["summary"])
        for h in report["hypotheses"][1:]:
            st.caption(f"{h['rank']}. {nice(h['cause'])}: {h['confidence']:.0%}")
        st.markdown("**Inspect first**\n" + "\n".join(f"- {x}" for x in report["recommended_inspections"]))
        for c in report["caveats"]:
            st.caption(f"⚠ {c}")

        fix = report.get("proposed_fix") or {}
        cmds = mem.commands(incident_id=iid)
        if fix.get("commands"):
            with st.container(border=True):
                st.markdown(f"**Proposed fix:** {fix['text']}")
                for c in cmds:
                    st.markdown(f"- `{c['command']['target']}`: **{c['status']}** {c['detail'] or ''}")
                ended = mem.experiment(inc["experiment_id"])["ended_at"] is not None
                if ended:
                    st.caption("This run has ended, so the fix can no longer be sent.")
                elif not any(c["status"] != "rejected" for c in cmds):
                    if st.button("Approve and send to the plant", type="primary"):
                        try:
                            approve_fix(mem, iid, "dashboard")
                            st.rerun()
                        except ValueError as e:
                            st.error(str(e))
                else:
                    st.button("Refresh")

st.subheader("Review")
c1, c2 = st.columns([2, 1])
with c1, st.form("review"):
    decision = st.radio("Decision", ["confirm", "correct", "inconclusive"], horizontal=True, format_func=nice)
    possible = causes_for(unit)
    cause = st.selectbox("Confirmed cause", possible, format_func=nice,
                         index=possible.index(report["hypotheses"][0]["cause"]) if report else 0)
    note = st.text_area("Inspection notes")
    reviewer = st.text_input("Reviewer", value="engineer")
    if st.form_submit_button("Save review"):
        mem.add_review(iid, decision, None if decision == "inconclusive" else cause, reviewer, note,
                       inv["investigation_id"] if inv else None)
        mem.commit()
        st.rerun()
with c2:
    for r in mem.reviews(iid):
        st.caption(f"{nice(r['decision'])}: {nice(r['confirmed_cause'] or '-')} by {r['reviewer']}")
    mode = st.selectbox("Investigate again with", ["full", "current_incident", "anomaly_profile", "threshold", "llm"])
    if st.button("Investigate"):
        with st.spinner("Investigating..."):
            investigate(cfg, mem, iid, baseline, mode=mode)
        st.rerun()
    if report:
        st.download_button("Download report", render_markdown(report, inc, inv), file_name=f"incident_{iid:04d}.md")
