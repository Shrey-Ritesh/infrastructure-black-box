"""Base class for plant units, and the shared plant context.

A unit
  * keeps its true physical state and steps it with ``step(dt)``
  * writes true values into ``self.true`` and setpoints into ``self.sp`` every step
  * registers each published signal once (equipment, unit of measure, instrument kind, rate)
  * emits process events (phase changes, spot measurements, material movements)
  * exposes named condition parameters (``self.cond``) that scenarios and commands may change

The base class turns registered signals into batched telemetry messages at each signal's own rate,
passing every value through its Sensor. Nothing here evaluates the data.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..instrumentation.sensor import Sensor, make_spec
from . import envelope
from .rng import RngFactory


@dataclass
class PlantContext:
    plant_id: str
    rng: RngFactory
    config: dict[str, Any]
    emit: Callable[[dict[str, Any]], None]
    now: Callable[[], float]          # simulated seconds since start
    ts: Callable[[], float]           # absolute simulated epoch seconds
    ambient: dict[str, float] = field(default_factory=lambda: {"temp_c": 30.0, "rh_pct": 60.0,
                                                                "cw_supply_c": 30.0, "wetbulb_c": 24.0})


@dataclass
class _Signal:
    name: str
    unit: str
    equipment: str
    rate: float
    sensor: Sensor
    has_sp: bool


class Unit:
    name = "unit"

    def __init__(self, ctx: PlantContext, cfg: dict[str, Any] | None = None):
        self.ctx = ctx
        self.cfg = cfg or {}
        self.rng = ctx.rng.get(f"unit.{self.name}")
        self.true: dict[str, float | None] = {}
        self.sp: dict[str, float] = {}
        self.cond: dict[str, Any] = {}
        self._signals: dict[str, _Signal] = {}
        self._groups: dict[tuple[str, float], list[_Signal]] = {}
        self._next_due: dict[tuple[str, float], float] = {}
        self._seq: dict[str, int] = {}
        self._spot_sensors: dict[str, Sensor] = {}
        self.material_ids: dict[str, dict[str, Any]] = {}

    # ---- registration -----------------------------------------------------------------
    def register(self, equipment: str, name: str, unit: str, kind: str, rate: float,
                 has_sp: bool = False, **spec: Any) -> None:
        if name in self._signals:
            raise ValueError(f"{self.name}: duplicate signal {name}")
        sensor = Sensor(name, unit, make_spec(kind, **spec), self.ctx.rng.get(f"sensor.{self.name}.{name}"))
        sig = _Signal(name, unit, equipment, float(rate), sensor, has_sp)
        self._signals[name] = sig
        key = (equipment, float(rate))
        self._groups.setdefault(key, []).append(sig)
        self._next_due.setdefault(key, 0.0)

    def signal_specs(self) -> list[dict[str, Any]]:
        return [{"unit": self.name, "equipment": s.equipment, "signal": s.name, "uom": s.unit,
                 "rate_s": s.rate, "has_setpoint": s.has_sp} for s in self._signals.values()]

    def sensor(self, name: str) -> Sensor:
        return self._signals[name].sensor

    # ---- per-step hooks (override) --------------------------------------------------------
    def step(self, dt: float) -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    def heat_to_cooling_water_mw(self) -> float:
        """Heat this unit rejects to the shared cooling-water circuit (for the utilities model)."""
        return 0.0

    def electrical_load_mw(self) -> float:
        return 0.0

    # ---- publishing -----------------------------------------------------------------------
    def publish_due(self) -> None:
        t = self.ctx.now()
        for key, sigs in self._groups.items():
            if t + 1e-9 < self._next_due[key]:
                continue
            equipment, rate = key
            # keep a fixed grid even if a step is skipped
            while self._next_due[key] <= t + 1e-9:
                self._next_due[key] += rate
            out = {}
            for s in sigs:
                v, q = s.sensor.read(self.true.get(s.name), t)
                out[s.name] = envelope.signal_value(v, q, self.sp.get(s.name) if s.has_sp else None)
            seq = self._seq.get(equipment, 0) + 1
            self._seq[equipment] = seq
            self.ctx.emit(envelope.telemetry(self.ctx.ts(), seq, self.ctx.plant_id, self.name, equipment,
                                             self.material_ids.get(equipment, {}), out))

    def event(self, equipment: str, name: str, data: dict[str, Any] | None = None,
              material: dict[str, Any] | None = None) -> None:
        mat = material if material is not None else self.material_ids.get(equipment, {})
        self.ctx.emit(envelope.event(self.ctx.ts(), self.ctx.plant_id, self.name, equipment, name, mat, data))

    def spot(self, name: str, true: float, kind: str = "dip", **spec: Any) -> float | None:
        """A spot measurement (temperature dip, lab analysis) through its own instrument model."""
        s = self._spot_sensors.get(name)
        if s is None:
            s = Sensor(name, "", make_spec(kind, **spec), self.ctx.rng.get(f"spot.{self.name}.{name}"))
            self._spot_sensors[name] = s
        v, _q = s.read(true, self.ctx.now())
        return v

    # ---- conditions (scenario / command hooks) ----------------------------------------------
    def set_param(self, path: str, value: Any) -> None:
        """'sensor.<signal>.<condition>' or a key of self.cond."""
        if path.startswith("sensor."):
            _, sig, kind = path.split(".", 2)
            if sig not in self._signals:
                raise KeyError(f"{self.name}: unknown signal {sig!r}")
            self._signals[sig].sensor.set_condition(kind, float(value))
            return
        if path not in self.cond:
            raise KeyError(f"{self.name}: unknown parameter {path!r}. Known: {sorted(self.cond)}")
        cur = self.cond[path]
        if isinstance(cur, bool):
            self.cond[path] = value if isinstance(value, bool) else str(value).lower() in ("1", "true", "on", "yes")
        elif isinstance(cur, (int, float)) and not isinstance(value, (str, dict, list)):
            self.cond[path] = float(value)
        else:
            self.cond[path] = value

    def get_param(self, path: str) -> Any:
        if path.startswith("sensor."):
            _, sig, kind = path.split(".", 2)
            return self._signals[sig].sensor.cond[kind]
        return self.cond[path]

    def maintenance(self, target: str) -> str:
        """Restore a piece of equipment. Returns a short description. Override per unit."""
        if target.startswith("sensor."):
            sig = target.split(".", 1)[1]
            self._signals[sig].sensor.recalibrate()
            return f"recalibrated {sig}"
        raise KeyError(f"{self.name}: no maintenance action for {target!r}")
