"""Helpers to run a single unit standalone (used by tests and for development)."""

from __future__ import annotations

from typing import Any, Callable

from .core.clock import SimClock
from .core.rng import RngFactory
from .core.unit import PlantContext, Unit


class Harness:
    def __init__(self, seed: int = 0, dt: float = 0.5, record: bool = True, ambient: dict | None = None):
        self.clock = SimClock(dt=dt)
        self.messages: list[dict[str, Any]] = []
        self.record = record
        self.ctx = PlantContext(
            plant_id="test", rng=RngFactory(seed), config={},
            emit=self._emit, now=lambda: self.clock.t, ts=lambda: self.clock.ts,
        )
        if ambient:
            self.ctx.ambient.update(ambient)
        self.units: list[Unit] = []
        self.hooks: list[Callable[[float], None]] = []

    def _emit(self, msg: dict[str, Any]) -> None:
        if self.record:
            self.messages.append(msg)

    def add(self, unit: Unit) -> Unit:
        self.units.append(unit)
        return unit

    def run(self, seconds: float, publish: bool = True) -> None:
        n = int(round(seconds / self.clock.dt))
        for _ in range(n):
            self.clock.advance()
            for h in self.hooks:
                h(self.clock.dt)
            for u in self.units:
                u.step(self.clock.dt)
            if publish:
                for u in self.units:
                    u.publish_due()

    # convenience views
    def events(self, name: str | None = None) -> list[dict[str, Any]]:
        return [m for m in self.messages if m.get("schema") == "steelsim.event/1" and (name is None or m["event"] == name)]

    def series(self, signal: str) -> list[float]:
        out = []
        for m in self.messages:
            if m.get("schema") == "steelsim.telemetry/1" and signal in m["signals"]:
                v = m["signals"][signal]["v"]
                if v is not None:
                    out.append(v)
        return out
