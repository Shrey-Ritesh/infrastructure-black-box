"""Streamlit dashboard: plant overview, incident story with fix approval, and history.

Run:  ibb dashboard
"""

from __future__ import annotations

import datetime as dt
import sys
import time
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # allow `streamlit run` without install

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from ibb.agent.coordinator import investigate
from ibb.agent.report import render_markdown
from ibb.config import load_config
from ibb.dashboard.wording import (CHART_TITLES, KEY_SIGNALS, SHORT_NAMES, WHAT_IT_DOES, cause_title, clock, day, describe, indicator_name,
                                   is_ml, is_sensor_gap, nice, number, signal_name)
from ibb.investigation_tools.knowledge import FAULT_KB, causes_for, points_to
from ibb.memory.db import Memory
from ibb.pipeline import approve_fix, load_baseline
from ibb.schema import UNIT_NAMES, UNITS, asset_id, unit_of

INK, MUTED, RULE, BLUE, ORANGE = "#1c1d1f", "#5a5c60", "#d9d9d5", "#24506f", "#b8480f"     # for charts; the rest is in style.css
FONT = "SUSE, Segoe UI, Arial, sans-serif"
PHOTOS = {   # unit -> (what the photograph shows, author, licence, file page on Wikimedia Commons); all cropped
    "eaf": ("Electric arc furnace at work", "GMH", "CC BY-SA 3.0",
        "https://commons.wikimedia.org/wiki/File:Elektrolichtbogen-Ofen_Georgsmarienh%C3%BCtte_GmbH.JPG"),
    "lf": ("Liquid steel pouring from an electric furnace into a ladle", "Alfred T. Palmer", "Public domain",
        "https://commons.wikimedia.org/wiki/File:White-hot_steel_pours_like_water_from_a_35-ton_electric_furnace,_Allegheny_Ludlum_Steel_cropped.jpg"),
    "caster": ("Steel slab leaving a continuous caster", "European Coal and Steel Community", "CC BY-SA 4.0",
        "https://commons.wikimedia.org/wiki/File:ECSC_Financial_report_1979_S%C3%A9r%C3%A9mange_Coul%C3%A9e_continue.jpg"),
    "reheat": ("Glowing steel leaving a reheating furnace", "Adrian Tync", "CC BY-SA 4.0",
        "https://commons.wikimedia.org/wiki/File:Huta_Pok%C3%B3j_walcownia_2019_(2).jpg"),
    "mill": ("Red-hot steel in a rolling mill", "Adrian Tync", "CC BY-SA 4.0",
        "https://commons.wikimedia.org/wiki/File:Huta_Pok%C3%B3j_walcownia_2019_(4).jpg"),
    "utilities": ("Cooling fan seen from below", "beeveephoto", "CC BY-SA 2.0",
        "https://commons.wikimedia.org/wiki/File:Chiller_(19270066402).jpg"),
}

st.set_page_config(page_title="Steel Plant", layout="wide", initial_sidebar_state="collapsed")
st.html(Path(__file__).with_name("style.css"))


def photo(unit: str, shape: str) -> str:
    return f'<img src="app/static/{unit}-{shape}.webp" alt="{escape(PHOTOS[unit][0])}">'


@st.cache_resource
def _cfg():
    return load_config()


cfg = _cfg()


def open_incident(incident_id: int) -> None:
    st.session_state.goto = incident_id
    st.rerun()


# ------------------------------------------------------------------------- state of runs and incidents
def live_runs(mem: Memory) -> list[str]:
    """Newest first (the name ends with its start time)."""
    return sorted((e["experiment_id"] for e in mem.experiments(split="live")), key=lambda r: r[-15:], reverse=True)


def is_running(mem: Memory, eid: str) -> bool:
    """Not finished, the newest run, and still writing data (a closed terminal leaves a run unfinished)."""
    if mem.experiment(eid)["ended_at"] is not None or eid != next(iter(live_runs(mem)), None):
        return False
    files = [p for p in (Path(mem.path), Path(f"{mem.path}-wal")) if p.exists()]
    return time.time() - max(p.stat().st_mtime for p in files) < 150


