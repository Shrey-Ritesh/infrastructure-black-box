"""Turn feature windows into structured events using persistence-filtered state machines.

Each rule is a small state machine:
    idle --(exceed `persist` consecutive windows)--> active (event emitted, start = first exceeding window)
    active --(normal for `clear` consecutive windows)--> idle (event closed, end = last exceeding window)
Single noisy windows therefore never create events.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from ..config import Config
from ..schema import Event, FeatureWindow
from .baseline import Baseline
from .isolation import IsolationDetector

DETECTOR_VERSION = "rules-v1"


def sensor_of(feature: str) -> str:
    if feature.startswith("vib"):
        return "vibration"
    if feature.startswith("current"):
        return "current"
    if feature.startswith("temp"):
        return "temperature"
    if feature.startswith("rpm"):
        return "rpm"
    if feature.startswith("flow"):
        return "flow"
    return "multi"


CHANNEL_OF_SENSOR = {"vibration": "vib_rms", "current": "current_a", "temperature": "temp_c", "rpm": "rpm", "flow": "flow_lpm"}


@dataclass
class _RuleState:
    count: int = 0
    pending: list[FeatureWindow] = field(default_factory=list)
    clear_count: int = 0
    event: Event | None = None


@dataclass
class _Check:
    """Result of evaluating one rule on one window."""

    exceed: bool
    value: float | None
    baseline: float | None
    deviation: float | None


class EventDetector:
    def __init__(self, cfg: Config, baseline: Baseline, experiment_id: str, iforest: IsolationDetector | None = None):
        self.cfg = cfg
        self.baseline = baseline
        self.experiment_id = experiment_id
        self.rules: dict = cfg.thresholds["rules"]
        self.dq = cfg.thresholds["data_quality"]
        self.ifcfg = cfg.thresholds.get("isolation_forest", {})
        self.iforest = iforest if self.ifcfg.get("enabled", False) else None
        self.state: dict[str, _RuleState] = {}
        trend_n = max((r.get("trend_windows", 12) for r in self.rules.values()), default=12)
        self._temp_hist: deque[tuple[float, float]] = deque(maxlen=trend_n)

    # ------------------------------------------------------------------ rule evaluation
    def _derived(self, w: FeatureWindow) -> dict[str, float]:
        feats = dict(w.features)
        if "temp_c_mean" in feats and "temp_c" not in w.quality.get("frozen", []):
            self._temp_hist.append(((w.start + w.end) / 2, feats["temp_c_mean"]))
        if len(self._temp_hist) == self._temp_hist.maxlen:
            t = np.array([h[0] for h in self._temp_hist])
            y = np.array([h[1] for h in self._temp_hist])
            feats["temp_c_trend"] = float(np.polyfit(t - t[0], y, 1)[0] * 60.0)  # degC per minute
        return feats

    def _check(self, rule: dict, feats: dict[str, float], w: FeatureWindow) -> _Check:
        f = rule["feature"]
        v = feats.get(f)
        chan = CHANNEL_OF_SENSOR.get(sensor_of(f))
        unusable = chan in w.quality.get("dropout", []) or chan in w.quality.get("frozen", [])
        if v is None or unusable:
            return _Check(False, v, None, None)
        sign = 1.0 if rule["direction"] == "high" else -1.0
        base = self.baseline.mean(f)
        if "z" in rule:
            z = self.baseline.z(f, v)
            if z is None:
                return _Check(False, v, base, None)
            return _Check(sign * z >= rule["z"], v, base, z)
        if "delta" in rule:
            if base is None:
                return _Check(False, v, None, None)
            d = v - base
            return _Check(sign * d >= rule["delta"], v, base, d)
        return _Check(sign * v >= rule["abs"], v, None, v)

    # ------------------------------------------------------------------ state machine
    def _step(self, name: str, w: FeatureWindow, chk: _Check, make_event: Callable[[list[FeatureWindow], _Check], Event],
              persist: int, clear: int) -> list[tuple[Event, bool]]:
        st = self.state.setdefault(name, _RuleState())
        changes: list[tuple[Event, bool]] = []
        if st.event is None:
            if chk.exceed:
                st.count += 1
                st.pending.append(w)
                if st.count >= persist:
                    st.event = make_event(st.pending, chk)
                    st.clear_count = 0
                    changes.append((st.event, True))
            else:
                st.count, st.pending = 0, []
        else:
            ev = st.event
            if chk.exceed:
                st.clear_count = 0
                ev.window_ids.append(w.window_id)
                ev.details["last_exceed_end"] = w.end
                if chk.deviation is not None and abs(chk.deviation) > abs(ev.score):
                    ev.score = abs(chk.deviation)
                    ev.details["peak_value"] = chk.value
                changes.append((ev, False))
            else:
                st.clear_count += 1
                if st.clear_count >= clear:
                    ev.end_time = ev.details.get("last_exceed_end", w.start)
                    changes.append((ev, False))
                    self.state[name] = _RuleState()
        return changes

    def _new_event(self, event_type: str, sensor: str, feature: str, severity: str, detector: str,
                   windows: list[FeatureWindow], chk: _Check, quality_flag: str = "valid", **details) -> Event:
        return Event(
            event_id=None,
            asset_id=windows[0].asset_id,
            experiment_id=self.experiment_id,
            start_time=windows[0].start,
            end_time=None,
            event_type=event_type,
            sensor_name=sensor,
            feature=feature,
            observed_value=float(chk.value) if chk.value is not None else float("nan"),
            baseline_value=chk.baseline,
            deviation=chk.deviation,
            detector=detector,
            score=abs(chk.deviation) if chk.deviation is not None else 1.0,
            severity=severity,
            quality_flag=quality_flag,
            window_ids=[x.window_id for x in windows],
            details={"last_exceed_end": windows[-1].end, "peak_value": chk.value, **details},
        )

    # ------------------------------------------------------------------ public API
    def process(self, w: FeatureWindow) -> list[tuple[Event, bool]]:
        """Returns [(event, is_new)] for events created or updated by this window."""
        feats = self._derived(w)
        changes: list[tuple[Event, bool]] = []

        for name, rule in self.rules.items():
            chk = self._check(rule, feats, w)
            f = rule["feature"]

            def mk(ws, c, name=name, rule=rule, f=f):
                return self._new_event(name, sensor_of(f), f, rule.get("severity", "warning"), DETECTOR_VERSION, ws, c,
                                       quality_flag="low_quality" if any(x.quality.get("low_quality") for x in ws) else "valid",
                                       rule={k: v for k, v in rule.items() if k != "feature"})

            changes += self._step(name, w, chk, mk, int(rule.get("persist", 3)), int(rule.get("clear", 4)))

        # data-quality events (run on every window, including low-quality ones)
        for ch in self.dq["frozen_channels"]:
            chk = _Check(ch in w.quality.get("frozen", []), w.features.get(f"{ch}_mean"), None, None)
            changes += self._step(f"sensor_frozen:{ch}", w, chk,
                                  lambda ws, c, ch=ch: self._new_event("sensor_frozen", sensor_of(ch), f"{ch}_std", "warning",
                                                                       DETECTOR_VERSION, ws, c, quality_flag="sensor_suspect",
                                                                       channel=ch, explanation="channel shows zero variance"),
                                  int(self.dq["frozen_persist"]), 2)
        for ch in ("vib_rms", "current_a", "temp_c", "rpm"):
            vf = w.quality.get("valid_fraction", {}).get(ch, 1.0)
            chk = _Check(ch in w.quality.get("dropout", []), vf, 1.0, vf - 1.0)
            changes += self._step(f"sensor_dropout:{ch}", w, chk,
                                  lambda ws, c, ch=ch: self._new_event("sensor_dropout", sensor_of(ch), f"{ch}_valid_fraction",
                                                                       "warning", DETECTOR_VERSION, ws, c,
                                                                       quality_flag="sensor_suspect", channel=ch,
                                                                       explanation="missing or out-of-range readings"),
                                  int(self.dq["dropout_persist"]), 2)

        if self.iforest is not None:
            sc = self.iforest.score(feats)
            chk = _Check(sc is not None and sc < self.ifcfg["score_threshold"], sc, self.ifcfg["score_threshold"], sc)
            changes += self._step("multivariate_anomaly", w, chk,
                                  lambda ws, c: self._new_event("multivariate_anomaly", "multi", "iforest_score", "info",
                                                                "iforest-v1", ws, c),
                                  int(self.ifcfg.get("persist", 4)), int(self.ifcfg.get("clear", 4)))
        return changes

    def close_all(self, end_ts: float) -> list[Event]:
        """End of run: close every active event."""
        closed = []
        for name, st in list(self.state.items()):
            if st.event is not None:
                st.event.end_time = st.event.details.get("last_exceed_end", end_ts)
                closed.append(st.event)
            self.state[name] = _RuleState()
        return closed

    def active_events(self) -> list[Event]:
        return [st.event for st in self.state.values() if st.event is not None]
