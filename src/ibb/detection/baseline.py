"""Normal-operation baseline: per-feature mean and spread learned from normal windows."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable

import numpy as np


@dataclass
class Baseline:
    stats: dict[str, tuple[float, float]] = field(default_factory=dict)  # feature -> (mean, std)
    n_windows: int = 0
    source: str = ""

    @classmethod
    def fit(cls, feature_dicts: Iterable[dict[str, float]], std_floor_fraction: float = 0.005,
            source: str = "") -> "Baseline":
        rows = list(feature_dicts)
        keys = sorted({k for r in rows for k in r})
        stats: dict[str, tuple[float, float]] = {}
        for k in keys:
            x = np.array([r[k] for r in rows if k in r and r[k] is not None and math.isfinite(r[k])])
            if len(x) < 5:
                continue
            mu = float(np.median(x))                      # robust to the odd benign transient
            mad = float(np.median(np.abs(x - mu))) * 1.4826
            sd = max(mad, float(np.std(x)) * 0.5, abs(mu) * std_floor_fraction, 1e-9)
            stats[k] = (mu, sd)
        return cls(stats=stats, n_windows=len(rows), source=source)

    def z(self, feature: str, value: float | None) -> float | None:
        if value is None or feature not in self.stats:
            return None
        mu, sd = self.stats[feature]
        return (value - mu) / sd

    def mean(self, feature: str) -> float | None:
        return self.stats.get(feature, (None, None))[0]

    def __contains__(self, feature: str) -> bool:
        return feature in self.stats
