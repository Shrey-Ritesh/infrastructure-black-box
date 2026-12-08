"""Lets the ML classifier raise alerts for faults that have not passed any alarm limit yet.

Every 10 minutes it looks at the last hour of one unit. A cause must be likely three times in a row to become an
event, and only while the rules have no incident open there. After a repair it forgets the old readings.
"""

from __future__ import annotations

from collections import deque
from pathlib import Path

import numpy as np

from ..detection.baseline import Baseline
from ..detection.events import check_rule
from ..investigation_tools.knowledge import FAULT_KB, ML_PREFIX
from ..schema import Event, FeatureWindow
from .classifier import ALARM, HOUR, MIN_MINUTES, UnitModel, load, summarise

CHECK_EVERY, RAISE_AFTER, CLEAR_AFTER = 10, 3, 2
VERSION = "ml-forest-v1"


def load_models(path: Path, log=print) -> dict[str, UnitModel] | None:
    if not path.exists():
        log("no ML classifier found, so only the rules raise alerts (create one with `ibb train`)")
        return None
    try:
        return load(path)
    except Exception as e:  # noqa: BLE001 - e.g. saved by another scikit-learn version
        log(f"the ML classifier could not be loaded ({type(e).__name__}: {e}); only the rules raise alerts. Retrain with `ibb train`.")
        return None


class MLMonitor:
    def __init__(self, model: UnitModel, rules: dict, baseline: Baseline, experiment_id: str, asset: str):
        self.model, self.rules, self.baseline = model, rules, baseline
        self.experiment_id, self.asset = experiment_id, asset
        self.wins: deque[FeatureWindow] = deque(maxlen=HOUR)
        self.n = 0
        self.streak: dict[str, float] = {}          # cause -> time it first looked likely
        self.count: dict[str, int] = {}
        self.active: dict[str, Event] = {}
        self.below: dict[str, int] = {}
        self.repaired = False

    def after_repair(self) -> None:
        self.wins.clear()
        self.streak, self.count, self.repaired = {}, {}, True

    def process(self, w: FeatureWindow, may_raise: bool) -> list[tuple[Event, bool]]:
        self.wins.append(w)
        self.n += 1
        if self.n % CHECK_EVERY or len(self.wins) < MIN_MINUTES:
            return []
        p = self.model.predict([summarise(list(self.wins))])[0]
        changes: list[tuple[Event, bool]] = []
        for cause, prob in p.items():
            if ev := self.active.get(cause):
                if prob >= ALARM:
                    self.below[cause] = 0
                    ev.details["last_end"] = w.end
                    if prob > ev.details["peak_value"]:
                        ev.details["peak_value"], ev.score = prob, prob / ALARM
                else:
                    self.below[cause] += 1
                    if self.below[cause] >= (1 if self.repaired else CLEAR_AFTER):
                        ev.end_time = ev.details["last_end"]
                        del self.active[cause]
                changes.append((ev, False))
            elif prob < ALARM or not may_raise:
                self.streak.pop(cause, None)
                self.count.pop(cause, None)
            else:
                self.streak.setdefault(cause, w.start)
                self.count[cause] = self.count.get(cause, 0) + 1
                if self.count[cause] >= RAISE_AFTER:
                    changes.append((self._raise(cause, prob, w), True))
        self.repaired = False
        return changes

    def _raise(self, cause: str, prob: float, w: FeatureWindow) -> Event:
        comp, feature, rule = self._locate(cause)
        ev = Event(None, self.asset, self.experiment_id, self.streak.pop(cause), None, ML_PREFIX + cause, comp, feature, prob,
                   self.baseline.normal.get(feature), prob, VERSION, prob / ALARM, "warning",
                   [x.window_id for x in self.wins if x.window_id is not None],
                   {"rule": rule, "supporting": False, "peak_value": prob, "last_end": w.end})
        del self.count[cause]
        self.active[cause], self.below[cause] = ev, 0
        return ev

    def _locate(self, cause: str) -> tuple[str, str, dict]:
        """Which zone, panel or stand? The one that has moved furthest towards its alarm limit."""
        expected = FAULT_KB[cause]["expected"]
        best: tuple[float, str, str, dict] = (0.2, "", "", {})
        for etype, rule in self.rules.items():
            if expected.get(etype) != max(expected.values()):
                continue
            pat = rule["feature"]
            recent = list(self.wins)[-15:]
            names = {f for x in recent for f in x.features if (f.startswith(pat[:-1]) if pat.endswith(".*") else f == pat)}
            for f in names:
                res = [check_rule(rule, x.features[f], self.baseline.normal.get(f)) for x in recent if f in x.features]
                score = float(np.mean([r[1] for r in res if r])) if any(res) else 0.0
                if score > best[0]:
                    best = (score, rule.get("component") or (f.split(".", 1)[1] if "." in f else ""), f,
                            {k: rule[k] for k in ("direction", "ratio", "delta", "abs") if k in rule})
        return best[1:]

    def active_events(self) -> list[Event]:
        return list(self.active.values())

    def close_all(self) -> list[Event]:
        out = self.active_events()
        for ev in out:
            ev.end_time = ev.details["last_end"]
        self.active = {}
        return out
