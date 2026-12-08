"""Turn raw steelsim telemetry into one-minute windows of engineering indicators per plant unit.

Raw signals swing with every heat, slab and product, so a plain z-score on them raises constant false
alarms. The indicators below are ratios and differences that stay nearly constant while the equipment is
healthy (nozzle capacity, water in minus water out, burner output per valve %...). Their normal values are
learned from normal runs (detection/baseline.py), not copied from the simulator's parameters.

An indicator is left out of a window when it does not apply (caster stopped, argon off, pump on standby).
"""

from __future__ import annotations

import datetime as dt
import math
from collections import defaultdict
from typing import Any, Callable

import numpy as np

from ..schema import UNITS, FeatureWindow, asset_id

TELEMETRY, PROCESS_EVENT, ACK = "steelsim.telemetry/1", "steelsim.event/1", "steelsim.command_ack/1"
MIN_SAMPLES_FOR_FREEZE = 10
# Liquidus range of the grades this plant makes (SAE1045 ... SAE1008)
LIQUIDUS_MIN_C, LIQUIDUS_MAX_C = 1495.0, 1532.0


def parse_ts(s: str) -> float:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def wet_bulb_c(t_c: float, rh: float) -> float:
    """Stull (2011) wet-bulb approximation from dry-bulb temperature and relative humidity."""
    rh = min(max(rh, 5.0), 99.0)
    return (t_c * math.atan(0.151977 * math.sqrt(rh + 8.313659)) + math.atan(t_c + rh) - math.atan(rh - 1.676331)
            + 0.00391838 * rh ** 1.5 * math.atan(0.023101 * rh) - 4.686035)


class _Stats:
    """Accessor over one window: m(signal) = mean, s(signal) = standard deviation, or None."""

    def __init__(self, values: dict[str, list[float]], setpoints: dict[str, list[float]]):
        self.mean = {k: float(np.mean(v)) for k, v in values.items() if v}
        self.std = {k: float(np.std(v)) for k, v in values.items() if len(v) >= 5}
        self.sp = {k: float(np.mean(v)) for k, v in setpoints.items() if v}

    def m(self, name: str) -> float | None:
        return self.mean.get(name)

    def all(self, *names: str) -> list[float] | None:
        out = [self.mean.get(n) for n in names]
        return None if any(v is None for v in out) else out      # type: ignore[return-value]


def _eaf(w: _Stats) -> dict[str, float]:
    f: dict[str, float] = {}
    for n in range(1, 11):
        if v := w.all(f"panel_{n}_flow_in_m3h", f"panel_{n}_flow_out_m3h"):
            f[f"panel_water_loss.p{n}"] = v[0] - v[1]
    for n in range(1, 7):
        if (t := w.m(f"shell_tc_{n}_c")) is not None:
            f[f"shell_temp.t{n}"] = t
    if (h2 := w.m("offgas_h2_pct")) is not None:
        f["offgas_h2"] = h2
    return f


def _lf(w: _Stats) -> dict[str, float]:
    v = w.all("argon_flow_nlmin", "argon_pressure_bar")
    sd = w.std.get("argon_flow_nlmin")
    if v and sd is not None and v[0] > 60.0 and sd < 0.1 * v[0]:
        # back pressure above the ~2 bar needed to push against the steel column
        return {"argon_resistance": 1000.0 * (v[1] - 2.0) / v[0]}
    return {}


def _caster(w: _Stats) -> dict[str, float]:
    f: dict[str, float] = {}
    speed = w.m("casting_speed_mpm")
    if speed is None or speed < 0.4:
        return f
    for n in range(1, 9):
        v = w.all(f"spray_flow_lmin_z{n}", f"spray_pressure_bar_z{n}")
        if v and v[1] > 1.1:
            f[f"spray_capacity.z{n}"] = v[0] / math.sqrt(v[1] - 1.0)      # nozzle flow coefficient
    v = w.all("stopper_position_pct", "tundish_weight_t")
    if v and v[1] > 5.0 and w.std.get("casting_speed_mpm", 1.0) < 0.02:
        f["nozzle_resistance"] = v[0] * math.sqrt(v[1]) / speed           # stopper opening needed per unit of flow
    for face in ("fixed", "loose", "left", "right"):
        if (q := w.m(f"mould_water_flow_m3h_{face}")) is not None:
            f[f"mould_water_flow.{face}"] = q
    if "mould_level_mm" in w.std:
        f["mould_level_std"] = w.std["mould_level_mm"]
    if (sh := w.m("superheat_c")) is not None:
        f["superheat"] = sh
        if (t := w.m("tundish_temp_c")) is not None:
            # thermocouple and superheat must imply a liquidus this plant can actually make
            liq = t - sh
            f["tundish_temp_mismatch"] = max(liq - LIQUIDUS_MAX_C, LIQUIDUS_MIN_C - liq, 0.0)
    return f