def progress(mem: Memory, inc: dict) -> dict:
    """Where an incident is in its life: detected -> diagnosed -> fix approved -> recovered."""
    events = mem.events_by_ids(inc["event_ids"])
    inv = mem.latest_investigation(inc["incident_id"])
    cmds = [c for c in mem.commands(incident_id=inc["incident_id"]) if c["status"] != "rejected"]
    applied = bool(cmds) and all(c["status"] == "applied" for c in cmds)
    last = max((e.end_time or float("inf") for e in events), default=0.0)
    ended = mem.experiment(inc["experiment_id"])["ended_at"]
    # events still open when a run stops are cut off at its last minute: that is not a recovery
    recovered = last < (ended - 300 if ended else float("inf")) and (applied or inc["end_time"] is not None)
    title = f"Abnormal readings on the {UNIT_NAMES[unit_of(inc['asset_id'])].lower()}"
    if inv:
        cause = inv["report"]["hypotheses"][0]["cause"]
        signs = [e for e in events if points_to(e, cause)]
        title = cause_title(cause, [e for e in signs if not is_ml(e)] or signs)
        if inv["report"]["verdict"] != "diagnosed":
            title = f"Cause not certain, possibly {title[0].lower()}{title[1:]}"
    if recovered:
        state = ("ok", "Recovered")
    elif applied:
        state = ("wait", "Fix applied, checking")
    elif cmds:
        state = ("wait", "Fix in progress")
    else:
        state = ("bad", "Needs a decision" if inv else "Finding the cause")
    return {"events": events, "inv": inv, "cmds": cmds, "applied": applied, "recovered": recovered, "title": title,
            "state": state, "recovered_at": last if recovered else None}


# ------------------------------------------------------------------------- charts
def line_chart(wins, name: str, title: str, uom: str, scale: float = 1.0, lines=(), height: int = 230) -> go.Figure:
    """One signal over time. `lines` = [(value, label, color)] drawn as labelled reference lines."""
    y = [w.features.get(name, w.signals.get(name)) for w in wins]
    y = [None if v is None else v * scale for v in y]
    fig = go.Figure(go.Scatter(x=[dt.datetime.fromtimestamp(w.start) for w in wins], y=y, mode="lines",
                               line={"color": BLUE, "width": 2}, hovertemplate="%{x|%H:%M}<br>%{y:,.4~g} " + uom + "<extra></extra>"))
    for v, label, color in lines:
        fig.add_hline(y=v, line={"color": color, "width": 1, "dash": "dash"})
        fig.add_annotation(x=1.01, xref="paper", y=v, text=label, showarrow=False, xanchor="left", font={"size": 13, "color": INK})
    known = [v for v in y if v is not None] + [v for v, *_ in lines]
    lo, hi = (min(known), max(known)) if known else (0.0, 1.0)
    pad = max(0.08 * (hi - lo), 0.02 * max(abs(hi), abs(lo)), 0.05)
    fig.update_layout(title={"text": f"{title}{f' ({uom})' if uom else ''}", "font": {"size": 16, "color": INK, "family": FONT}, "x": 0, "xanchor": "left"},
                      height=height, margin={"l": 48, "r": 92 if lines else 12, "t": 38, "b": 28}, showlegend=False,
                      plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)", font={"color": MUTED, "size": 13, "family": FONT}, hovermode="x")
    fig.update_xaxes(showgrid=False, linecolor=RULE, tickformat="%H:%M", nticks=8)
    fig.update_yaxes(gridcolor="#e6e6e2", zeroline=False, range=[0 if lo >= 0 and lo - pad < 0 else lo - pad, hi + pad], nticks=5)
    return fig


def show(fig: go.Figure, key: str) -> None:
    st.plotly_chart(fig, width="stretch", theme=None, key=key, config={"displayModeBar": False})


def event_chart(mem: Memory, inc: dict, e) -> go.Figure:
    ended = mem.experiment(inc["experiment_id"])["ended_at"]
    stop = (e.end_time + 3600) if e.end_time else ended
    wins = mem.windows(inc["experiment_id"], inc["asset_id"], e.start_time - 3600, stop)
    name, uom = indicator_name(e)
    rule, normal = e.details["rule"], e.baseline_value
    if is_sensor_gap(e):
        return line_chart(wins, e.component, name, uom, height=380)
    if "ratio" in rule:
        return line_chart(wins, e.feature, name, "% of normal", 100.0 / normal, height=380,
                          lines=[(100.0, "Normal", MUTED), (100.0 * rule["ratio"], "Alarm limit", ORANGE)])
    sign = 1 if rule["direction"] == "high" else -1
    limit = rule["abs"] if "abs" in rule else normal + sign * rule["delta"]
    return line_chart(wins, e.feature, name, uom, lines=[(limit, "Alarm limit", ORANGE)], height=380)


