"""Streamlit dashboard: live readings, trends with event markers, incident timeline,
evidence-linked report, similar cases and human review.

Run:  ibb dashboard     (or: streamlit run src/ibb/dashboard/app.py)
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
from ibb.investigation_tools.knowledge import CAUSES
from ibb.memory.db import Memory
from ibb.pipeline import load_detectors

st.set_page_config(page_title="Infrastructure Black Box", page_icon="⬛", layout="wide")

SENSORS = [  # (column, label, unit, baseline feature)
    ("vib_rms", "Vibration RMS", "g", "vib_rms_mean"),
    ("temp_c", "Temperature", "°C", "temp_c_mean"),
    ("current_a", "Current", "A", "current_a_mean"),
    ("rpm", "RPM", "rpm", "rpm_mean"),
]
EVENT_COLORS = {"vibration": "#d9822b", "current": "#7b5ea7", "temperature": "#c23b3b", "rpm": "#2b6cb0",
                "flow": "#2f855a", "multi": "#718096"}
STATUS_COLORS = {"awaiting_review": "#2b6cb0", "investigating": "#2b6cb0", "open": "#d9822b",
                 "confirmed": "#2f855a", "corrected": "#2f855a", "inconclusive": "#718096",
                 "awaiting_investigation": "#d9822b"}

st.markdown("""
<style>
.ibb-header {background:#16325c;color:#fff;padding:14px 20px;border-radius:8px;display:flex;
  justify-content:space-between;align-items:center;margin-bottom:12px}
