"""Deterministic investigator: follows the investigation protocol with the bounded tools, no LLM.

Always available (offline, reproducible), and used as the evaluation reference and as the
fallback when the LLM is unavailable. Its `mode` selects the ablation level:

  threshold        - largest single-sensor deviation mapped to a cause (alerts only)
  anomaly_profile  - cross-sensor deviation profile + KB, no temporal order, no history
  current_incident - full KB incl. temporal order, current incident only (no history)
  full             - current_incident + similar confirmed historical cases
"""

from __future__ import annotations

from ..investigation_tools.knowledge import FAULT_KB
from ..investigation_tools.tools import InvestigationTools

MODES = ("threshold", "anomaly_profile", "current_incident", "full")

THRESHOLD_MAP = {
    "vib_rms_mean": "mechanical_imbalance",
    "vib_crest": "loose_mounting",
    "current_a_mean": "increased_load",
    "temp_c_slope": "increased_load",
    "rpm_mean": "increased_load",
    "rpm_cv": "loose_mounting",
    "flow_lpm_mean": "restricted_flow",
}


def _describe(ev: dict) -> str:
    dev = ev.get("deviation")
    base = ev.get("baseline_value")
    s = f"{ev['event_type'].replace('_', ' ')} on {ev['sensor']}"
    if ev["detector"].startswith("iforest"):
        return s + f" sensors: isolation-forest score {ev['observed_value']} (threshold {base})"
    if base is not None and ev.get("observed_value") is not None:
        s += f": {ev['feature']} {ev['observed_value']} vs baseline {base}"
    elif ev.get("observed_value") is not None:
        s += f": {ev['feature']} = {ev['observed_value']}"
    if dev is not None and ev["event_type"] not in ("sensor_dropout",):
        s += f" (deviation {dev})"
    return s


def investigate_deterministic(tools: InvestigationTools, incident_id: int, mode: str, min_conf: float,
                              min_margin: float) -> dict:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    overview = tools.call("get_incident_overview", {"incident_id": incident_id})
    timeline = tools.call("get_incident_timeline", {"incident_id": incident_id})
    health = tools.call("check_sensor_health", {"incident_id": incident_id})
    events = timeline["events"]
    tl = [{"event_id": e["event_id"], "t_offset_s": e["t_offset_s"], "description": _describe(e)} for e in events]
    caveats: list[str] = []
    if health["suspect_channels"]:
        caveats.append(f"Suspect sensor channels: {', '.join(health['suspect_channels'])}; "
                       "evidence from them is not treated as machine evidence.")

    if mode == "threshold":
        sig = tools._signature(tools._incident(incident_id))
        prof = {k: v for k, v in sig.get("profile", {}).items() if k in THRESHOLD_MAP}
        if any(e["event_type"].startswith("sensor_") for e in events):
            cause = "sensor_fault"
        elif prof:
            cause = THRESHOLD_MAP[max(prof, key=lambda k: abs(prof[k]))]
        else:
            cause = "mechanical_imbalance"
        sup = [e["event_id"] for e in events]
        report = {
            "incident_id": incident_id, "verdict": "diagnosed",
            "summary": f"Threshold baseline: largest deviation maps to {cause}.",
            "timeline": tl,
            "hypotheses": [{"cause": cause, "rank": 1, "confidence": 1.0, "supporting_event_ids": sup,
                            "contradicting_event_ids": [], "reasoning": "largest single-feature deviation (threshold alerts only)"}],
            "similar_incidents": [], "recommended_inspections": FAULT_KB[cause]["inspection"],
            "missing_evidence": [], "caveats": ["Baseline method: no temporal reasoning, no history."],
        }
        return report

    similar = {"similar": []}
    maint = {"maintenance": []}
    if mode == "full":
        similar = tools.call("find_similar_incidents", {"incident_id": incident_id, "k": 5})
        maint = tools.call("get_maintenance_history", {"incident_id": incident_id, "limit": 10})
    ev = tools.call("evaluate_hypotheses", {"incident_id": incident_id,
                                            "use_temporal_order": mode in ("current_incident", "full"),
                                            "use_history": mode == "full"})
    hyps = ev["hypotheses"][:4]
    for h in hyps:
        kb = FAULT_KB[h["cause"]]
        h["reasoning"] = kb["description"] + " Checks: " + "; ".join(h["checks"][:6])
    top = hyps[0]
    second = hyps[1] if len(hyps) > 1 else None
    margin = top["confidence"] - (second["confidence"] if second else 0.0)
    inconclusive = top["confidence"] < min_conf or margin < min_margin
    first_id = timeline.get("earliest_machine_event_id")
    first_ev = next((e for e in events if e["event_id"] == first_id), None)

    sensors = [x for x in overview["sensors_involved"] if x != "multi"]
    parts = [f"{overview['n_events']} events across {', '.join(sensors)}."]
    if first_ev:
        parts.append(f"Earliest machine-level deviation: {first_ev['event_type']} [E{first_ev['event_id']}].")
    if inconclusive:
        parts.append(f"Evidence does not clearly separate {top['cause']} ({top['confidence']:.2f})"
                     + (f" from {second['cause']} ({second['confidence']:.2f})." if second else "."))
    else:
        parts.append(f"Leading hypothesis: {top['cause']} (confidence {top['confidence']:.2f}), supported by "
                     + ", ".join(f"[E{i}]" for i in top["supporting_event_ids"][:5]) + ".")
    if similar["similar"]:
        best = similar["similar"][0]
        parts.append(f"Most similar confirmed incident #{best['incident_id']} (sim {best['similarity']:.2f}) "
                     f"was {best['confirmed_cause']}.")

    inspections = list(FAULT_KB[top["cause"]]["inspection"])
    if second and inconclusive:
        inspections += FAULT_KB[second["cause"]]["inspection"][:1]
    missing = ev.get("disambiguation_suggestions", []) if inconclusive else []
    if maint["maintenance"]:
        caveats.append(f"{len(maint['maintenance'])} prior maintenance records reviewed.")

    return {
        "incident_id": incident_id,
        "verdict": "inconclusive" if inconclusive else "diagnosed",
        "summary": " ".join(parts),
        "timeline": tl,
        "hypotheses": [{"cause": h["cause"], "rank": i, "confidence": h["confidence"],
                        "supporting_event_ids": h["supporting_event_ids"],
                        "contradicting_event_ids": h["contradicting_event_ids"], "reasoning": h["reasoning"]}
                       for i, h in enumerate(hyps, 1)],
        "similar_incidents": [{"incident_id": s["incident_id"], "similarity": s["similarity"],
                               "confirmed_cause": s["confirmed_cause"]} for s in similar["similar"][:5]],
        "recommended_inspections": inspections,
        "missing_evidence": missing,
        "caveats": caveats,
    }