# ------------------------------------------------------------------------- plant
def unit_panel(unit: str, wins, state: tuple[str, str]) -> str:
    rows = ""
    for sig, label, uom, dec in KEY_SIGNALS[unit][:2]:
        v = next((w.signals[sig] for w in reversed(wins) if w.signals.get(sig) is not None), None)
        rows += f'<div class="row"><span class="muted">{label}</span><span>{f"{number(v, dec)} {uom}" if v is not None else "–"}</span></div>'
    return (f'<div class="u"><div class="name">{SHORT_NAMES[unit]}</div><div class="muted">{WHAT_IT_DOES[unit]}</div>'
            f'<div class="state {state[0]}"><i></i>{escape(state[1])}</div>{rows}</div>')


def log_line(r: dict) -> str | None:
    d = r["data"]
    if r["event"] == "tap_end":
        return f"Arc furnace tapped {d['tapped_t']:.0f} t of steel at {d['tap_temp_c']:,.0f} °C"
    if r["event"] == "ladle_to_caster":
        return "Ladle sent to the caster"
    if r["event"] == "slab_cut":
        return f"Slab cut, {d['weight_t']:.1f} t"
    if r["event"] == "coil_complete":
        return f"Coil finished, {d['thickness_mm']:g} mm thick, {d['weight_t']:.1f} t"
    return None


def headline(inc: dict, p: dict) -> str:
    return (f'{UNIT_NAMES[unit_of(inc["asset_id"])]}. <span class="{p["state"][0]}">{p["state"][1]}.</span> '
            f'<span class="muted">First sign at {clock(inc["start_time"])}.</span>')


def open_button(inc: dict, p: dict, running: bool, main: bool = True) -> None:
    act = running and p["inv"] and not p["cmds"]
    if st.button("Review the fix" if act else "View incident", key=f"go-{inc['incident_id']}", type="primary" if act and main else "secondary"):
        open_incident(inc["incident_id"])


