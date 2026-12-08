"""End-to-end streaming pipeline: telemetry -> one-minute windows -> events -> incidents, per plant unit.

The same Plant pipeline takes live simulator data, MQTT and saved files. The simulator's scenario log
(the answers) is never read: only telemetry, process events and command acks.
"""

from __future__ import annotations

from typing import Any, Callable, Iterable

from .config import Config
from .detection.baseline import Baseline
from .detection.events import EventDetector
from .event_store.incidents import IncidentManager
from .features.indicators import ACK, PROCESS_EVENT, TELEMETRY, Aggregator, parse_ts
from .memory.db import Memory
from .ml.monitor import MLMonitor
from .schema import UNIT_NAMES, UNITS, FeatureWindow, Incident, asset_id, unit_of


def load_baseline(mem: Memory, asset: str) -> Baseline | None:
    b = mem.load_baseline(asset)
    return Baseline(**b) if b else None


def register_run(mem: Memory, plant_id: str, experiment_id: str, source: str, label: str | None = None,
                 truth: dict | None = None, split: str = "live") -> None:
    mem.upsert_asset(plant_id, "Steel plant", "plant")
    for u in UNITS:
        mem.upsert_asset(asset_id(plant_id, u), UNIT_NAMES[u], u)
    mem.create_experiment(experiment_id, plant_id, source, label, truth, split)
    mem.commit()


def build_baselines(mem: Memory, plant_id: str, experiment_ids: list[str]) -> None:
    """Learn what normal looks like on every unit, from normal runs only."""
    for u in UNITS:
        a = asset_id(plant_id, u)
        wins = [w for eid in experiment_ids for w in mem.windows(eid, a)]
        if len(wins) < 120:
            raise ValueError(f"only {len(wins)} normal windows for {a}; need at least 2 hours of normal running")
        b = Baseline.fit(wins, ",".join(experiment_ids))
        mem.save_baseline(a, b.to_dict(), b.n_windows, b.source)
    mem.commit()


class PlantPipeline:
    def __init__(self, cfg: Config, mem: Memory, experiment_id: str, plant_id: str | None = None, label: str | None = None,
                 detect: bool = True, on_investigate: Callable[[Incident], None] | None = None,
                 ml_models: dict | None = None):
        self.cfg, self.mem, self.experiment_id = cfg, mem, experiment_id
        self.plant_id = plant_id or cfg.plant_id
        self.label = label
        self.detect = detect
        self.on_investigate = on_investigate
        self.agg = Aggregator(experiment_id, float(cfg.thresholds["window_s"]))
        self.units: dict[str, tuple[EventDetector, IncidentManager]] = {}
        self.ml: dict[str, MLMonitor] = {}
        self._process_events: list[dict] = []
        self.first_ts: float | None = None
        self.last_ts: float | None = None
        for u in UNITS if detect else ():
            a = asset_id(self.plant_id, u)
            b = load_baseline(mem, a)
            if b is None:
                raise RuntimeError("no baseline yet: run `ibb demo` or `ibb baseline` first")
            self.units[a] = (EventDetector(cfg.thresholds, b, experiment_id, a),
                             IncidentManager(cfg.thresholds["incidents"], mem, experiment_id, a, label))
            if ml_models:
                self.ml[a] = MLMonitor(ml_models[u], cfg.thresholds["rules"][u], b, experiment_id, a)

    def push(self, msg: dict[str, Any]) -> bool:
        """Returns True when a minute was completed and written."""
        schema = msg.get("schema")
        if schema == TELEMETRY:
            wins = self.agg.push(msg)
            if wins:
                self.on_windows(wins)
            return bool(wins)
        if schema == PROCESS_EVENT:
            self._process_events.append({"unit": msg["unit"], "ts": parse_ts(msg["ts"]), "event": msg["event"],
                                         "material": msg["material"], "data": msg["data"]})
        elif schema == ACK:
            self._on_ack(msg)
        return False

    def _on_ack(self, msg: dict) -> None:
        cid = str(msg.get("cmd_id") or "")
        if cid.startswith("ibb-") and cid[4:].isdigit():
            self.mem.set_command_status(int(cid[4:]), msg["status"], msg.get("detail", ""))
            if msg["status"] == "applied":
                for m in self.ml.values():
                    m.after_repair()
            self.mem.commit()

    def add_process_events(self, rows: Iterable[dict]) -> None:
        self._process_events += rows

    def on_windows(self, wins: list[FeatureWindow]) -> None:
        """All units' windows for one minute."""
        self.mem.insert_process_events(self.experiment_id, self._process_events)
        self._process_events = []
        self.mem.insert_windows(wins)
        self.first_ts = wins[0].start if self.first_ts is None else self.first_ts
        self.last_ts = wins[0].end
        todo: list[Incident | None] = []
        for w in wins:
            if w.asset_id not in self.units:
                continue
            det, incs = self.units[w.asset_id]
            for ev, is_new in det.process(w):
                self.mem.save_event(ev)
                incs.on_event(ev, is_new, w.end)
            ml = self.ml.get(w.asset_id)
            for ev, is_new in ml.process(w, incs.ml_may_raise()) if ml else ():
                self.mem.save_event(ev)
                incs.on_event(ev, is_new, w.end)
            todo.append(incs.tick(w.end, det.active_events() + (ml.active_events() if ml else []))[0])
        self.mem.commit()
        self._investigate(todo)

    def _investigate(self, incidents: list[Incident | None]) -> None:
        for inc in incidents:
            if inc is not None and self.on_investigate:
                self.on_investigate(inc)

    def finish(self) -> list[Incident]:
        wins = self.agg.flush()
        if wins:
            self.on_windows(wins)
        todo = []
        for a, (det, incs) in self.units.items():
            for ev in det.close_all() + (self.ml[a].close_all() if a in self.ml else []):
                self.mem.save_event(ev)
            todo.append(incs.close(self.last_ts or 0.0)[0])
        if self.first_ts is not None:
            self.mem.finish_experiment(self.experiment_id, self.first_ts, self.last_ts)
        self.mem.commit()
        self._investigate(todo)
        return [i for _, incs in self.units.values() for i in incs.closed]


def approve_fix(mem: Memory, incident_id: int, approved_by: str) -> list[int]:
    """Queue the proposed fix for the running plant. Only ever called from an explicit human action."""
    inc, inv = mem.incident(incident_id), mem.latest_investigation(incident_id)
    if not inc or not inv:
        raise ValueError("this incident has not been investigated yet")
    fix = inv["report"].get("proposed_fix") or {}
    if not fix.get("commands"):
        raise ValueError("there is no fix to approve for this incident")
    if mem.experiment(inc["experiment_id"])["ended_at"] is not None:
        raise ValueError("this run has ended, so there is no plant to send the fix to")
    if any(c["status"] != "rejected" for c in mem.commands(incident_id=incident_id)):
        raise ValueError("a fix for this incident was already approved")
    ids = [mem.add_command(inc["experiment_id"], incident_id, c, approved_by) for c in fix["commands"]]
    mem.add_maintenance(inc["asset_id"], f"Approved by {approved_by}", fix["text"], "", incident_id, approved_by)
    mem.commit()
    return ids


__all__ = ["PlantPipeline", "approve_fix", "build_baselines", "load_baseline", "register_run", "unit_of"]
