"""Sensor layer: turns a true physical value into what an instrument would report.

    measured = quantise(clip(gain * lag_tau(true) + run_offset + drift + condition_offset + noise))

The quality field describes transport/instrument status only (good / bad = outside the instrument's
range / missing = no value received). It is never a judgement about the process.

Sensor *conditions* (offset, drift, stuck value, dropout, extra noise) can be set by a scenario. They
change what the instrument reports, exactly as a real faulty instrument would, without any label.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from ..core.envelope import Q_BAD, Q_GOOD, Q_MISSING

SENSOR_CONDITIONS = ("offset", "drift_rate", "stuck", "dropout", "noise_gain", "gain")


@dataclass
class SensorSpec:
    sigma: float = 0.0            # absolute noise standard deviation
    sigma_pct: float = 0.0        # noise as % of reading (added to sigma)
    tau: float = 0.0              # first-order lag time constant [s]
    resolution: float = 0.0       # quantisation step (0 = none)
    lo: float = -math.inf         # instrument range
    hi: float = math.inf
    offset_sigma: float = 0.0     # per-run calibration offset spread
    drift_sigma: float = 0.0      # random-walk drift per sqrt(hour)
    dropout_p: float = 0.0        # probability a sample is not received

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "SensorSpec":
        d = dict(d or {})
        known = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        return cls(**known)


class Sensor:
    def __init__(self, name: str, unit: str, spec: SensorSpec, rng: np.random.Generator):
        self.name = name
        self.unit = unit
        self.spec = spec
        self.rng = rng
        self.run_offset = float(rng.normal(0.0, spec.offset_sigma)) if spec.offset_sigma > 0 else 0.0
        self.cond: dict[str, float] = {"offset": 0.0, "drift_rate": 0.0, "stuck": 0.0,
                                       "dropout": 0.0, "noise_gain": 1.0, "gain": 1.0}
        self._y: float | None = None        # lagged value
        self._t: float | None = None        # time of last update
        self._drift = 0.0
        self._cond_drift = 0.0
        self._last_out: float | None = None
        self._nbuf = self._ubuf = None
        self._ni = self._ui = 1 << 30

    def _normal(self) -> float:
        if self._ni >= 1024:
            self._nbuf = self.rng.standard_normal(1024).tolist()
            self._ni = 0
        self._ni += 1
        return self._nbuf[self._ni - 1]

    def _uniform(self) -> float:
        if self._ui >= 1024:
            self._ubuf = self.rng.random(1024).tolist()
            self._ui = 0
        self._ui += 1
        return self._ubuf[self._ui - 1]

    # --- scenario hooks -------------------------------------------------------------
    def set_condition(self, kind: str, value: float) -> None:
        if kind not in SENSOR_CONDITIONS:
            raise KeyError(f"unknown sensor condition {kind!r}; use one of {SENSOR_CONDITIONS}")
        self.cond[kind] = float(value)

    def recalibrate(self) -> None:
        """Maintenance: clears all conditions and accumulated drift."""
        self.cond.update({"offset": 0.0, "drift_rate": 0.0, "stuck": 0.0, "dropout": 0.0,
                          "noise_gain": 1.0, "gain": 1.0})
        self._drift = 0.0
        self._cond_drift = 0.0
        self.run_offset = 0.0

    # --- measurement ----------------------------------------------------------------
    def read(self, true: float | None, t: float) -> tuple[float | None, str]:
        sp = self.spec
        if true is None or (isinstance(true, float) and math.isnan(true)):
            self._t = t
            return None, Q_MISSING
        dt = 0.0 if self._t is None else max(t - self._t, 0.0)
        self._t = t
        if self._y is None or sp.tau <= 0:
            self._y = float(true)
        else:
            self._y += (1.0 - math.exp(-dt / sp.tau)) * (float(true) - self._y)
        if dt > 0:
            hours = dt / 3600.0
            if sp.drift_sigma > 0:
                self._drift += sp.drift_sigma * math.sqrt(hours) * self._normal()
            self._cond_drift += self.cond["drift_rate"] * hours

        p_drop = max(sp.dropout_p, self.cond["dropout"])
        if p_drop > 0 and self._uniform() < p_drop:
            return None, Q_MISSING

        if self.cond["stuck"] > 0.5 and self._last_out is not None:
            return self._last_out, Q_GOOD

        noise_sd = (sp.sigma + abs(self._y) * sp.sigma_pct / 100.0) * self.cond["noise_gain"]
        v = self._y * self.cond["gain"] + self.run_offset + self._drift + self._cond_drift + self.cond["offset"]
        if noise_sd > 0:
            v += noise_sd * self._normal()
        q = Q_GOOD
        if v < sp.lo or v > sp.hi:
            v = min(max(v, sp.lo), sp.hi)
            q = Q_BAD
        if sp.resolution > 0:
            v = round(v / sp.resolution) * sp.resolution
        self._last_out = v
        return v, q


# Default specs by instrument family (docs/PHYSICS.md §9). Units pick one by key.
DEFAULT_SPECS: dict[str, dict[str, Any]] = {
    "tc_furnace":   {"sigma": 1.5, "tau": 20.0, "resolution": 0.1, "lo": 0, "hi": 1600, "offset_sigma": 2.0, "drift_sigma": 0.3},
    "tc_water":     {"sigma": 0.08, "tau": 5.0, "resolution": 0.01, "lo": -10, "hi": 150, "offset_sigma": 0.1},
    "tc_mould":     {"sigma": 0.5, "tau": 1.5, "resolution": 0.1, "lo": 0, "hi": 400, "offset_sigma": 1.0},
    "tc_shell":     {"sigma": 1.0, "tau": 60.0, "resolution": 0.1, "lo": -10, "hi": 600, "offset_sigma": 2.0},
    "tc_oil":       {"sigma": 0.3, "tau": 30.0, "resolution": 0.1, "lo": -10, "hi": 150},
    "tc_bearing":   {"sigma": 0.3, "tau": 20.0, "resolution": 0.1, "lo": -10, "hi": 150},
    "pyrometer":    {"sigma": 4.0, "tau": 0.3, "resolution": 1.0, "lo": 600, "hi": 1400, "offset_sigma": 3.0},
    "pyro_strip":   {"sigma": 4.0, "tau": 0.2, "resolution": 1.0, "lo": 400, "hi": 1300, "offset_sigma": 3.0},
    "scanner":      {"sigma": 3.0, "tau": 5.0, "resolution": 1.0, "lo": 0, "hi": 600},
    "flow":         {"sigma_pct": 0.8, "tau": 1.0, "resolution": 0.1, "lo": 0, "hi": 1e7, "offset_sigma": 0.0},
    "pressure":     {"sigma_pct": 0.2, "tau": 0.3, "resolution": 0.01, "lo": -1e6, "hi": 1e6},
    "draft":        {"sigma": 0.6, "tau": 0.5, "resolution": 0.1, "lo": -200, "hi": 200},
    "gas":          {"sigma": 0.08, "tau": 20.0, "resolution": 0.01, "lo": 0, "hi": 100},
    "gas_ppm":      {"sigma": 5.0, "tau": 20.0, "resolution": 1.0, "lo": 0, "hi": 20000},
    "level":        {"sigma": 0.3, "tau": 0.1, "resolution": 0.1, "lo": -50, "hi": 50},
    "position":     {"sigma": 0.15, "tau": 0.2, "resolution": 0.1, "lo": -1e6, "hi": 1e6},
    "electrical":   {"sigma_pct": 0.5, "tau": 0.2, "resolution": 0.001, "lo": -1e9, "hi": 1e9},
    "speed":        {"sigma_pct": 0.1, "tau": 0.2, "resolution": 0.001, "lo": -1e6, "hi": 1e6},
    "force":        {"sigma_pct": 0.8, "tau": 0.1, "resolution": 0.01, "lo": -1, "hi": 60},
    "weight":       {"sigma": 0.05, "tau": 1.0, "resolution": 0.01, "lo": 0, "hi": 500},
    "vibration":    {"sigma_pct": 4.0, "tau": 2.0, "resolution": 0.01, "lo": 0, "hi": 100},
    "gauge":        {"sigma": 0.004, "tau": 0.1, "resolution": 0.001, "lo": 0, "hi": 100},
    "gauge_width":  {"sigma": 0.6, "tau": 0.1, "resolution": 0.1, "lo": 0, "hi": 3000},
    "ambient":      {"sigma": 0.1, "tau": 30.0, "resolution": 0.1, "lo": -40, "hi": 60},
    "humidity":     {"sigma": 0.5, "tau": 30.0, "resolution": 0.1, "lo": 0, "hi": 100},
    "counter":      {"resolution": 0.1},
    "exact":        {},
    # spot measurements (no lag)
    "dip":          {"sigma": 3.0, "resolution": 1.0, "lo": 1000, "hi": 1800},
    "lab":          {"sigma": 0.0, "resolution": 0.001},
}


def make_spec(kind: str, **overrides: Any) -> SensorSpec:
    d = dict(DEFAULT_SPECS.get(kind, {}))
    d.update(overrides)
    return SensorSpec.from_dict(d)
