"""Bounded, read-only investigation tools.

These are the ONLY ways the investigator (deterministic or LLM) can see data. They return
structured evidence with IDs, never raw high-frequency samples, and they never expose the
experiment's ground-truth label. History visibility is controlled by ToolContext so that
evaluation runs cannot peek at test incidents.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from ..config import Config
from ..detection.baseline import Baseline
from ..memory.db import Memory
from ..memory.similarity import build_signature, signature_similarity
from ..schema import Event, unit_of
from .knowledge import FAULT_KB, causes_for

CONFIRMED_STATUSES = ("confirmed", "corrected")
HISTORY_WEIGHT = 2.0      # max score contribution of the similar-case vote
UNEXPLAINED_SCORE = 2.0   # weight of "none of the known causes", so weak evidence gives low confidence


@dataclass
class ToolContext:
    mem: Memory
    cfg: Config
    baseline: Baseline | None
    use_history: bool = True
    # If set, only incidents from these experiments may be retrieved as history (evaluation isolation).
    history_experiment_ids: set[str] | None = None
    trace: list[dict] = field(default_factory=list)


def _r(x: Any, nd: int = 3) -> Any:
    if isinstance(x, float):
        return None if not math.isfinite(x) else round(x, nd)
    return x


def _event_brief(e: Event, t0: float) -> dict:
    return {
        "event_id": e.event_id,
        "t_offset_min": round((e.start_time - t0) / 60, 1),
        "duration_min": None if e.end_time is None else round((e.end_time - e.start_time) / 60, 1),
        "event_type": e.event_type,
        "component": e.component,
        "indicator": e.feature,
        "observed_value": _r(e.observed_value),
        "peak_value": _r(e.details.get("peak_value")),
        "normal_value": _r(e.baseline_value),
        "times_limit": _r(e.score, 2),
        "severity": e.severity,
    }


class InvestigationTools:
    def __init__(self, ctx: ToolContext):
        self.ctx = ctx

    # ---------------------------------------------------------------- helpers
    def _incident(self, incident_id: int) -> dict:
        inc = self.ctx.mem.incident(incident_id)
        if inc is None:
            raise ValueError(f"incident {incident_id} not found")
        return inc

    def _events(self, inc: dict) -> list[Event]:
        return self.ctx.mem.events_by_ids(inc["event_ids"])

    def _in_history(self, inc: dict, other: dict) -> bool:
        if other["incident_id"] == inc["incident_id"] or other["status"] not in CONFIRMED_STATUSES:
            return False
        allowed = self.ctx.history_experiment_ids
        return other["experiment_id"] in allowed if allowed is not None else other["incident_id"] < inc["incident_id"]

    def call(self, name: str, args: dict) -> dict:
        fn = getattr(self, name, None)
        if fn is None or name.startswith("_") or name not in TOOL_NAMES:
            raise ValueError(f"unknown tool {name}")
        out = fn(**args)
        self.ctx.trace.append({"tool": name, "args": args, "result_summary": _summarise(out)})
        return out

    # ---------------------------------------------------------------- tools
    def get_incident_overview(self, incident_id: int) -> dict:
        inc = self._incident(incident_id)
        evs = self._events(inc)
        return {
            "incident_id": incident_id,
            "unit": unit_of(inc["asset_id"]),
            "still_active": inc["end_time"] is None,
            "severity": inc["severity"],
            "trigger": inc["trigger"],
            "n_events": len(evs),
            "event_types": sorted({e.event_type for e in evs}),
            "components": sorted({e.component for e in evs if e.component}),
        }

    def get_incident_timeline(self, incident_id: int) -> dict:
        inc = self._incident(incident_id)
        evs = self._events(inc)
        return {
            "incident_id": incident_id,
            "events": [_event_brief(e, inc["start_time"]) for e in evs],
            "relations": [{"source": l["source_event_id"], "relation": l["relation_type"], "target": l["target_event_id"],
                           "note": l["evidence_note"]} for l in self.ctx.mem.event_links([e.event_id for e in evs])],
            "note": "Temporal order is evidence, not proof of causation.",
        }

    def get_signal_trend(self, incident_id: int, name: str, pre_min: float = 60.0, max_points: int = 40) -> dict:
        """One-minute means of a raw signal or an indicator, before and during the incident."""
        inc = self._incident(incident_id)
        wins = self.ctx.mem.windows(inc["experiment_id"], inc["asset_id"],
                                    inc["start_time"] - 60 * min(max(pre_min, 0.0), 720.0), inc["end_time"])
        pts = [((w.start - inc["start_time"]) / 60, w.features.get(name, w.signals.get(name))) for w in wins]
        pts = [(t, v) for t, v in pts if v is not None]
        if not pts:
            names = sorted({*(wins[-1].features if wins else ()), *(wins[-1].signals if wins else ())})
            raise ValueError(f"no data for {name!r}. Available: {', '.join(names)}")
        idx = np.linspace(0, len(pts) - 1, min(len(pts), int(min(max(max_points, 5), 120)))).astype(int)
        return {"name": name, "normal_value": _r(self.ctx.baseline.normal.get(name)) if self.ctx.baseline else None,
                "points": [{"t_offset_min": round(pts[i][0], 1), "value": _r(pts[i][1], 4)} for i in idx]}

    def get_process_context(self, incident_id: int) -> dict:
        """What the plant was doing: recent process events on this unit, and abnormal events on other units."""
        inc = self._incident(incident_id)
        t0, unit = inc["start_time"], unit_of(inc["asset_id"])
        rows = self.ctx.mem.process_events(inc["experiment_id"], unit, t0 - 7200, t0 + 1800, limit=25)
        others = [e for e in self.ctx.mem.events(inc["experiment_id"], t0=t0 - 3600, t1=inc["end_time"])
                  if e.asset_id != inc["asset_id"]]
        return {"process_events": [{"t_offset_min": round((r["ts"] - t0) / 60, 1), "event": r["event"],
                                    "heat_id": r["heat_id"], "slab_id": r["slab_id"], "data": r["data"]} for r in rows],
                "abnormal_on_other_units": [{"unit": unit_of(e.asset_id), "event_type": e.event_type,
                                             "component": e.component, "t_offset_min": round((e.start_time - t0) / 60, 1)}
                                            for e in others[:20]]}

    def trace_material(self, incident_id: int, material_id: str) -> dict:
        """Follow one heat, ladle, slab or coil through every unit."""
        rows = self.ctx.mem.process_events(self._incident(incident_id)["experiment_id"], material_id=material_id, limit=60)
        return {"material_id": material_id, "steps": [{"unit": r["unit"], "event": r["event"], "ts": r["ts"],
                "heat_id": r["heat_id"], "slab_id": r["slab_id"], "coil_id": r["coil_id"], "data": r["data"]} for r in rows]}

    def find_similar_incidents(self, incident_id: int, k: int = 5) -> dict:
        if not self.ctx.use_history:
            return {"similar": [], "note": "historical memory disabled for this investigation"}
        inc = self._incident(incident_id)
        sig = build_signature(self._events(inc))
        cands = [(signature_similarity(sig, o["signature"]), o) for o in self.ctx.mem.incidents(asset_id=inc["asset_id"])
                 if self._in_history(inc, o)]
        cands.sort(key=lambda x: -x[0])
        res = []
        for sim, o in cands[:int(min(max(k, 1), 10))]:
            res.append({"incident_id": o["incident_id"], "similarity": round(sim, 3), "confirmed_cause": o["confirmed_cause"],
                        "event_sequence": o["signature"]["sequence"]})
            self.ctx.mem.add_incident_link(incident_id, o["incident_id"], "SIMILAR_TO", sim)
        return {"similar": res, "note": "Only human-confirmed past incidents are returned."}

    def get_maintenance_history(self, incident_id: int, limit: int = 10) -> dict:
        inc = self._incident(incident_id)
        ok = {o["incident_id"] for o in self.ctx.mem.incidents(asset_id=inc["asset_id"]) if self._in_history(inc, o)}
        rows = [r for r in self.ctx.mem.maintenance(inc["asset_id"], limit=200) if r["incident_id"] in ok]
        return {"maintenance": [{k: r[k] for k in ("action_id", "note", "action_taken", "outcome", "incident_id")}
                                for r in rows[:int(min(limit, 30))]]}

    def get_fault_knowledge(self, incident_id: int) -> dict:
        return {c: {k: FAULT_KB[c][k] for k in ("description", "leading", "inspection", "fix_text")}
                | {"expected_events": list(FAULT_KB[c]["expected"])}
                for c in causes_for(unit_of(self._incident(incident_id)["asset_id"]))}

    def evaluate_hypotheses(self, incident_id: int, use_temporal_order: bool = True, use_history: bool = True) -> dict:
        """Score every cause possible on this unit against the recorded evidence (and confirmed history)."""
        inc = self._incident(incident_id)
        evs = self._events(inc)
        present = {e.event_type for e in evs}
        results = []
        for cause in causes_for(unit_of(inc["asset_id"])):
            kb = FAULT_KB[cause]
            against = kb.get("contradicting", {})
            score, checks = 0.0, []
            for t, wgt in kb["expected"].items():
                if t in present:
                    score += wgt
                    checks.append(f"+{wgt} expected event present: {t}")
            for t, wgt in against.items():
                if t in present:
                    score -= wgt
                    checks.append(f"-{wgt} contradicting event present: {t}")
            if use_temporal_order and evs[0].event_type in kb["leading"]:
                score += 1.5
                checks.append(f"+1.5 first event ({evs[0].event_type}) is the expected first sign")
            results.append({"cause": cause, "rule_score": round(score, 2), "history_score": 0.0,
                            "supporting_event_ids": [e.event_id for e in evs if e.event_type in kb["expected"]],
                            "contradicting_event_ids": [e.event_id for e in evs if e.event_type in against],
                            "checks": checks})

        history = []
        if use_history and self.ctx.use_history:
            history = self.find_similar_incidents(incident_id, k=int(self.ctx.cfg.settings["agent"]["similar_cases_k"]))["similar"]
            weights = {h["incident_id"]: max(0.0, h["similarity"] - 0.5) for h in history}
            total_w = sum(weights.values())
            for r in results if total_w > 0 else []:
                votes = [h["incident_id"] for h in history if h["confirmed_cause"] == r["cause"] and weights[h["incident_id"]] > 0]
                if votes:
                    r["history_score"] = round(HISTORY_WEIGHT * sum(weights[i] for i in votes) / total_w, 2)
                    r["checks"].append(f"+{r['history_score']} similar confirmed incidents {votes} were {r['cause']}")

        total = np.array([r["rule_score"] + r["history_score"] for r in results] + [UNEXPLAINED_SCORE])
        p = np.exp((total - total.max()) / 1.2)
        for r, pr in zip(results, p / p.sum()):
            r["confidence"] = round(float(pr), 3)
        results.sort(key=lambda r: -r["confidence"])
        return {
            "hypotheses": results,
            "similar_incidents": history,
            "note": "Scores compare recorded evidence with expected patterns; they are not verified causes. "
                    "Confidences add up to less than 1: the rest is 'none of these'.",
        }


TOOL_NAMES = (
    "get_incident_overview", "get_incident_timeline", "get_signal_trend", "get_process_context", "trace_material",
    "find_similar_incidents", "get_maintenance_history", "get_fault_knowledge", "evaluate_hypotheses",
)


def _summarise(out: Any) -> str:
    if isinstance(out, dict):
        keys = list(out)[:6]
        return "{" + ", ".join(f"{k}: {type(out[k]).__name__}{'[' + str(len(out[k])) + ']' if isinstance(out[k], (list, dict)) else ''}" for k in keys) + "}"
    return type(out).__name__


def _schema(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required if required is not None else list(props),
            "additionalProperties": False}


INC = {"incident_id": {"type": "integer", "description": "Incident ID under investigation"}}

TOOL_SCHEMAS = [
    {"name": "get_incident_overview", "description": "Basic facts: plant unit, trigger, severity, event types and components involved, and whether it is still active.",
     "input_schema": _schema(INC)},
    {"name": "get_incident_timeline", "description": "Detected events in time order (IDs, component, observed vs normal value, how many times past the limit). Start here.",
     "input_schema": _schema(INC)},
    {"name": "get_signal_trend", "description": "One-minute trend of any raw signal or indicator on this unit, before and during the incident. An unknown name returns the list of available names.",
     "input_schema": _schema({**INC, "name": {"type": "string"},
                              "pre_min": {"type": "number", "description": "minutes before the incident (0-720)"},
                              "max_points": {"type": "integer", "description": "5-120"}})},
    {"name": "get_process_context", "description": "What the plant was doing around the start (heats, phases, slabs) and abnormal events on other units. Use it to rule out operating changes and upstream causes.",
     "input_schema": _schema(INC)},
    {"name": "trace_material", "description": "Follow one heat_id, ladle_id, slab_id or coil_id through every unit, e.g. to list product affected by the incident.",
     "input_schema": _schema({**INC, "material_id": {"type": "string"}})},
    {"name": "find_similar_incidents", "description": "Past human-confirmed incidents on this unit with a similar pattern, and their confirmed causes.",
     "input_schema": _schema({**INC, "k": {"type": "integer", "description": "1-10"}})},
    {"name": "get_maintenance_history", "description": "Earlier maintenance actions and technician notes for this unit.",
     "input_schema": _schema({**INC, "limit": {"type": "integer"}})},
    {"name": "get_fault_knowledge", "description": "Known causes for this unit: description, expected and first events, inspection steps and fix.",
     "input_schema": _schema(INC)},
    {"name": "evaluate_hypotheses", "description": "Score every possible cause on this unit against the recorded events (and optionally confirmed history). Treat as structured evidence, not a verdict.",
     "input_schema": _schema({**INC, "use_temporal_order": {"type": "boolean"}, "use_history": {"type": "boolean"}})},
]
