"""Turn feature windows into structured events using persistence-filtered state machines.

    idle   --(past the limit for `persist` consecutive windows)--> active (start = first such window)
    active --(normal for `clear` consecutive windows)--> idle (end = last window past the limit)

A window where an indicator does not apply (e.g. argon is off between ladles) neither counts nor clears.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..schema import Event, FeatureWindow, unit_of
from .baseline import Baseline

DETECTOR_VERSION = "steel-rules-v1"


@dataclass
class _State:
    pending: list[FeatureWindow] = field(default_factory=list)
    clear_count: int = 0
    event: Event | None = None


def check_rule(rule: dict, value: float, normal: float | None) -> tuple[float, float] | None:
    """Returns (deviation, score); score >= 1 means at or past the limit. None = no normal value to compare with."""
    high = rule["direction"] == "high"
    if "abs" in rule:
        lim, dev = float(rule["abs"]), value
        return dev, (value / lim if high else 1.0 + (lim - value) / max(abs(lim), 1e-9))
    if normal is None:
        return None
    if "delta" in rule:
        dev = value - normal
        return dev, (dev if high else -dev) / float(rule["delta"])
    if abs(normal) < 1e-9:
        return None
    dev, lim = value / normal, float(rule["ratio"])
    return dev, (dev - 1.0) / (lim - 1.0)


class EventDetector:
    def __init__(self, thresholds: dict, baseline: Baseline, experiment_id: str, asset: str):
        self.rules: dict[str, dict] = thresholds["rules"][unit_of(asset)]
        self.health = thresholds["signal_health"]
        self.baseline = baseline
        self.steady = set(baseline.steady)
        self.experiment_id, self.asset = experiment_id, asset
        self.state: dict[str, _State] = {}

    def process(self, w: FeatureWindow) -> list[tuple[Event, bool]]:
        """Returns [(event, is_new)] for every event created or changed by this window."""
        changes: list[tuple[Event, bool]] = []
        frozen = [s for s in w.quality["frozen"] if s in self.steady]
        missing = {s: f for s, f in w.quality["missing"].items()
                   if s in self.steady and f >= self.health["min_missing_fraction"]}
        many = self.health["max_simultaneous"]
        frozen = [] if len(frozen) > many else frozen
        missing = {} if len(missing) > many else missing
        suspect = {*frozen, *missing}

        for etype, rule in self.rules.items():
            pattern = rule["feature"]
            if suspect & set(rule.get("signals", ())):
                continue                                       # never draw process conclusions from a suspect instrument
            names = [f for f in w.features if f.startswith(pattern[:-1])] if pattern.endswith(".*") else [pattern]
            for f in names:
                v = w.features.get(f)
                normal = self.baseline.normal.get(f)
                res = check_rule(rule, v, normal) if v is not None else None
                if res is None:
                    continue
                comp = rule.get("component") or (f.split(".", 1)[1] if "." in f else "")
                changes += self._step(etype, comp, f, w, v, normal, res[0], res[1], rule["persist"], rule["clear"],
                                      rule["severity"], bool(rule.get("supporting")),
                                      {k: rule[k] for k in ("direction", "ratio", "delta", "abs") if k in rule})

        for etype, bad in (("sensor_frozen", dict.fromkeys(frozen, 1.0)), ("sensor_dropout", missing)):
            active = {k.split("|")[1] for k, s in self.state.items() if k.startswith(etype + "|") and (s.event or s.pending)}
            for sig in {*bad, *active}:
                frac = bad.get(sig, 0.0)
                changes += self._step(etype, sig, sig, w, frac, 0.0, frac, 1.0 + frac if sig in bad else 0.0,
                                      self.health["persist"], self.health["clear"], "warning", False, {})
        return changes

    def _step(self, etype: str, comp: str, feature: str, w: FeatureWindow, value: float, normal: float | None,
              deviation: float, score: float, persist: int, clear: int, severity: str, supporting: bool,
              rule: dict) -> list[tuple[Event, bool]]:
        st = self.state.setdefault(f"{etype}|{comp}", _State())
        ev = st.event
        if score >= 1.0:
            if ev is None:
                st.pending.append(w)
                if len(st.pending) < persist:
                    return []
                st.event = Event(None, self.asset, self.experiment_id, st.pending[0].start, None, etype, comp, feature,
                                 value, normal, deviation, DETECTOR_VERSION, score, severity,
                                 [x.window_id for x in st.pending if x.window_id is not None],
                                 {"rule": rule, "supporting": supporting, "peak_value": value, "last_end": w.end})
                return [(st.event, True)]
            st.clear_count = 0
            if w.window_id is not None:
                ev.window_ids.append(w.window_id)
            ev.details["last_end"] = w.end
            if score > ev.score:
                ev.score, ev.deviation, ev.details["peak_value"] = score, deviation, value
            return [(ev, False)]
        if ev is None:
            st.pending = []
            return []
        st.clear_count += 1
        if st.clear_count < clear:
            return []
        ev.end_time = ev.details["last_end"]
        self.state[f"{etype}|{comp}"] = _State()
        return [(ev, False)]

    def active_events(self) -> list[Event]:
        return [s.event for s in self.state.values() if s.event is not None]

    def close_all(self) -> list[Event]:
        out = self.active_events()
        for ev in out:
            ev.end_time = ev.details["last_end"]
        self.state = {}
        return out
