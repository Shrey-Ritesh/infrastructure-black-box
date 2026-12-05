"""M9 — Scenario engine.

A scenario sets operating conditions over time. It changes plant inputs and physical parameters
(never output values); the telemetry follows from the physics. Everything applied is written to a
separate scenario log, which records what was done to the plant and nothing about the telemetry.

Scenario file (YAML)::

    scenario: summer_high_output
    description: ...
    duration: 12h
    seed: 7
    plant:                          # overrides of configs/plant.yaml (merged before the plant is built)
      ambient: {climate: india_summer}
      production: {hot_charge_ratio: 0.6}
    conditions:
      - {at: "02:00", set: eaf.scrap_mix, value: {heavy: 0.5, shredded: 0.3, pig_iron: 0.0, dri: 0.2}}
      - {at: "04:30", ramp: caster.spray_zone3.nozzle_capacity, to: 0.7, over: 2h}
      - {at: "07:00", set: utilities.cooling_tower.fan2, value: false}
      - {at: "09:00", maintenance: caster.spray_zone3}
      - {every: 4h, start: "01:00", set: plant.target_tph, value: [105, 118]}   # cycles through the list

``at`` is time from the start of published data ("HH:MM", "HH:MM:SS" or a duration such as "90m").
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..core.clock import parse_clock_time, parse_duration
from ..core.config import deep_merge, load_yaml, scenario_path


@dataclass
class Action:
    at: float
    kind: str                 # set | ramp | maintenance
    target: str
    value: Any = None
    over: float = 0.0
    start_value: float | None = None
    done: bool = False
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class Scenario:
    name: str
    description: str
    duration_s: float
    seed: int | None
    plant_overrides: dict[str, Any]
    actions: list[Action]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Scenario":
        acts: list[Action] = []
        duration = parse_duration(d.get("duration", "8h"))
        for c in d.get("conditions", []) or []:
            acts.extend(_expand(c, duration))
        acts.sort(key=lambda a: a.at)
        return cls(name=str(d.get("scenario", "unnamed")), description=str(d.get("description", "")).strip(),
                   duration_s=duration, seed=d.get("seed"), plant_overrides=d.get("plant", {}) or {}, actions=acts)

    @classmethod
    def load(cls, name_or_path: str) -> "Scenario":
        return cls.from_dict(load_yaml(scenario_path(name_or_path)))

    def merged_config(self, base: dict[str, Any]) -> dict[str, Any]:
        return deep_merge(base, self.plant_overrides)


def _expand(c: dict[str, Any], duration: float) -> list[Action]:
    if "every" in c:
        period = parse_duration(c["every"])
        t = parse_clock_time(c.get("start", 0))
        values = c.get("value")
        values = values if isinstance(values, list) else [values]
        out, i = [], 0
        base = {k: v for k, v in c.items() if k not in ("every", "start", "value")}
        while t < duration:
            out.extend(_expand({**base, "at": t, "value": values[i % len(values)]}, duration))
            t += period
            i += 1
        return out
    at = parse_clock_time(c.get("at", 0))
    if "set" in c:
        return [Action(at, "set", c["set"], c.get("value"), raw=c)]
    if "ramp" in c:
        return [Action(at, "ramp", c["ramp"], float(c["to"]), over=parse_duration(c.get("over", "1h")),
                       start_value=c.get("from"), raw=c)]
    if "maintenance" in c:
        return [Action(at, "maintenance", c["maintenance"], raw=c)]
    raise ValueError(f"scenario condition needs set/ramp/maintenance: {c}")


class ScenarioRunner:
    """Applies a scenario's actions to a running plant. Time 0 = start of published data."""

    def __init__(self, plant, scenario: Scenario):
        self.plant = plant
        self.sc = scenario
        self.t0 = plant.clock.t          # call after warmup
        self.active_ramps: list[Action] = []
        plant.step_hooks.append(self._hook)
        plant.scenario_log({"action": "scenario_start", "scenario": scenario.name,
                            "description": scenario.description, "duration_s": scenario.duration_s})

    def _hook(self, dt: float) -> None:
        t = self.plant.clock.t - self.t0
        for a in self.sc.actions:
            if a.done or a.at > t:
                continue
            a.done = True
            if a.kind == "set":
                self.plant.set_param(a.target, a.value)
                self.plant.scenario_log({"action": "set", "target": a.target, "value": a.value})
            elif a.kind == "maintenance":
                desc = self.plant.maintenance(a.target)
                self.plant.scenario_log({"action": "maintenance", "target": a.target, "result": desc})
            elif a.kind == "ramp":
                if a.start_value is None:
                    a.start_value = float(self.plant.get_param(a.target))
                a.at_actual = t
                self.active_ramps.append(a)
                self.plant.scenario_log({"action": "ramp", "target": a.target, "from": a.start_value,
                                         "to": a.value, "over_s": a.over})
        still = []
        for a in self.active_ramps:
            frac = 1.0 if a.over <= 0 else min(1.0, (t - a.at_actual) / a.over)
            self.plant.set_param(a.target, a.start_value + (a.value - a.start_value) * frac)
            if frac < 1.0:
                still.append(a)
            else:
                self.plant.scenario_log({"action": "ramp_complete", "target": a.target, "value": a.value})
        self.active_ramps = still
