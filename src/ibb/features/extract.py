"""Turn validated samples into fixed-length feature windows.

Per channel: mean, std, min, max, rms, range, slope (units/s) and valid fraction.
Derived:     vib_crest = mean(vib_peak) / mean(vib_rms)   (impulsiveness)
             rpm_cv    = std(rpm) / mean(rpm)             (speed instability)

FFT features are intentionally omitted: the ESP32 already reduces its 1 kHz accelerometer
burst to RMS/peak. If you later stream raw bursts, add spectral features here (see docs).
"""

from __future__ import annotations

from typing import Any, Iterable

import numpy as np

from ..config import Config
from ..schema import FeatureWindow, Sample

BASE_CHANNELS = ("vib_rms", "current_a", "temp_c", "rpm", "flow_lpm")


def compute_features(samples: list[Sample], frozen_channels: Iterable[str], eps: float, dropout_fraction: float,
                     min_valid_fraction: float) -> tuple[dict[str, float], dict[str, Any]]:
    feats: dict[str, float] = {}
    valid_frac: dict[str, float] = {}
    frozen: list[str] = []
    dropout: list[str] = []
    n = len(samples)
    ts = np.array([s.ts for s in samples])

    for ch in (*BASE_CHANNELS, "vib_peak"):
        vals = [(s.ts, s.values.get(ch)) for s in samples]
        good = [(t, v) for t, v in vals if v is not None]
        if ch == "flow_lpm" and not good:
            continue  # motor configuration: no flow sensor
        valid_frac[ch] = len(good) / n if n else 0.0
        if ch != "flow_lpm" and ch != "vib_peak" and valid_frac[ch] < 1.0 - dropout_fraction:
            dropout.append(ch)
        if len(good) < 3:
            continue
        t = np.array([g[0] for g in good])
        x = np.array([g[1] for g in good])
        if ch == "vib_peak":
            feats["vib_peak_mean"] = float(x.mean())
            continue
        feats[f"{ch}_mean"] = float(x.mean())
        feats[f"{ch}_std"] = float(x.std())
        feats[f"{ch}_min"] = float(x.min())
        feats[f"{ch}_max"] = float(x.max())
        feats[f"{ch}_rms"] = float(np.sqrt(np.mean(x ** 2)))
        feats[f"{ch}_range"] = float(x.max() - x.min())
        feats[f"{ch}_slope"] = float(np.polyfit(t - t[0], x, 1)[0]) if t[-1] > t[0] else 0.0
        if ch in frozen_channels and x.std() <= eps:
            frozen.append(ch)

    if feats.get("vib_rms_mean", 0) > 0 and "vib_peak_mean" in feats:
        feats["vib_crest"] = feats["vib_peak_mean"] / feats["vib_rms_mean"]
    if feats.get("rpm_mean", 0) > 0:
        feats["rpm_cv"] = feats["rpm_std"] / feats["rpm_mean"]

    core = [valid_frac.get(c, 0.0) for c in ("vib_rms", "current_a", "temp_c", "rpm")]
    quality = {
        "n_samples": n,
        "duration_s": float(ts[-1] - ts[0]) if n > 1 else 0.0,
        "valid_fraction": valid_frac,
        "frozen": frozen,
        "dropout": dropout,
        "low_quality": bool(min(core) < min_valid_fraction) if core else True,
    }
    return feats, quality


class Windower:
    """Accumulates samples and emits a FeatureWindow every `window_s` seconds."""

    def __init__(self, cfg: Config, experiment_id: str):
        w = cfg.thresholds["windowing"]
        dq = cfg.thresholds["data_quality"]
        self.window_s = float(w["window_s"])
        self.min_valid = float(w["min_valid_fraction"])
        self.frozen_channels = dq["frozen_channels"]
        self.eps = float(dq["frozen_std_epsilon"])
        self.dropout_fraction = float(dq["dropout_fraction"])
        self.experiment_id = experiment_id
        self._buf: list[Sample] = []
        self._start: float | None = None

    def push(self, s: Sample) -> FeatureWindow | None:
        if self._start is None:
            self._start = s.ts
        if s.ts >= self._start + self.window_s and self._buf:
            win = self._emit()
            self._start = self._start + self.window_s * max(1, int((s.ts - self._start) // self.window_s))
            self._buf = [s]
            return win
        self._buf.append(s)
        return None

    def flush(self) -> FeatureWindow | None:
        if len(self._buf) >= 3:
            win = self._emit()
            self._buf = []
            return win
        return None

    def _emit(self) -> FeatureWindow:
        feats, quality = compute_features(self._buf, self.frozen_channels, self.eps, self.dropout_fraction, self.min_valid)
        return FeatureWindow(
            window_id=None,
            experiment_id=self.experiment_id,
            asset_id=self._buf[0].asset_id,
            start=self._start,
            end=self._start + self.window_s,
            features=feats,
            quality=quality,
        )
