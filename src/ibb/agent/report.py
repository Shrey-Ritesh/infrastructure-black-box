"""Investigation report schema, validation (anti-hallucination checks) and Markdown rendering."""

from __future__ import annotations

import datetime as dt
from typing import Any

from ..investigation_tools.knowledge import CAUSES, causes_for
from ..memory.db import Memory
from ..schema import UNIT_NAMES, unit_of

REPORT_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "incident_id": {"type": "integer"},
        "verdict": {"type": "string", "enum": ["diagnosed", "inconclusive"]},
        "summary": {"type": "string", "description": "2-4 sentences. Factual statements must reference event IDs like [E12]."},
        "timeline": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"event_id": {"type": "integer"}, "t_offset_min": {"type": "number"},
                               "description": {"type": "string"}},
                "required": ["event_id", "t_offset_min", "description"],
                "additionalProperties": False,
            },
        },
        "hypotheses": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "cause": {"type": "string", "enum": list(CAUSES)},
                    "rank": {"type": "integer"},
                    "confidence": {"type": "number", "description": "0-1"},
                    "supporting_event_ids": {"type": "array", "items": {"type": "integer"}},
                    "contradicting_event_ids": {"type": "array", "items": {"type": "integer"}},
                    "reasoning": {"type": "string"},
                },
                "required": ["cause", "rank", "confidence", "supporting_event_ids", "contradicting_event_ids", "reasoning"],
                "additionalProperties": False,
            },
        },
        "similar_incidents": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"incident_id": {"type": "integer"}, "similarity": {"type": "number"},
                               "confirmed_cause": {"type": "string"}},
                "required": ["incident_id", "similarity", "confirmed_cause"],
                "additionalProperties": False,
            },
        },
        "recommended_inspections": {"type": "array", "items": {"type": "string"}},
        "missing_evidence": {"type": "array", "items": {"type": "string"}},
        "caveats": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["incident_id", "verdict", "summary", "timeline", "hypotheses", "similar_incidents",
                 "recommended_inspections", "missing_evidence", "caveats"],
    "additionalProperties": False,
}


def validate_report(report: dict, mem: Memory, incident_id: int, min_conf: float, min_margin: float,
                    allowed_history_ids: set[int] | None = None) -> tuple[dict, list[str], list[str]]:
    """Check every reference against Infrastructure Memory.

    Returns (possibly corrected report, errors, warnings). Errors = must be fixed (e.g. cited event
    does not exist in this incident). Warnings = automatically corrected (e.g. overconfident verdict).
    """
    errors: list[str] = []
    warnings: list[str] = []
    inc = mem.incident(incident_id)
    if inc is None:
        return report, [f"incident {incident_id} does not exist"], []
    valid_events = set(inc["event_ids"])
    possible = causes_for(unit_of(inc["asset_id"]))

    if report.get("incident_id") != incident_id:
        errors.append(f"incident_id must be {incident_id}")
    for item in report.get("timeline", []):
        if item.get("event_id") not in valid_events:
            errors.append(f"timeline cites event {item.get('event_id')} which is not part of incident {incident_id}")
    hyps = report.get("hypotheses", [])
    if not hyps:
        errors.append("at least one hypothesis is required (use verdict 'inconclusive' if unsure)")
    ranks = [h.get("rank") for h in hyps]
    if sorted(ranks) != list(range(1, len(hyps) + 1)):
        errors.append(f"hypothesis ranks must be 1..{len(hyps)} without gaps, got {ranks}")
    for h in hyps:
        if h.get("cause") not in possible:
            errors.append(f"{h.get('cause')!r} is not a possible cause on this unit; use one of {possible}")
        c = h.get("confidence")
        if not isinstance(c, (int, float)) or not 0 <= c <= 1:
            errors.append(f"confidence for {h.get('cause')} must be within [0,1]")
        for key in ("supporting_event_ids", "contradicting_event_ids"):
            bad = [e for e in h.get(key, []) if e not in valid_events]
            if bad:
                errors.append(f"{h.get('cause')}: {key} cites events {bad} not in incident {incident_id}")
        if h.get("rank") == 1 and report.get("verdict") == "diagnosed" and not h.get("supporting_event_ids"):
            errors.append("the leading diagnosis must cite at least one supporting event")
    for s in report.get("similar_incidents", []):
        other = mem.incident(s.get("incident_id", -1))
        if other is None or other["incident_id"] == incident_id:
            errors.append(f"similar incident {s.get('incident_id')} does not exist")
        elif allowed_history_ids is not None and other["incident_id"] not in allowed_history_ids:
            errors.append(f"similar incident {s.get('incident_id')} was not returned by find_similar_incidents")
        elif other["confirmed_cause"] and s.get("confirmed_cause") != other["confirmed_cause"]:
            errors.append(f"similar incident {other['incident_id']} confirmed cause is {other['confirmed_cause']}, "
                          f"not {s.get('confirmed_cause')}")

    # uncertainty policy: weak or close calls must be reported as inconclusive
    if hyps and not errors:
        ordered = sorted(hyps, key=lambda h: h["rank"])
        top = ordered[0]["confidence"]
        second = ordered[1]["confidence"] if len(ordered) > 1 else 0.0
        if report.get("verdict") == "diagnosed" and (top < min_conf or top - second < min_margin):
            report["verdict"] = "inconclusive"
            msg = (f"Verdict downgraded to inconclusive by policy: top confidence {top:.2f} "
                   f"(min {min_conf}), margin {top - second:.2f} (min {min_margin}).")
            report.setdefault("caveats", []).append(msg)
            warnings.append(msg)
    return report, errors, warnings


