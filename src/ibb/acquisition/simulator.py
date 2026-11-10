"""Synthetic test bench - lets the whole pipeline run before hardware arrives.

Produces the *same packet stream* the ESP32 firmware sends (10 Hz, one value per channel),
so everything downstream is identical for simulated and real data.

The physics is deliberately simple but captures the temporal signatures the project relies on:
  * mechanical_imbalance: vibration rises with rpm^2 first; current, then temperature, then
    rpm stability degrade later.
  * loose_mounting: intermittent, impulsive vibration (high crest factor) and rpm jitter;
    little change in current.
  * increased_load: current rises and rpm falls together; temperature follows with a lag.
  * sensor_fault: a channel freezes or drops out while the machine itself is fine.
  * restricted_flow (pump only): flow drops; current falls slightly; rpm rises slightly.

Per-run randomness (fault magnitudes, noise, benign transients) makes some cases genuinely
ambiguous, which is what the uncertainty handling and historical memory are meant to address.
These are NOT real measurements; replace with recorded bench data as soon as it exists.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterator

import numpy as np

from ..schema import Q_OUT_OF_RANGE, Q_SENSOR_ERROR, Sample

SCENARIOS = (
    "normal",
    "mechanical_imbalance",
    "loose_mounting",
    "increased_load",
    "sensor_fault",
    "restricted_flow",
)


@dataclass
class ScenarioSpec:
    label: str = "normal"
    duration_s: float = 600.0
    onset_s: float = 200.0
    ramp_s: float = 150.0
    seed: int = 0
    start_ts: float = 1_793_000_000.0  # arbitrary fixed epoch for reproducibility
    asset_id: str = "motor-01"
    sample_rate_hz: float = 10.0
    variant: str | None = None         # sensor_fault: frozen_temp | current_dropout
    pump: bool = False
    params: dict = field(default_factory=dict)  # filled with the realised random parameters

    def __post_init__(self):
        if self.label not in SCENARIOS:
            raise ValueError(f"unknown scenario {self.label!r}; choose from {SCENARIOS}")
        if self.label == "restricted_flow":
            self.pump = True


def _ramp(t: np.ndarray, onset: float, ramp: float) -> np.ndarray:
    return np.clip((t - onset) / max(ramp, 1e-6), 0.0, 1.0)


def simulate_run(spec: ScenarioSpec) -> tuple[list[Sample], dict]:
    """Return (samples, ground_truth). Ground truth records fault label, onset and parameters."""
    rng = np.random.default_rng(spec.seed)
    fs = spec.sample_rate_hz
    n = int(spec.duration_s * fs)
    t = np.arange(n) / fs
    dt = 1.0 / fs

    # ---- run-level operating point (small run-to-run variation, like re-mounting the bench) ----
    rpm0 = 3000.0 * (1 + rng.normal(0, 0.008))
    vib0 = 0.20 * (1 + rng.normal(0, 0.05))
    crest0 = 1.45 + rng.normal(0, 0.03)
    i0 = 0.80 * (1 + rng.normal(0, 0.02))
    t_amb = 24.0 + rng.normal(0, 1.0)
    k_th = 18.0       # degC per A^2 at steady state
    tau_th = 120.0    # thermal time constant (s)
    flow0 = 12.0 * (1 + rng.normal(0, 0.02))

    s = _ramp(t, spec.onset_s, spec.ramp_s)

    def lag(d: float) -> np.ndarray:
        return _ramp(t, spec.onset_s + d, spec.ramp_s)

    vib_add = np.zeros(n)
    crest_add = np.zeros(n)
    i_add = np.zeros(n)
    rpm_add = np.zeros(n)
    rpm_jitter = np.full(n, 6.0)
    flow_add = np.zeros(n)
    label = spec.label
    p: dict = {}

    if label == "mechanical_imbalance":
        p["vib_gain"] = rng.uniform(0.20, 0.40)
        p["crest_gain"] = rng.uniform(0.0, 0.25)      # occasionally looks a little impulsive
        p["i_gain"] = rng.uniform(0.04, 0.10)
        p["jitter_gain"] = rng.uniform(10, 30)
        p["i_lag_s"] = rng.uniform(25, 60)
        p["jitter_lag_s"] = rng.uniform(60, 120)
        vib_add += p["vib_gain"] * s
        crest_add += p["crest_gain"] * s
        i_add += p["i_gain"] * lag(p["i_lag_s"])
        rpm_jitter += p["jitter_gain"] * lag(p["jitter_lag_s"])
    elif label == "loose_mounting":
        p["vib_gain"] = rng.uniform(0.08, 0.20)
        p["crest_gain"] = rng.uniform(0.15, 1.5)       # sometimes barely impulsive
        p["jitter_gain"] = rng.uniform(8, 25)
        p["i_gain"] = rng.uniform(0.0, 0.03)
        # intermittent rattling: two-state Markov process, more 'on' as severity grows
        burst = np.zeros(n)
        state = 0
        for k in range(n):
            if s[k] <= 0:
                continue
            p_on, p_off = 0.02 * s[k], 0.03
            state = 1 if (state == 0 and rng.random() < p_on) or (state == 1 and rng.random() > p_off) else 0
            burst[k] = state
        vib_add += p["vib_gain"] * s * (0.5 + burst)
        crest_add += p["crest_gain"] * s * (0.4 + burst)
        rpm_jitter += p["jitter_gain"] * s
        i_add += p["i_gain"] * s
    elif label == "increased_load":
        p["i_gain"] = rng.uniform(0.25, 0.45)
        p["vib_gain"] = rng.uniform(0.0, 0.04)
        p["jitter_gain"] = rng.uniform(0, 8)
        i_add += p["i_gain"] * s
        rpm_add -= 900.0 * p["i_gain"] * s            # torque-speed droop
        vib_add += p["vib_gain"] * s
        rpm_jitter += p["jitter_gain"] * s
    elif label == "restricted_flow":
        p["flow_drop"] = rng.uniform(4.0, 8.0)
        flow_add -= p["flow_drop"] * s
        i_add -= 0.06 * s
        rpm_add += 40.0 * s
    elif label == "sensor_fault":
        p["variant"] = spec.variant or rng.choice(["frozen_temp", "current_dropout"])

    # ---- true physical signals ----
    rpm_true = rpm0 + rpm_add
    vib_true = vib0 * (rpm_true / rpm0) ** 2 + vib_add * (rpm_true / rpm0) ** 2
    i_true = i0 + i_add
    temp_true = np.empty(n)
    temp_true[0] = t_amb + k_th * i_true[0] ** 2
    for k in range(1, n):
        target = t_amb + k_th * i_true[k] ** 2
        temp_true[k] = temp_true[k - 1] + dt / tau_th * (target - temp_true[k - 1])

    # ---- benign disturbances in any run (bench knocks, ambient drift) ----
    temp_true += np.linspace(0, rng.uniform(-0.4, 0.6), n)
    if rng.random() < 0.6:
        k0 = int(rng.uniform(0.05, 0.95) * n)
        k1 = min(n, k0 + int(rng.uniform(2, 7) * fs))  # shorter than the persistence filter
        vib_true[k0:k1] += rng.uniform(0.1, 0.4)
        crest_add[k0:k1] += rng.uniform(0.3, 1.0)

    # ---- sensor measurement models ----
    vib_rms = np.abs(vib_true + rng.normal(0, 0.04 * vib0, n))
    crest = crest0 + crest_add + rng.normal(0, 0.05, n)
    vib_peak = vib_rms * np.maximum(crest, 1.0)
    current = i_true + rng.normal(0, 0.010, n)
    temp = np.round((temp_true + rng.normal(0, 0.04, n)) / 0.0625) * 0.0625   # DS18B20 12-bit
    rpm = rpm_true + rng.normal(0, 1, n) * rpm_jitter
    flow = (flow0 + flow_add + rng.normal(0, 0.15, n)) if spec.pump else None

    current_v: list[float | None] = list(current)
    temp_v: list[float | None] = list(temp)
    flags = np.zeros(n, dtype=int)

    if label == "sensor_fault":
        on = t >= spec.onset_s
        if p["variant"] == "frozen_temp":
            frozen_val = float(temp[np.argmax(on)])
            for k in np.where(on)[0]:
                temp_v[k] = frozen_val   # silent failure: no error flag
        else:
            for k in np.where(on)[0]:
                prob = 0.15 + 0.45 * s[k]
                if rng.random() < prob:
                    if rng.random() < 0.7:
                        current_v[k] = None
                        flags[k] |= Q_SENSOR_ERROR
                    else:
                        current_v[k] = 9.9      # implausible spike (above sensor range)
                        flags[k] |= Q_OUT_OF_RANGE

    samples = []
    for k in range(n):
        samples.append(
            Sample(
                ts=spec.start_ts + float(t[k]),
                seq=k,
                asset_id=spec.asset_id,
                values={
                    "vib_rms": float(vib_rms[k]),
                    "vib_peak": float(vib_peak[k]),
                    "current_a": None if current_v[k] is None else float(current_v[k]),
                    "temp_c": None if temp_v[k] is None else float(temp_v[k]),
                    "rpm": float(rpm[k]),
                    "flow_lpm": None if flow is None else float(flow[k]),
                },
                flags=int(flags[k]),
            )
        )

    spec.params = {k: (v.item() if hasattr(v, "item") else v) for k, v in p.items()}
    truth = {
        "label": label,
        "fault_onset_ts": None if label == "normal" else spec.start_ts + spec.onset_s,
        "fault_removed_ts": None,
        "variant": spec.params.get("variant"),
        "seed": spec.seed,
        "params": spec.params,
        "source": "simulator",
    }
    return samples, truth


def iter_realtime(samples: list[Sample], speed: float = 1.0) -> Iterator[Sample]:
    """Replay samples with wall-clock pacing (speed=10 -> 10x faster than real time)."""
    import time

    if not samples:
        return
    t0_wall, t0_data = time.time(), samples[0].ts
    for smp in samples:
        due = t0_wall + (smp.ts - t0_data) / speed
        delay = due - time.time()
        if delay > 0:
            time.sleep(delay)
        yield smp


def default_onset(duration_s: float) -> float:
    return math.floor(duration_s * 0.33)
