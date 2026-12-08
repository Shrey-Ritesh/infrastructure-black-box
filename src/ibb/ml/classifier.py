"""Random Forest that names the fault on a plant unit from the last hour of its sensor data.

One forest per unit. Each possible cause gets its own probability, so two faults can be found at once.
Input per signal and indicator: average, spread, share of missing and share of frozen minutes over the hour,
all measured against fault-free training runs. Parts that come in numbers (zones, panels, stands) are pooled into
"highest" and "lowest", so a fault learned on zone 3 is also recognised on zone 7.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np

from ..investigation_tools.knowledge import causes_for
from ..schema import UNITS, FeatureWindow, unit_of

MODEL_FILE = "models/cause_classifier.joblib"
HOUR, MIN_MINUTES = 60, 30
ALARM = 0.5                 # a cause is reported from this probability
_PART = re.compile(r"(?<=[_.])(?:[zfpt]|pump)?\d+(?=[_|]|$)|(?<=[_.])(?:preheat|heating|soak|fixed|loose|left|right)(?=[_|]|$)")


def summarise(wins: list[FeatureWindow]) -> dict[str, float]:
    """One hour of one unit -> {"signal|statistic": value}"""
    vals: dict[str, list[float]] = defaultdict(list)
    out: dict[str, float] = defaultdict(float)
    for w in wins:
        for k, v in (*w.signals.items(), *w.features.items()):
            if v is not None:
                vals[k].append(v)
        for k in w.quality["frozen"]:
            out[f"{k}|frozen"] += 1 / len(wins)
        for k, frac in w.quality["missing"].items():
            out[f"{k}|missing"] += frac / len(wins)
    for k, v in vals.items():
        if len(v) >= 5:
            out[f"{k}|mean"], out[f"{k}|std"] = float(np.mean(v)), float(np.std(v))
    return dict(out)


@dataclass
class UnitModel:
    causes: list[str]
    centre: dict[str, float] = field(default_factory=dict)
    spread: dict[str, float] = field(default_factory=dict)
    columns: list[str] = field(default_factory=list)
    forest: object = None

    def _pool(self, row: dict[str, float]) -> dict[str, float]:
        groups: dict[str, list[float]] = defaultdict(list)
        for k, c in self.centre.items():
            # a frozen or missing share that is not listed is zero; any other absent value counts as normal
            v = row.get(k, 0.0 if k.endswith(("|frozen", "|missing")) else c)
            groups[_PART.sub("#", k)].append(float(np.clip((v - c) / self.spread[k], -30, 30)))
        return {f"{g}|{n}": f(v) for g, v in groups.items() for n, f in (("high", max), ("low", min))}

    def fit(self, rows: list[dict[str, float]], labels: list[set[str]]) -> None:
        from sklearn.ensemble import RandomForestClassifier

        healthy = [r for r, y in zip(rows, labels) if not y]
        keys = {k for r in rows for k in r}
        # any signal may go missing or freeze later, even if it never did in training
        keys |= {k.replace("|mean", q) for k in keys if k.endswith("|mean") for q in ("|frozen", "|missing")}
        for k in sorted(keys):
            quality = k.endswith(("|frozen", "|missing"))
            v = [r.get(k, 0.0) for r in healthy] if quality else [r[k] for r in healthy if k in r]
            if len(v) >= 20:
                self.centre[k] = float(np.mean(v))
                self.spread[k] = max(float(np.std(v)), 0.02 if quality else 0.005 * abs(self.centre[k]), 1e-3)
        pooled = [self._pool(r) for r in rows]
        self.columns = sorted(pooled[0])
        x = np.array([[p[c] for c in self.columns] for p in pooled], dtype=np.float32)
        y = np.array([[c in lab for c in self.causes] for lab in labels], dtype=int)
        self.forest = RandomForestClassifier(200, min_samples_leaf=4, max_features=0.15, n_jobs=-1, random_state=0).fit(x, y)
        self.forest.n_jobs = 1

    def predict(self, rows: list[dict[str, float]]) -> list[dict[str, float]]:
        x = np.array([[p[c] for c in self.columns] for p in map(self._pool, rows)], dtype=np.float32)
        proba = self.forest.predict_proba(x)
        proba = proba if isinstance(proba, list) else [proba]       # one array per cause
        return [{c: float(p[i, 1]) if p.shape[1] == 2 else 0.0 for c, p in zip(self.causes, proba)} for i in range(len(rows))]


def train(samples: dict[str, tuple[list[dict], list[set[str]]]]) -> dict[str, UnitModel]:
    models = {}
    for u in UNITS:
        models[u] = UnitModel(causes_for(u))
        models[u].fit(*samples[u])
    return models


def save(models: dict[str, UnitModel], path: Path) -> None:
    import joblib

    path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(models, path, compress=6)
    load.cache_clear()


@lru_cache(maxsize=2)
def load(path: Path) -> dict[str, UnitModel]:
    import joblib

    return joblib.load(path)


def predict_incident(mem, inc: dict, path: Path) -> dict | None:
    """Second opinion on an incident, from the last hour in which it was active. None = no model or too little data."""
    if not path.exists():
        return None
    end = max(e.details["last_end"] for e in mem.events_by_ids(inc["event_ids"]))
    wins = mem.windows(inc["experiment_id"], inc["asset_id"], end - 60 * HOUR, end)
    if len(wins) < MIN_MINUTES:
        return None
    p = load(path)[unit_of(inc["asset_id"])].predict([summarise(wins)])[0]
    ranked = sorted(p, key=p.get, reverse=True)
    return {"cause": ranked[0] if p[ranked[0]] >= ALARM else None, "probabilities": {c: round(p[c], 3) for c in ranked}}