.ibb-header b {font-size:1.15rem;letter-spacing:.04em}
.ibb-tile {border:1px solid rgba(128,128,128,.35);border-radius:8px;padding:10px 14px;height:100%}
.ibb-tile .k {font-size:.72rem;text-transform:uppercase;opacity:.7;letter-spacing:.05em}
.ibb-tile .v {font-size:1.15rem;font-weight:700}
.ibb-tile .s {font-size:.78rem;opacity:.8}
.ibb-chip {display:inline-block;padding:2px 8px;border-radius:10px;font-size:.75rem;color:#fff;margin-right:4px}
</style>""", unsafe_allow_html=True)


@st.cache_resource
def _ctx():
    cfg = load_config()
    return cfg, Memory(cfg.db_path)


cfg, mem = _ctx()
baseline, _ = load_detectors(cfg, mem, cfg.asset_id)


def fmt_ts(ts: float | None) -> str:
    return "-" if ts is None else dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def tile(col, key: str, value: str, status: str, color: str):
    col.markdown(f"<div class='ibb-tile'><div class='k'>{key}</div>"
                 f"<div class='v' style='color:{color}'>{value}</div><div class='s'>{status}</div></div>",
                 unsafe_allow_html=True)


def sensor_status(feature: str, value: float | None) -> tuple[str, str]:
    if value is None:
        return "No valid reading", "#718096"
    if baseline is None or feature not in baseline:
        return "No baseline yet", "#718096"
    z = baseline.z(feature, value)
    if abs(z) < 3:
        return "Within baseline", "#2f855a"
    return ("Above baseline" if z > 0 else "Below baseline") + f" (z={z:+.1f})", "#d9822b" if abs(z) < 8 else "#c23b3b"


def trend_figure(meas: list[dict], events, highlight_first: int | None = None, height: int = 560) -> go.Figure:
    df = pd.DataFrame(meas)
    fig = make_subplots(rows=4, cols=1, shared_xaxes=True, vertical_spacing=0.03,
                        subplot_titles=[f"{lab} ({u})" for _, lab, u, _ in SENSORS])
    if df.empty:
        return fig
    df["time"] = pd.to_datetime(df["ts"], unit="s")
    for i, (col, lab, unit, feat) in enumerate(SENSORS, 1):
        fig.add_trace(go.Scattergl(x=df["time"], y=df[col], mode="lines", name=lab, line=dict(width=1)), row=i, col=1)
        if baseline is not None and feat in baseline:
            mu, sd = baseline.stats[feat]
            fig.add_hline(y=mu, line=dict(color="gray", dash="dot", width=1), row=i, col=1)
    for e in events:
        if e.event_type == "multivariate_anomaly":
            continue
        row = {"vibration": 1, "temperature": 2, "current": 3, "rpm": 4}.get(e.sensor_name)
        if row is None:
            continue
        x0 = pd.to_datetime(e.start_time, unit="s")
        x1 = pd.to_datetime(e.end_time or df["ts"].max(), unit="s")
        color = EVENT_COLORS.get(e.sensor_name, "#718096")
        fig.add_vrect(x0=x0, x1=x1, fillcolor=color, opacity=0.12, line_width=0, row=row, col=1)
        if e.event_id == highlight_first:
            for r in range(1, 5):
                fig.add_vline(x=x0, line=dict(color="#d9822b", dash="dash", width=1.5), row=r, col=1)
            fig.add_annotation(x=x0, y=1, yref="paper", text=f"First anomaly E{e.event_id}", showarrow=False,
                               font=dict(color="#d9822b", size=11), xanchor="left")
    fig.update_layout(height=height, showlegend=False, margin=dict(l=10, r=10, t=30, b=10))
    return fig


def timeline_figure(events, t0: float, first_id: int | None) -> go.Figure:
    rows = []
    for e in events:
        rows.append({"label": f"E{e.event_id} {e.event_type}", "start": pd.to_datetime(e.start_time, unit="s"),
                     "end": pd.to_datetime((e.end_time or e.start_time + 5) + 0.01, unit="s"), "sensor": e.sensor_name,
                     "first": e.event_id == first_id})
    fig = go.Figure()
    for r in rows:
        fig.add_trace(go.Scatter(x=[r["start"], r["end"]], y=[r["label"]] * 2, mode="lines+markers",
                                 line=dict(width=10 if r["first"] else 7, color=EVENT_COLORS.get(r["sensor"], "#718096")),
                                 marker=dict(size=6), hovertext=r["label"], showlegend=False))
    fig.update_yaxes(autorange="reversed")
    fig.update_layout(height=max(180, 36 * len(rows) + 60), margin=dict(l=10, r=10, t=10, b=10))
    return fig


# ------------------------------------------------------------------------- sidebar
st.sidebar.title("Infrastructure Black Box")
view = st.sidebar.radio("View", ["Incident investigation", "Live monitor", "History & memory"])
incidents = mem.incidents()

# ------------------------------------------------------------------------- live view
if view == "Live monitor":
    exps = mem.experiments()
    if not exps:
        st.info("No data yet. Run `ibb demo`, `ibb simulate --realtime` or `ibb record`.")
        st.stop()
    exp_ids = [e["experiment_id"] for e in reversed(exps)]
    eid = st.sidebar.selectbox("Experiment", exp_ids)
    window_min = st.sidebar.slider("Window (minutes)", 1, 30, 10)
    auto = st.sidebar.checkbox("Auto-refresh (2 s)", value=False)
    latest = mem.latest_measurement(cfg.asset_id)
    st.markdown(f"<div class='ibb-header'><b>INFRASTRUCTURE BLACK BOX</b><span>{cfg.asset_id} • live • "
                f"{fmt_ts(latest['ts']) if latest else '-'}</span></div>", unsafe_allow_html=True)
    cols = st.columns(5)
    for c, (col, lab, unit, feat) in zip(cols, SENSORS):
        v = latest.get(col) if latest else None
        status, color = sensor_status(feat, v)
        tile(c, lab, "-" if v is None else f"{v:.3g} {unit}", status, color)
    open_inc = [i for i in incidents if i["status"] in ("open", "investigating", "awaiting_investigation")]
    tile(cols[4], "Status", "Incident open" if open_inc else "Monitoring",
         f"{len(open_inc)} open incident(s)", "#d9822b" if open_inc else "#2f855a")
    exp = mem.experiment(eid)
    t1 = exp["ended_at"] or (latest["ts"] if latest else time.time())
    meas = mem.measurements(eid, t1 - window_min * 60, None, max_points=3000)
    st.plotly_chart(trend_figure(meas, mem.events(eid, t0=t1 - window_min * 60)), width="stretch")
    if auto:
        time.sleep(2)
        st.rerun()
    st.stop()

# ------------------------------------------------------------------------- history view
if view == "History & memory":
    st.header("Infrastructure Memory")
    rows = []
    for i in incidents:
        inv = mem.latest_investigation(i["incident_id"])
        top = sorted(inv["report"]["hypotheses"], key=lambda h: h["rank"])[0] if inv else None
        rows.append({"incident": i["incident_id"], "start": fmt_ts(i["start_time"]), "status": i["status"],
                     "severity": i["severity"], "events": len(i["event_ids"]),
                     "sequence": " → ".join(i.get("signature", {}).get("sequence", [])[:5]),
                     "AI leading hypothesis": top["cause"] if top else None,
                     "verdict": inv["verdict"] if inv else None, "confirmed cause": i["confirmed_cause"]})
    st.subheader("Incidents")
    st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
    st.caption("AI hypotheses and human-confirmed causes are stored separately; only confirmed causes are used "
               "as historical evidence.")
    st.subheader("Maintenance log")
    st.dataframe(pd.DataFrame(mem.maintenance(cfg.asset_id, limit=100)), width="stretch", hide_index=True)
    with st.form("maint"):
        st.write("Add maintenance / technician note")
        note = st.text_input("Note")
        action = st.text_input("Action taken")
        outcome = st.text_input("Outcome")
        if st.form_submit_button("Add") and note:
            mem.add_maintenance(cfg.asset_id, note, action, outcome, author="dashboard")
            mem.commit()
            st.success("Saved")
            st.rerun()
    st.stop()

# ------------------------------------------------------------------------- incident view
if not incidents:
    st.info("No incidents yet. Try `ibb demo` to build a demonstration database.")
    st.stop()

labels = {i["incident_id"]: f"#{i['incident_id']} • {fmt_ts(i['start_time'])} • {i['status']}" for i in incidents}
iid = st.sidebar.selectbox("Incident", list(labels), format_func=labels.get)
inc = mem.incident(iid)
events = mem.events_by_ids(inc["event_ids"])
inv = mem.latest_investigation(iid)
report = inv["report"] if inv else None
first_machine = next((e for e in events if not e.is_data_quality and e.event_type != "multivariate_anomaly"), None)

st.markdown(f"<div class='ibb-header'><b>INFRASTRUCTURE BLACK BOX</b><span>{inc['asset_id']} • Incident "
            f"#{iid:03d} • {fmt_ts(inc['start_time'])}</span></div>", unsafe_allow_html=True)

# tiles: value at the end of the incident vs baseline
end_wins = mem.windows(inc["experiment_id"], (inc["end_time"] or inc["start_time"]) - 30, inc["end_time"])
last_feats = end_wins[-1].features if end_wins else {}
cols = st.columns(5)
for c, (col, lab, unit, feat) in zip(cols, SENSORS):
    v = last_feats.get(feat)
    status, color = sensor_status(feat, v)
    tile(c, lab, "-" if v is None else f"{v:.3g} {unit}", status, color)
tile(cols[4], "Status", inc["status"].replace("_", " ").title(),
     f"severity: {inc['severity']}", STATUS_COLORS.get(inc["status"], "#2b6cb0"))
st.write("")

left, right = st.columns([3, 2])
with left:
    st.subheader("Sensor trends & event markers")
    pre = st.slider("Seconds before incident", 0, 900, 180, step=30)
    meas = mem.measurements(inc["experiment_id"], inc["start_time"] - pre, inc["end_time"], max_points=4000)
    st.plotly_chart(trend_figure(meas, events, first_machine.event_id if first_machine else None),
                    width="stretch")

with right:
    st.subheader("AI investigation report")
    if not report:
        st.warning("Not investigated yet.")
    else:
        hyps = sorted(report["hypotheses"], key=lambda h: h["rank"])
        top = hyps[0]
        verdict_color = "#2f855a" if report["verdict"] == "diagnosed" else "#718096"
        st.markdown(f"<span class='ibb-chip' style='background:{verdict_color}'>{report['verdict'].upper()}</span>"
                    f"<span class='ibb-chip' style='background:#4a5568'>{inv['mode']} • {inv['model_version']}</span>",
                    unsafe_allow_html=True)
        st.markdown(f"**Leading hypothesis: {top['cause'].replace('_', ' ')}** — confidence {top['confidence']:.2f}")
        st.write(report["summary"])
        for h in hyps:
            with st.expander(f"{h['rank']}. {h['cause']} — {h['confidence']:.2f}", expanded=h["rank"] == 1):
                st.markdown("**Supporting:** " + (", ".join(f"E{e}" for e in h["supporting_event_ids"]) or "none"))
                st.markdown("**Contradicting:** " + (", ".join(f"E{e}" for e in h["contradicting_event_ids"]) or "none"))
                st.caption(h["reasoning"])
        if report.get("similar_incidents"):
            st.markdown("**Similar confirmed incidents**")
            for s in report["similar_incidents"]:
                st.markdown(f"- #{s['incident_id']} (similarity {s['similarity']:.2f}): {s['confirmed_cause']}")
        st.markdown("**Recommended inspections** _(recommendations for a technician, not automated commands)_")
        for x in report.get("recommended_inspections", []):
            st.markdown(f"- {x}")
        if report.get("missing_evidence"):
            st.markdown("**Evidence that would separate the remaining hypotheses**")
            for x in report["missing_evidence"]:
                st.markdown(f"- {x}")
        for c in report.get("caveats", []):
            st.caption(f"⚠ {c}")

st.subheader("Incident timeline")
if events:
    st.markdown(" → ".join(f"**{dt.datetime.fromtimestamp(e.start_time).strftime('%H:%M:%S')}** "
                           f"{e.event_type.replace('_', ' ')}" for e in events if e.event_type != "multivariate_anomaly"))
    st.plotly_chart(timeline_figure(events, inc["start_time"], first_machine.event_id if first_machine else None),
                    width="stretch")
    with st.expander("Event records (evidence)"):
        st.dataframe(pd.DataFrame([{
            "event": f"E{e.event_id}", "start": fmt_ts(e.start_time), "end": fmt_ts(e.end_time), "type": e.event_type,
            "sensor": e.sensor_name, "feature": e.feature, "observed": e.observed_value, "baseline": e.baseline_value,
            "deviation": e.deviation, "detector": e.detector, "quality": e.quality_flag, "windows": len(e.window_ids),
        } for e in events]), width="stretch", hide_index=True)
        ev_pick = st.selectbox("Inspect feature windows of event", [e.event_id for e in events],
                               format_func=lambda x: f"E{x}")
        ev = next(e for e in events if e.event_id == ev_pick)
        wins = mem.windows_by_ids(ev.window_ids)
        st.dataframe(pd.DataFrame([{"window_id": w.window_id, "start": fmt_ts(w.start), ev.feature: w.features.get(ev.feature),
                                    "low_quality": w.quality.get("low_quality")} for w in wins]),
                     width="stretch", hide_index=True)

st.subheader("Human review")
c1, c2 = st.columns([2, 1])
with c1:
    with st.form("review"):
        decision = st.radio("Decision", ["confirm", "correct", "inconclusive"], horizontal=True,
                            format_func={"confirm": "Confirm diagnosis", "correct": "Correct diagnosis",
                                         "inconclusive": "Mark inconclusive"}.get)
        default_cause = sorted(report["hypotheses"], key=lambda h: h["rank"])[0]["cause"] if report else CAUSES[0]
        cause = st.selectbox("Confirmed cause (after physical inspection)", CAUSES, index=CAUSES.index(default_cause))
        note = st.text_area("Inspection notes")
        action = st.text_input("Maintenance action taken (optional)")
        reviewer = st.text_input("Reviewer", value="technician")
        if st.form_submit_button("Submit review"):
            try:
                mem.add_review(iid, decision, None if decision == "inconclusive" else cause, reviewer, note,
                               inv["investigation_id"] if inv else None)
                if action:
                    mem.add_maintenance(cfg.asset_id, note, action, "", iid, reviewer)
                mem.commit()
                st.success("Review stored - future investigations can retrieve this verified outcome.")
                st.rerun()
            except ValueError as e:
                st.error(str(e))
    prev = mem.reviews(iid)
    if prev:
        st.caption("Previous reviews: " + "; ".join(f"{r['decision']} ({r['confirmed_cause'] or '-'}) by {r['reviewer']}"
                                                   for r in prev))
with c2:
    mode = st.selectbox("Re-investigate with", ["full", "current_incident", "anomaly_profile", "threshold", "llm"])
    if st.button("Run investigation"):
        with st.spinner("Investigating..."):
            investigate(cfg, mem, iid, baseline, mode=mode)
        st.rerun()
    if report:
        st.download_button("Export report (Markdown)", render_markdown(report, inc, inv),
                           file_name=f"incident_{iid:04d}.md")
        with st.expander("Tool trace"):
            st.json(inv["tool_trace"])