def _reheat(w: _Stats) -> dict[str, float]:
    f: dict[str, float] = {}
    ratio, fuel_sum = 0.0, 0.0
    for z in ("preheat", "heating", "soak"):
        v = w.all(f"zone_temp_c_{z}_top", f"zone_temp_c_{z}_bottom")
        sp = w.sp.get(f"zone_temp_c_{z}_top")
        if v and sp:
            f[f"zone_temp_deficit.{z}"] = sp - 0.5 * (v[0] + v[1])
        v = w.all(f"fuel_flow_nm3h_{z}", f"fuel_valve_pct_{z}", f"air_fuel_ratio_{z}")
        if v:
            if v[1] > 10.0:
                f[f"burner_output.{z}"] = v[0] / v[1]
            ratio += v[0] * v[2]
            fuel_sum += v[0]
    if (o2 := w.m("flue_o2_pct")) is not None and fuel_sum > 0:
        f["flue_o2_residual"] = o2 - 17.0 * (ratio / fuel_sum - 1.0)      # O2 not explained by the metered air
    if (co := w.m("flue_co_ppm")) is not None:
        f["flue_co"] = co
    v = w.all("recuperator_air_out_c", "recuperator_flue_in_c")
    if v and v[1] > 300.0:
        f["recuperator_effectiveness"] = (v[0] - 25.0) / (v[1] - 25.0)
    return f


def _mill(w: _Stats) -> dict[str, float]:
    f: dict[str, float] = {}
    for name, sig in (("bearing_vibration", "stand_vibration_mms_f{}"), ("bearing_temp_excess", "bearing_temp_c_f{}")):
        v = w.all(*(sig.format(n) for n in range(1, 7)))
        if v:
            mid = float(np.median(v))      # compare each stand with its neighbours: same strip, same water
            for n, x in enumerate(v, 1):
                f[f"{name}.f{n}"] = x / mid if name == "bearing_vibration" else x - mid
    return f


def _utilities(w: _Stats) -> dict[str, float]:
    f: dict[str, float] = {}
    if v := w.all("cw_supply_temp_c", "ambient_temp_c", "ambient_rh_pct"):
        f["tower_approach"] = v[0] - wet_bulb_c(v[1], v[2])
    if (n := w.m("cooling_tower_fans_running")) is not None:
        f["fans_running"] = n
    for i in (1, 2, 3):
        v = w.all(f"cw_pump_{i}_pressure_bar", f"cw_pump_{i}_current_a")
        if v and v[1] > 50.0:
            f[f"pump_head.pump{i}"] = v[0]
    return f


INDICATORS: dict[str, Callable[[_Stats], dict[str, float]]] = {
    "eaf": _eaf, "lf": _lf, "caster": _caster, "reheat": _reheat, "mill": _mill, "utilities": _utilities}


class Aggregator:
    """Feed it telemetry messages; it returns finished windows, one per unit per `window_s`."""

    def __init__(self, experiment_id: str, window_s: float = 60.0):
        self.experiment_id = experiment_id
        self.window_s = window_s
        self.plant_id = "steel01"
        self._start: float | None = None
        self._last_ts: str | None = None
        self._last_t = 0.0
        self._seq: dict[tuple[str, str], int] = {}
        self.lost_messages = 0
        self._reset()

    def _reset(self) -> None:
        self._val: dict[str, dict[str, list[float]]] = {u: defaultdict(list) for u in UNITS}
        self._sp: dict[str, dict[str, list[float]]] = {u: defaultdict(list) for u in UNITS}
        self._n: dict[str, dict[str, int]] = {u: defaultdict(int) for u in UNITS}

    def push(self, msg: dict[str, Any]) -> list[FeatureWindow]:
        unit = msg["unit"]
        if unit not in INDICATORS:
            return []
        if msg["ts"] != self._last_ts:           # parsing dates is slow; many messages share a timestamp
            self._last_ts, self._last_t = msg["ts"], parse_ts(msg["ts"])
        t = self._last_t
        self.plant_id = msg["plant"]
        key = (unit, msg["equipment"])
        prev = self._seq.get(key)
        if prev is not None and msg["seq"] > prev + 1:
            self.lost_messages += msg["seq"] - prev - 1
        self._seq[key] = msg["seq"]

        done: list[FeatureWindow] = []
        if self._start is None:
            self._start = t - t % self.window_s
        elif t >= self._start + self.window_s:
            done = self.flush()
            self._start = t - t % self.window_s
        val, sps, n = self._val[unit], self._sp[unit], self._n[unit]
        for name, s in msg["signals"].items():
            n[name] += 1
            if s["v"] is not None and s["q"] == "good":
                val[name].append(s["v"])
            if s.get("sp") is not None:
                sps[name].append(s["sp"])
        return done

    def flush(self) -> list[FeatureWindow]:
        if self._start is None:
            return []
        out = []
        for u in UNITS:
            if not self._n[u]:
                continue
            w = _Stats(self._val[u], self._sp[u])
            frozen = [k for k, v in self._val[u].items() if len(v) >= MIN_SAMPLES_FOR_FREEZE and min(v) == max(v)]
            missing = {k: round(1 - len(self._val[u].get(k, ())) / c, 3) for k, c in self._n[u].items()
                       if c >= MIN_SAMPLES_FOR_FREEZE and len(self._val[u].get(k, ())) < c}
            out.append(FeatureWindow(None, self.experiment_id, asset_id(self.plant_id, u), self._start,
                                     self._start + self.window_s, {k: round(v, 4) for k, v in w.mean.items()},
                                     {k: round(v, 5) for k, v in INDICATORS[u](w).items()},
                                     {"frozen": frozen, "missing": missing}))
        self._reset()
        return out
