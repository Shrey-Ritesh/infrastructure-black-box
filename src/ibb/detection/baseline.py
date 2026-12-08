"""What normal looks like for one unit, learned from normal runs only."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable

import numpy as np

from ..schema import FeatureWindow


@dataclass
class Baseline:
    normal: dict[str, float] = field(default_factory=dict)        # indicator -> median
    steady: list[str] = field(default_factory=list)               # signals that never froze and never went missing
    n_windows: int = 0
    source: str = ""

    @classmethod
    def fit(cls, windows: Iterable[FeatureWindow], source: str = "") -> "Baseline":
        windows = list(windows)
        values: dict[str, list[float]] = {}
        seen: Counter = Counter()
        odd: set[str] = set()
        for w in windows:
            for k, v in w.features.items():
                values.setdefault(k, []).append(v)
            seen.update(w.signals)
            odd.update(w.quality["frozen"])
            odd.update(w.quality["missing"])
        return cls(normal={k: float(np.median(v)) for k, v in values.items() if len(v) >= 20},
                   steady=sorted(s for s, n in seen.items() if n >= 0.98 * len(windows) and s not in odd),
                   n_windows=len(windows), source=source)

    def to_dict(self) -> dict:
        return {"normal": self.normal, "steady": self.steady}
