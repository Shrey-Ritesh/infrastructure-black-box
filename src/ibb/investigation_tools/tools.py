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
from ..schema import Event
from .knowledge import CAUSES, DISAMBIGUATION, FAULT_KB, eval_profile_condition

TREND_FEATURES = ("vib_rms_mean", "vib_crest", "current_a_mean", "temp_c_mean", "rpm_mean", "rpm_cv", "flow_lpm_mean")
CONFIRMED_STATUSES = ("confirmed", "corrected")
HISTORY_WEIGHT = 4.0  # max score contribution of the similar-case vote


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
    dur = (e.end_time - e.start_time) if e.end_time else None
    return {
        "event_id": e.event_id,
        "t_offset_s": round(e.start_time - t0, 1),
        "duration_s": None if dur is None else round(dur, 1),
        "event_type": e.event_type,
        "sensor": e.sensor_name,
        "feature": e.feature,
        "observed_value": _r(e.observed_value),
        "peak_value": _r(e.details.get("peak_value")),
        "baseline_value": _r(e.baseline_value),
        "deviation": _r(e.deviation, 2),
        "detector": e.detector,
        "severity": e.severity,
        "quality": e.quality_flag,
        "n_windows": len(e.window_ids),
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

    def _signature(self, inc: dict) -> dict:
        if inc.get("signature"):
            return inc["signature"]
        if self.ctx.baseline is None:
            return {}
        wins = self.ctx.mem.windows(inc["experiment_id"], inc["start_time"], inc["end_time"])
        return build_signature(self._events(inc), wins, self.ctx.baseline)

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
            "asset_id": inc["asset_id"],
            "start_time": inc["start_time"],
            "end_time": inc["end_time"],
            "duration_s": _r((inc["end_time"] or inc["start_time"]) - inc["start_time"], 1),
            "severity": inc["severity"],
            "trigger": inc["trigger"],
            "n_events": len(evs),
            "sensors_involved": sorted({e.sensor_name for e in evs}),
            "event_types": sorted({e.event_type for e in evs}),
            "data_quality_events": [e.event_id for e in evs if e.is_data_quality],
        }

    def get_incident_timeline(self, incident_id: int) -> dict:
        inc = self._incident(incident_id)
        evs = self._events(inc)
        t0 = inc["start_time"]
        links = self.ctx.mem.event_links([e.event_id for e in evs])
        first_machine = next((e for e in evs if not e.is_data_quality and e.event_type != "multivariate_anomaly"), None)
        return {
            "incident_id": incident_id,
            "t0": t0,
            "events": [_event_brief(e, t0) for e in evs],
            "earliest_machine_event_id": first_machine.event_id if first_machine else None,
            "relations": [{"source": l["source_event_id"], "relation": l["relation_type"], "target": l["target_event_id"],
                           "note": l["evidence_note"]} for l in links],
            "note": "Temporal order is evidence, not proof of causation.",
        }

    def get_event_evidence(self, event_id: int) -> dict:
        evs = self.ctx.mem.events_by_ids([event_id])
        if not evs:
            raise ValueError(f"event {event_id} not found")
        e = evs[0]
        wins = self.ctx.mem.windows_by_ids(e.window_ids[:200])
        vals = [w.features.get(e.feature) for w in wins if w.features.get(e.feature) is not None]
        return {
            **_event_brief(e, e.start_time),
            "start_time": e.start_time,
            "end_time": e.end_time,
            "rule": e.details.get("rule"),
            "explanation": e.details.get("explanation"),
            "window_ids": e.window_ids[:50],
            "feature_values_in_event": {
                "first": _r(vals[0]) if vals else None,
                "max": _r(max(vals)) if vals else None,
                "min": _r(min(vals)) if vals else None,
                "n": len(vals),
            },
            "window_quality": [{"window_id": w.window_id, "low_quality": w.quality.get("low_quality"),
                                "frozen": w.quality.get("frozen"), "dropout": w.quality.get("dropout")}
                               for w in wins[:10]],
        }

    def get_feature_trend(self, incident_id: int, feature: str, pre_s: float = 120.0, max_points: int = 40) -> dict:
        if feature not in TREND_FEATURES:
            raise ValueError(f"feature must be one of {TREND_FEATURES}")
        inc = self._incident(incident_id)
        pre_s = min(max(pre_s, 0.0), 1800.0)
        max_points = int(min(max(max_points, 5), 120))
        wins = self.ctx.mem.windows(inc["experiment_id"], inc["start_time"] - pre_s, inc["end_time"])
        pts = [((w.start - inc["start_time"]), w.features.get(feature)) for w in wins if w.features.get(feature) is not None]
        if len(pts) > max_points:
            idx = np.linspace(0, len(pts) - 1, max_points).astype(int)
            pts = [pts[i] for i in idx]
        b = self.ctx.baseline.stats.get(feature) if self.ctx.baseline else None
        return {
            "feature": feature,
            "baseline_mean": _r(b[0]) if b else None,
            "baseline_std": _r(b[1], 5) if b else None,
            "points": [{"t_offset_s": round(t, 1), "value": _r(v, 4)} for t, v in pts],
        }

    def check_sensor_health(self, incident_id: int) -> dict:
        inc = self._incident(incident_id)
        wins = self.ctx.mem.windows(inc["experiment_id"], inc["start_time"] - 60, inc["end_time"])
        chans = ("vib_rms", "current_a", "temp_c", "rpm")
        out = {}
        for ch in chans:
            vf = [w.quality.get("valid_fraction", {}).get(ch) for w in wins]
            vf = [v for v in vf if v is not None]
            out[ch] = {
                "mean_valid_fraction": _r(float(np.mean(vf)) if vf else None),
                "frozen_windows": sum(ch in w.quality.get("frozen", []) for w in wins),
                "dropout_windows": sum(ch in w.quality.get("dropout", []) for w in wins),
            }
        suspect = [ch for ch, v in out.items() if v["frozen_windows"] or v["dropout_windows"]]
        return {"n_windows": len(wins), "channels": out, "suspect_channels": suspect,
                "note": "Evidence from suspect channels should not be trusted as machine evidence."}

    def find_similar_incidents(self, incident_id: int, k: int = 5) -> dict:
        if not self.ctx.use_history:
            return {"similar": [], "note": "historical memory disabled for this investigation"}
        inc = self._incident(incident_id)
        sig = self._signature(inc)
        k = int(min(max(k, 1), 10))
        cands = []
        allowed = self.ctx.history_experiment_ids
        for other in self.ctx.mem.incidents(asset_id=inc["asset_id"]):
            if other["incident_id"] == incident_id or other["status"] not in CONFIRMED_STATUSES:
                continue
            if allowed is not None and other["experiment_id"] not in allowed:
                continue
            if allowed is None and (other["start_time"] or 0) >= (inc["start_time"] or 0):
                continue  # only the past
            sim = signature_similarity(sig, self._signature(other))
            cands.append((sim, other))
        cands.sort(key=lambda x: -x[0])
        res = []
        for sim, o in cands[:k]:
            maint = [m for m in self.ctx.mem.maintenance(o["asset_id"], limit=50) if m["incident_id"] == o["incident_id"]]
            res.append({
                "incident_id": o["incident_id"],
                "similarity": round(sim, 3),
                "confirmed_cause": o["confirmed_cause"],
                "event_sequence": (o.get("signature") or {}).get("sequence", []),
                "maintenance_notes": [m["note"] for m in maint][:3],
            })
            self.ctx.mem.add_incident_link(incident_id, o["incident_id"], "SIMILAR_TO", sim)
        return {"query_sequence": sig.get("sequence", []), "similar": res,
                "note": "Only human-confirmed past incidents are returned."}

    def get_maintenance_history(self, incident_id: int, limit: int = 10) -> dict:
        inc = self._incident(incident_id)
        rows = self.ctx.mem.maintenance(inc["asset_id"], before_ts=inc["start_time"], limit=int(min(limit, 30)))
        if self.ctx.history_experiment_ids is not None:
            ok = {i["incident_id"] for i in self.ctx.mem.incidents(asset_id=inc["asset_id"])
                  if i["experiment_id"] in self.ctx.history_experiment_ids}
            rows = [r for r in rows if r["incident_id"] is None or r["incident_id"] in ok]
        return {"maintenance": [{"action_id": r["action_id"], "ts": r["ts"], "note": r["note"],
                                 "action_taken": r["action_taken"], "outcome": r["outcome"],
                                 "incident_id": r["incident_id"]} for r in rows]}

    def get_fault_knowledge(self) -> dict:
        return {c: {"description": kb["description"], "expected_events": list(kb["expected"]),
                    "typical_leading_events": kb["leading"], "contradicting_events": list(kb["contradicting"]),
                    "inspection": kb["inspection"]} for c, kb in FAULT_KB.items()}

    def evaluate_hypotheses(self, incident_id: int, use_temporal_order: bool = True, use_history: bool = True,
                            asset_kind: str | None = None) -> dict:
        """Score every candidate cause against recorded evidence (and confirmed history, if enabled)."""
        inc = self._incident(incident_id)
        evs = [e for e in self._events(inc) if e.event_type != "multivariate_anomaly"]
        sig = self._signature(inc)
        profile = sig.get("profile", {})
        types_present = {e.event_type for e in evs}
        machine_types = {e.event_type for e in evs if not e.is_data_quality}
        dq_sensors = {e.sensor_name for e in evs if e.is_data_quality}
        first = next((e for e in evs if not e.is_data_quality), None)
        first_any = evs[0] if evs else None
        kind = asset_kind or self.ctx.cfg.sensors["asset"].get("kind", "dc_motor")

        results = []
        for cause, kb in FAULT_KB.items():
            if cause == "restricted_flow" and kind != "pump" and "flow_drop" not in types_present:
                continue
            score, checks = 0.0, []
            sup = [e.event_id for e in evs if e.event_type in kb["expected"]]
            con = [e.event_id for e in evs if e.event_type in kb["contradicting"]]
            for t, wgt in kb["expected"].items():
                if t in types_present:
                    score += wgt
                    checks.append(f"+{wgt} expected event present: {t}")
            for t, wgt in kb["contradicting"].items():
                if t in types_present:
                    score -= wgt
                    checks.append(f"-{wgt} contradicting event present: {t}")
            if "machine_event_penalty" in kb:
                other = {e.event_type for e in evs if not e.is_data_quality and e.sensor_name not in dq_sensors}
                pen = kb["machine_event_penalty"] * len(other)
                if pen:
                    score -= pen
                    checks.append(f"-{pen} machine events on healthy sensors: {sorted(other)}")
                    con += [e.event_id for e in evs if e.event_type in other]
            if use_temporal_order:
                lead = first_any if cause == "sensor_fault" else first
                if lead is not None and lead.event_type in kb["leading"]:
                    score += 2.0
                    checks.append(f"+2.0 earliest event ({lead.event_type}, id {lead.event_id}) matches expected leading event")
                elif lead is not None and lead.event_type in kb["contradicting"]:
                    score -= 1.0
                    checks.append(f"-1.0 earliest event ({lead.event_type}) is a contradicting event")
            for pc in kb["profile_checks"]:
                if eval_profile_condition(pc["if"], profile):
                    score += pc["weight"]
                    checks.append(f"{pc['weight']:+} profile: {pc['note']} [{pc['if']}]")
            results.append({"cause": cause, "rule_score": round(score, 2), "history_score": 0.0,
                            "supporting_event_ids": sup, "contradicting_event_ids": sorted(set(con)), "checks": checks})

        history = []
        if use_history and self.ctx.use_history:
            sim = self.find_similar_incidents(incident_id, k=int(self.ctx.cfg.settings["agent"].get("similar_cases_k", 5)))
            history = sim["similar"]
            # similarity-weighted vote of confirmed past cases (only reasonably similar ones count)
            weights = {h["incident_id"]: max(0.0, h["similarity"] - 0.5) for h in history}
            total_w = sum(weights.values())
            if total_w > 0:
                for r in results:
                    votes = [h for h in history if h["confirmed_cause"] == r["cause"] and weights[h["incident_id"]] > 0]
                    if votes:
                        r["history_score"] = round(HISTORY_WEIGHT * sum(weights[h["incident_id"]] for h in votes) / total_w, 2)
                        r["checks"].append(f"+{r['history_score']} history: similar confirmed incidents "
                                           f"{[h['incident_id'] for h in votes]} were {r['cause']}")

        if not results:
            return {"hypotheses": [], "note": "no candidate causes applicable"}
        total = np.array([r["rule_score"] + r["history_score"] for r in results])
        p = np.exp((total - total.max()) / 1.5)
        p = p / p.sum()
        for r, pr, tot in zip(results, p, total):
            r["confidence"] = round(float(pr), 3)
            r["total_score"] = round(float(tot), 2)
        results.sort(key=lambda r: -r["confidence"])
        for i, r in enumerate(results, 1):
            r["rank"] = i
        top2 = frozenset(r["cause"] for r in results[:2])
        return {
            "hypotheses": results,
            "used_temporal_order": use_temporal_order,
            "used_history": bool(use_history and self.ctx.use_history),
            "similar_incidents": history,
            "disambiguation_suggestions": DISAMBIGUATION.get(top2, []),
            "note": "Scores compare recorded evidence with expected patterns; they are not verified causes.",
        }


