"""Optional multivariate detector: Isolation Forest trained on normal-operation feature windows only."""

from __future__ import annotations

import pickle
import numpy as np
from sklearn.ensemble import IsolationForest

from .baseline import Baseline

IF_FEATURES = ("vib_rms_mean", "vib_crest", "current_a_mean", "temp_c_slope", "rpm_mean", "rpm_cv")


class IsolationDetector:
    def __init__(self, model: IsolationForest, baseline: Baseline, features=IF_FEATURES):
        self.model = model
        self.baseline = baseline
        self.features = tuple(features)

    def _vec(self, feats: dict[str, float]) -> np.ndarray | None:
        out = []
        for f in self.features:
            z = self.baseline.z(f, feats.get(f))
            if z is None:
                return None
            out.append(z)
        return np.array(out)

    @classmethod
    def fit(cls, normal_windows: list[dict[str, float]], baseline: Baseline, contamination: float = 0.01,
            seed: int = 0) -> "IsolationDetector":
        det = cls(IsolationForest(n_estimators=200, contamination=contamination, random_state=seed), baseline)
        X = [v for v in (det._vec(w) for w in normal_windows) if v is not None]
        if len(X) < 20:
            raise ValueError("need at least 20 valid normal windows to train the Isolation Forest")
        det.model.fit(np.vstack(X))
        return det

    def score(self, feats: dict[str, float]) -> float | None:
        v = self._vec(feats)
        if v is None:
            return None
        return float(self.model.decision_function(v.reshape(1, -1))[0])

    def dumps(self) -> bytes:
        return pickle.dumps({"model": self.model, "features": self.features})

    @classmethod
    def loads(cls, blob: bytes, baseline: Baseline) -> "IsolationDetector":
        # Only load blobs this application wrote into its own database (pickle is not safe for untrusted data).
        d = pickle.loads(blob)
        return cls(d["model"], baseline, d["features"])