def plant_page() -> None:
    mem = Memory(cfg.db_path)
    try:
        runs = live_runs(mem)
        eid = runs[0] if runs else None
        running = bool(eid) and is_running(mem, eid)
        wins = {u: mem.windows(eid, asset_id(cfg.plant_id, u), limit=240) if eid else [] for u in UNITS}
        latest = max((w[-1].end for w in wins.values() if w), default=None)
        found = [(i, progress(mem, i)) for i in mem.incidents() if i["experiment_id"] == eid]
        # an incident stays on the overview until it has both recovered and closed
        shown = [(i, p) for i, p in found if not p["recovered"] or (running and i["end_time"] is None)]
        states = {unit_of(i["asset_id"]): p["state"] for i, p in reversed(shown)}

        rows = mem.process_events(eid, limit=100_000) if eid else []
        made = {k: sum(r["event"] == k for r in rows) for k in ("tap_end", "slab_cut", "coil_complete")}
        tonnes = sum(r["data"]["weight_t"] for r in rows if r["event"] == "coil_complete")
        kpis = [(made["tap_end"], "heats melted"), (made["slab_cut"], "slabs cast"), (made["coil_complete"], "coils rolled"),
                (f"{tonnes:,.0f} t", "steel rolled")]
        now = f"{day(latest)}, {clock(latest)} plant time" if latest else "Starting up" if running else "Start it with: ibb live"

        # the headline is the most urgent incident, or the state of the plant when there is none
        shown.sort(key=lambda x: (x[1]["state"][0] != "bad", -x[0]["incident_id"]))
        with st.container(key="pad-head"):
            left, right = st.columns([3, 2], gap="large", vertical_alignment="bottom")
            with left:
                if shown:
                    inc, p = shown[0]
                    st.html(f'<div class="big">{escape(p["title"])}</div><div class="sub">{headline(inc, p)}</div>')
                    open_button(inc, p, running)
                else:
                    st.html(f'<div class="big">{"Plant running normally" if running else "Plant stopped"}</div><div class="sub muted">{now}</div>')
            right.html('<div class="kpis">' + "".join(f'<div><b>{v}</b><span class="muted">{t}</span></div>' for v, t in kpis) + "</div>")
            for inc, p in shown[1:]:
                with st.container(key=f"also-{inc['incident_id']}"):
                    a, b = st.columns([5, 1], vertical_alignment="center")
                    a.html(f'<b>{escape(p["title"])}</b><br>{headline(inc, p)}')
                    with b:
                        open_button(inc, p, running, main=False)

        with st.container(key="pad-plant", gap=None):
            # separate from the readings, so the photographs are not redrawn at every refresh
            st.html(f'<div class="wall{" alert" if any(x[0] != "ok" for x in states.values()) else ""}">'
                    + "".join(f'<div class="{f"hit {states[u][0]}" if u in states else ""}">{photo(u, "tall")}</div>' for u in UNITS) + "</div>")
            normal = ("ok", "Normal") if running else ("off", "Stopped")
            st.html('<div class="units">' + "".join(unit_panel(u, wins[u], states.get(u, normal)) for u in UNITS) + "</div>")
        if latest is None:
            return

        with st.container(key="pad-trends"):
            left, right = st.columns([3, 1], gap="large")
            with left:
                st.markdown("### Last four hours")
                unit = st.segmented_control("Plant unit", UNITS, format_func=SHORT_NAMES.get, default="caster", key="trend_unit",
                                            label_visibility="collapsed") or "caster"
                for col, (sig, _, uom, _) in zip(st.columns(2), KEY_SIGNALS[unit]):
                    with col:
                        show(line_chart(wins[unit], sig, CHART_TITLES[sig], uom, height=270), f"trend-{sig}")
                with st.expander("All current readings"):
                    vals = [(*signal_name(k), v) for k, v in wins[unit][-1].signals.items()] if wins[unit] else []
                    st.dataframe(pd.DataFrame([{"Reading": n, "Value": number(v), "Unit": u} for n, u, v in vals]),
                                 width="stretch", hide_index=True)
            with right:
                st.markdown("### Plant log")
                log = [(r["ts"], x) for r in reversed(rows) if (x := log_line(r))][:7]
                st.html('<table class="log">' + "".join(f"<tr><td>{clock(t)}</td><td>{x}</td></tr>" for t, x in log) + "</table>")
    finally:
        mem.close()