TOOL_NAMES = (
    "get_incident_overview", "get_incident_timeline", "get_event_evidence", "get_feature_trend",
    "check_sensor_health", "find_similar_incidents", "get_maintenance_history", "get_fault_knowledge",
    "evaluate_hypotheses",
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
    {"name": "get_incident_overview", "description": "Basic facts about the incident: time span, trigger, severity, sensors and event types involved, data-quality event IDs.",
     "input_schema": _schema(INC)},
    {"name": "get_incident_timeline", "description": "Chronological list of detected events in the incident (IDs, offsets, observed vs baseline values, deviations, durations) plus PRECEDED_BY / CO_OCCURRED_WITH relations. Start here.",
     "input_schema": _schema(INC)},
    {"name": "get_event_evidence", "description": "Details of one event: detection rule, feature values across its windows, window IDs and window data quality.",
     "input_schema": _schema({"event_id": {"type": "integer"}})},
    {"name": "get_feature_trend", "description": f"Downsampled trend of one feature from pre_s seconds before the incident to its end, with baseline mean/std. Features: {', '.join(TREND_FEATURES)}.",
     "input_schema": _schema({**INC, "feature": {"type": "string", "enum": list(TREND_FEATURES)},
                              "pre_s": {"type": "number", "description": "seconds before incident start (0-1800)"},
                              "max_points": {"type": "integer", "description": "5-120"}})},
    {"name": "check_sensor_health", "description": "Per-channel valid fraction, frozen and dropout window counts around the incident. Use to separate machine faults from data-quality problems.",
     "input_schema": _schema(INC)},
    {"name": "find_similar_incidents", "description": "Past human-confirmed incidents on this asset with similar event sequences and deviation profiles, with their confirmed causes and maintenance notes.",
     "input_schema": _schema({**INC, "k": {"type": "integer", "description": "1-10"}})},
    {"name": "get_maintenance_history", "description": "Maintenance actions and technician notes for this asset before the incident.",
     "input_schema": _schema({**INC, "limit": {"type": "integer"}})},
    {"name": "get_fault_knowledge", "description": "Engineering knowledge base: candidate causes, their expected/leading/contradicting events and inspection steps.",
     "input_schema": _schema({})},
    {"name": "evaluate_hypotheses", "description": "Score every candidate cause against the recorded events using the knowledge base (and optionally confirmed history). Returns supporting/contradicting event IDs per cause and the checks applied. Treat as structured evidence, not a verdict.",
     "input_schema": _schema({**INC, "use_temporal_order": {"type": "boolean"}, "use_history": {"type": "boolean"}},
                             ["incident_id", "use_temporal_order", "use_history"])},
]

CAUSE_ENUM = list(CAUSES)
