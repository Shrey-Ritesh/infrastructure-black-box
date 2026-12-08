"""Deterministic investigator: follows the investigation protocol with the bounded tools.

Works offline and always gives the same answer. `mode` selects the ablation level:

  threshold        - the event furthest past its limit decides (alarm list only)
  anomaly_profile  - all events against the knowledge base, no time order, no history
  current_incident - + which event came first
  full             - + similar confirmed past incidents
"""

from __future__ import annotations

from ..investigation_tools.knowledge import FAULT_KB, ML_PREFIX, causes_for
from ..investigation_tools.tools import InvestigationTools
from ..schema import UNIT_NAMES

MODES = ("threshold", "anomaly_profile", "current_incident", "full")


def _describe(ev: dict) -> str:
    if ev["event_type"].startswith(ML_PREFIX):
        return (f"ML classifier recognised {ev['event_type'].removeprefix(ML_PREFIX).replace('_', ' ')}"
                + (f" ({ev['component']})" if ev["component"] else "") + f", probability {ev['peak_value']:.0%}")
    s = ev["event_type"].replace("_", " ") + (f" ({ev['component']})" if ev["component"] else "")
    if ev["event_type"] in ("sensor_frozen", "sensor_dropout"):
        return s
    s += f": {ev['indicator']} = {ev['peak_value']}"
    return s + (f", normally {ev['normal_value']}" if ev["normal_value"] is not None else "")


def investigate_deterministic(tools: InvestigationTools, incident_id: int, mode: str, min_conf: float,
                              min_margin: float) -> dict:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    overview = tools.call("get_incident_overview", {"incident_id": incident_id})
    events = tools.call("get_incident_timeline", {"incident_id": incident_id})["events"]
    report = {"incident_id": incident_id, "similar_incidents": [], "missing_evidence": [], "caveats": [],
              "timeline": [{"event_id": e["event_id"], "t_offset_min": e["t_offset_min"], "description": _describe(e)}
                           for e in events]}

    if mode == "threshold":
        worst = max(events, key=lambda e: e["times_limit"])
        causes = causes_for(overview["unit"])
        cause = max(causes, key=lambda c: FAULT_KB[c]["expected"].get(worst["event_type"], 0.0))
        return {**report, "verdict": "diagnosed", "summary": f"Largest alarm is {worst['event_type']} [E{worst['event_id']}].",
                "hypotheses": [{"cause": cause, "rank": 1, "confidence": 1.0, "supporting_event_ids": [worst["event_id"]],
                                "contradicting_event_ids": [], "reasoning": "largest single alarm only"}],
                "recommended_inspections": FAULT_KB[cause]["inspection"],
                "caveats": ["Baseline method: no combined evidence, time order or history."]}

    context = tools.call("get_process_context", {"incident_id": incident_id})
    ev = tools.call("evaluate_hypotheses", {"incident_id": incident_id, "use_temporal_order": mode != "anomaly_profile",
                                            "use_history": mode == "full"})
    hyps = ev["hypotheses"][:4]
    top, second = hyps[0], (hyps[1] if len(hyps) > 1 else None)
    margin = top["confidence"] - (second["confidence"] if second else 0.0)
    inconclusive = top["confidence"] < min_conf or margin < min_margin

    first = events[0]
    parts = [f"{UNIT_NAMES[overview['unit']]}: {len(events)} abnormal event(s). First sign: {_describe(first)} [E{first['event_id']}]."]
    if inconclusive:
        parts.append("The evidence does not clearly point to one cause.")
        report["missing_evidence"] = [FAULT_KB[h["cause"]]["inspection"][0] for h in hyps[:2]]
    else:
        parts.append(FAULT_KB[top["cause"]]["description"])
    if ev["similar_incidents"]:
        best = ev["similar_incidents"][0]
        parts.append(f"Most similar confirmed incident: #{best['incident_id']} ({best['confirmed_cause'].replace('_', ' ')}, "
                     f"similarity {best['similarity']:.2f}).")
    others = sorted({f"{o['unit']} ({o['event_type'].replace('_', ' ')})" for o in context["abnormal_on_other_units"]})
    if others:
        report["caveats"].append("Also abnormal around the same time: " + ", ".join(others) + ".")
    return {
        **report,
        "verdict": "inconclusive" if inconclusive else "diagnosed",
        "summary": " ".join(parts),
        "hypotheses": [{"cause": h["cause"], "rank": i, "confidence": h["confidence"],
                        "supporting_event_ids": h["supporting_event_ids"],
                        "contradicting_event_ids": h["contradicting_event_ids"],
                        "reasoning": "; ".join(h["checks"]) or "no matching evidence"} for i, h in enumerate(hyps, 1)],
        "similar_incidents": [{k: s[k] for k in ("incident_id", "similarity", "confirmed_cause")}
                              for s in ev["similar_incidents"]],
        "recommended_inspections": list(FAULT_KB[top["cause"]]["inspection"]),
    }