# ------------------------------------------------------------------------- incident
def story(incident_id: int) -> None:
    mem = Memory(cfg.db_path)
    try:
        inc = mem.incident(incident_id)
        p = progress(mem, inc)
        report = p["inv"]["report"] if p["inv"] else None
        running = is_running(mem, inc["experiment_id"])
        fix = (report or {}).get("proposed_fix") or {}

        fixed = ("Applied" if p["applied"] else "In progress") if p["cmds"] else "Not approved" if p["recovered"] or not running else "Waiting"
        steps = [("Detected", clock(inc["start_time"]), True), ("Cause found", "Done" if report else "In progress", bool(report)),
                 ("Fix approved", fixed, bool(p["cmds"])),
                 ("Recovered", clock(p["recovered_at"]) if p["recovered"] else "Not yet" if running else "Not seen", p["recovered"])]
        waiting = next((i for i, x in enumerate(steps) if not x[2]), None) if running else None
        unit = unit_of(inc["asset_id"])
        st.html(f'<div class="case"><div class="text"><div><div class="big">{escape(p["title"])}</div>'
                f'<div class="sub muted">{UNIT_NAMES[unit]}, {day(inc["start_time"])}</div></div><div class="steps">'
                + "".join(f'<div class="step{" done" if d else (" now" if n == "Fix approved" else " next") if i == waiting else ""}"><b>{n}</b>{t}</div>' for i, (n, t, d) in enumerate(steps))
                + f'</div></div>{photo(unit, "wide")}</div>')

        with st.container(key="pad-story"):
            left, right = st.columns([2, 1], gap="large")
            with left:
                st.markdown("### What happened")
                lead = max(p["events"], key=lambda e: (not is_ml(e), not e.details["supporting"], not is_sensor_gap(e), e.score))
                worst = {}                                  # one line per finding, at its worst
                for e in [lead, *sorted(p["events"], key=lambda e: -e.score)]:
                    worst.setdefault((e.event_type, e.component), describe(e))
                first, *more = worst.values()
                st.html(f'<p class="lead">{escape(first)}</p>' + "".join(f'<p style="margin:.3rem 0 0">{escape(x)}</p>' for x in more[:3]))
                if lead.feature:
                    show(event_chart(mem, inc, lead), "lead")
            with right:
                if not report:
                    st.markdown("### Why")
                    st.write("The cause is being worked out. This takes about 20 minutes of plant time.")
                    return
                notes = list(report["caveats"])
                if report["verdict"] != "diagnosed":
                    notes.insert(0, "The evidence does not clearly point to one cause. Inspect before acting.")
                deciding = fix.get("commands") and not p["cmds"]       # warnings belong next to the approve button
                if fix.get("commands"):
                    with st.container(key="fix"):
                        text = fix["text"]
                        for e in p["events"]:
                            if "_" in e.component:
                                text = text.replace(e.component, f"the {signal_name(e.component)[0].lower()} sensor")
                        st.html(f'<span class="muted">Proposed fix</span><p class="lead">{escape(text)}</p>')
                        for c in notes if deciding else ():
                            st.write(c)
                        if p["recovered"]:
                            st.write("The fix was applied and readings are back to normal." if p["applied"]
                                     else "Readings returned to normal without a fix being approved here.")
                        elif p["applied"]:
                            st.write("The fix has been applied. Checking that readings return to normal.")
                        elif p["cmds"]:
                            st.write("Approved. The work takes about 15 minutes of plant time.")
                        elif not running:
                            st.write("The plant has stopped, so this fix can no longer be sent.")
                        elif st.button("Approve fix", type="primary", width="stretch"):
                            try:
                                approve_fix(mem, incident_id, "dashboard")
                                st.rerun(scope="fragment")
                            except ValueError as e:
                                st.error(str(e))
                st.markdown("### Why")
                top = report["hypotheses"][0]
                st.write(FAULT_KB[top["cause"]]["description"])
                same = [s for s in report["similar_incidents"] if s["confirmed_cause"] == top["cause"] and s["similarity"] >= 0.5]
                if same:
                    st.write(f"The same pattern was seen before in {'incident' if len(same) == 1 else 'incidents'} "
                             + ", ".join(str(s["incident_id"]) for s in same) + ", where this cause was confirmed.")
                ml = report.get("ml_prediction")
                if ml and ml["cause"] == top["cause"] and not all(is_ml(e) for e in p["events"]):
                    st.write(f"The ML classifier agrees ({ml['probabilities'][top['cause']]:.0%}).")
                if not deciding:
                    for c in notes:
                        st.write(c)
                st.markdown("### What to check")
                st.markdown("\n".join(f"- {x}" for x in report["recommended_inspections"]))
    finally:
        mem.close()


def incident_page() -> None:
    mem = Memory(cfg.db_path)
    incs = sorted(mem.incidents(), key=lambda i: -i["incident_id"])
    if not incs:
        st.subheader("No incidents yet")
        return
    labels = {i["incident_id"]: f"{i['incident_id']}. {SHORT_NAMES[unit_of(i['asset_id'])]}, {day(i['start_time'])} {clock(i['start_time'])}"
              for i in incs}
    if st.session_state.get("incident") not in labels:
        st.session_state.incident = next(iter(labels))
    iid = st.session_state.incident
    inc = mem.incident(iid)
    st.fragment(story, run_every=2 if is_running(mem, inc["experiment_id"]) else None)(iid)
    with st.container(key="pad-more"):
        incident_extras(mem, inc, labels)