def _fmt_ts(ts: float | None) -> str:
    if ts is None:
        return "-"
    return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def render_markdown(report: dict, inc: dict, inv_meta: dict[str, Any]) -> str:
    L = [f"# Incident #{inc['incident_id']} - investigation report", ""]
    L += [f"- **Plant unit:** {UNIT_NAMES[unit_of(inc['asset_id'])]}",
          f"- **Window:** {_fmt_ts(inc['start_time'])} -> {_fmt_ts(inc['end_time']) if inc['end_time'] else 'still active'} (simulated time)",
          f"- **Trigger:** {inc['trigger']}",
          f"- **Verdict:** {report['verdict'].upper()}",
          f"- **Investigator:** {inv_meta.get('mode')} ({inv_meta.get('model_version')})",
          f"- **Status:** {inc['status']}", ""]
    L += ["## Summary", "", report.get("summary", ""), ""]
    L += ["## Timeline", "", "| t (min) | Event | Description |", "|---:|---|---|"]
    for t in report.get("timeline", []):
        L.append(f"| {t['t_offset_min']:.0f} | E{t['event_id']} | {t['description']} |")
    L += ["", "## Ranked hypotheses", ""]
    for h in sorted(report.get("hypotheses", []), key=lambda h: h["rank"]):
        sup = ", ".join(f"E{e}" for e in h["supporting_event_ids"]) or "none"
        con = ", ".join(f"E{e}" for e in h["contradicting_event_ids"]) or "none"
        L += [f"{h['rank']}. **{h['cause']}** - confidence {h['confidence']:.2f}",
              f"   - Supporting: {sup}", f"   - Contradicting: {con}", f"   - {h['reasoning']}"]
    if report.get("similar_incidents"):
        L += ["", "## Similar confirmed incidents", ""]
        for s in report["similar_incidents"]:
            L.append(f"- Incident #{s['incident_id']} (similarity {s['similarity']:.2f}): {s['confirmed_cause']}")
    L += ["", "## Recommended inspections", ""]
    L += [f"- {x}" for x in report.get("recommended_inspections", [])] or ["- none"]
    if ml := report.get("ml_prediction"):
        L += ["", "## ML classifier (second opinion)", ""]
        L += [f"- {c.replace('_', ' ')}: {p:.0%}" for c, p in list(ml["probabilities"].items())[:3]]
    if report.get("proposed_fix", {}).get("commands"):
        L += ["", "## Proposed fix (needs human approval)", "", f"- {report['proposed_fix']['text']}"]
    if report.get("missing_evidence"):
        L += ["", "## Missing evidence / next measurements", ""] + [f"- {x}" for x in report["missing_evidence"]]
    if report.get("caveats"):
        L += ["", "## Caveats", ""] + [f"- {x}" for x in report["caveats"]]
    L += ["", "_Hypotheses are not verified causes. Temporal order is evidence, not proof of causation. "
              "A human must confirm, correct or mark this diagnosis inconclusive._", ""]
    return "\n".join(L)