def incident_extras(mem: Memory, inc: dict, labels: dict[int, str]) -> None:
    iid = inc["incident_id"]
    st.selectbox("Open another incident", list(labels), format_func=labels.get, key="incident", width=340)

    inv = mem.latest_investigation(iid)
    if inv is None:
        return
    report, unit = inv["report"], unit_of(inc["asset_id"])
    with st.expander("Engineer's review"):
        for r in mem.reviews(iid):
            st.write(f"{nice(r['decision'])}: {nice(r['confirmed_cause'] or 'no cause recorded')} ({r['reviewer']})")
        with st.form("review", border=False):
            names = {"confirm": "Cause is correct", "correct": "It was something else", "inconclusive": "Could not tell"}
            decision = st.radio("After inspection", list(names), horizontal=True, format_func=names.get)
            possible = causes_for(unit)
            first = report["hypotheses"][0]["cause"]
            cause = st.selectbox("Actual cause, if it was something else", possible, format_func=nice, index=possible.index(first))
            note = st.text_input("Notes")
            reviewer = st.text_input("Name", value="engineer")
            if st.form_submit_button("Save review"):
                mem.add_review(iid, decision, {"confirm": first, "correct": cause}.get(decision), reviewer, note, inv["investigation_id"])
                mem.commit()
                st.rerun()
    with st.expander("Technical details"):
        st.dataframe(pd.DataFrame([{"Start": clock(e.start_time), "End": clock(e.end_time) if e.end_time else "Active",
                                    "Finding": describe(e), "Times past limit": "–" if is_ml(e) else number(e.score, 1)}
                                   for e in mem.events_by_ids(inc["event_ids"])]), width="stretch", hide_index=True)
        st.dataframe(pd.DataFrame([{"Cause considered": nice(h["cause"]), "Match score": f"{h['confidence']:.0%}"}
                                   for h in report["hypotheses"]]), width="stretch", hide_index=True)
        a, b, c = st.columns([2, 1, 1], vertical_alignment="bottom")
        modes = {"full": "Rules and past incidents", "current_incident": "Rules only"}
        mode = a.selectbox("Investigate again using", list(modes), format_func=modes.get)
        if b.button("Investigate again", width="stretch"):
            with st.spinner("Investigating"):
                investigate(cfg, mem, iid, load_baseline(mem, inc["asset_id"]), mode=mode)
            st.rerun()
        c.download_button("Download report", render_markdown(report, inc, inv), file_name=f"incident_{iid:04d}.md", width="stretch")


# ------------------------------------------------------------------------- history
def history_page() -> None:
    mem = Memory(cfg.db_path)
    st.markdown("## Past incidents")
    incs = sorted(mem.incidents(), key=lambda i: -i["incident_id"])
    if not incs:
        st.write("No incidents yet.")
        return
    st.html('<span class="muted">Only causes confirmed by a person are used to diagnose new incidents.</span>')
    status = {"confirmed": "Cause confirmed", "corrected": "Cause corrected", "inconclusive": "Could not tell", "awaiting_review": "Waiting for review"}
    count = st.session_state.get("history_rows", 25)
    with st.container(key="rows", gap=None):
        for i in incs[:count]:
            unit = unit_of(i["asset_id"])
            with st.container(key=f"row-{i['incident_id']}"):
                b, c, d, e = st.columns([5, 3, 2, 2], vertical_alignment="center")
                title = nice(i["confirmed_cause"]) if i["confirmed_cause"] else progress(mem, i)["title"]
                if b.button(title, key=f"open-{i['incident_id']}", type="tertiary"):
                    open_incident(i["incident_id"])
                c.html(UNIT_NAMES[unit])
                d.html(f'<span class="muted">{day(i["start_time"])}, {clock(i["start_time"])}</span>')
                e.html(status.get(i["status"], "Open"))
    if len(incs) > count and st.button("Show older incidents"):
        st.session_state.history_rows = count + 25
        st.rerun()


# ------------------------------------------------------------------------- page
PAGES = ["Plant", "Incidents", "History"]
if "goto" in st.session_state:
    st.session_state.incident = st.session_state.pop("goto")
    st.session_state.view = "Incidents"
with st.container(key="topbar"):
    left, right = st.columns(2, vertical_alignment="center")
    left.title("Steel Plant", anchor=False)
    with right.container(horizontal_alignment="right"):
        view = st.segmented_control("Page", PAGES, default=None if "view" in st.session_state else "Plant", key="view",
                                    label_visibility="collapsed") or "Plant"

if view == "Plant":
    st.fragment(plant_page, run_every=2)()
elif view == "Incidents":
    incident_page()
else:
    with st.container(key="pad-history"):
        history_page()

st.html('<div class="foot">Simulated plant. All readings come from the simulator.<details><summary>Photographs of real steelworks and equipment, via Wikimedia Commons</summary>'
        + "<br>".join(f'{what}: <a href="{page}">{by}</a>, {lic}, cropped' for what, by, lic, page in PHOTOS.values()) + "</details></div>")
