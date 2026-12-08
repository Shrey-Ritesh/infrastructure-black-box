"""Labelled steelsim runs for the demo and the evaluation. Never imported by detection or investigation."""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from ..acquisition.sources import SimSource
from ..features.indicators import PROCESS_EVENT, TELEMETRY, Aggregator, parse_ts
from ..schema import FeatureWindow

CLIMATES = ("india_mild", "india_summer", "india_monsoon", "india_winter")

# cause -> function(rng) -> (unit, condition without its time, commands that truly fix it)
_M = "maintenance"


def _fault(label: str, rng: random.Random) -> tuple[str, dict, list[str]]:
    u = rng.uniform
    if label == "panel_water_leak":
        n = rng.randint(1, 10)
        return "eaf", {"ramp": f"eaf.panel{n}.leak_fraction", "to": u(0.03, 0.10), "over": "20m"}, [f"eaf.panel{n}"]
    if label == "hearth_refractory_wear":
        return "eaf", {"ramp": f"eaf.hearth_wear.{rng.randint(1, 6)}", "to": u(0.9, 1.1), "over": "40m"}, ["eaf.hearth"]
    if label == "porous_plug_blockage":
        return "lf", {"ramp": "lf.porous_plug_condition", "to": u(0.3, 0.55), "over": "60m"}, ["lf.porous_plug"]
    if label == "spray_nozzle_blockage":
        n = rng.randint(1, 8)
        return "caster", {"ramp": f"caster.spray_zone{n}.nozzle_capacity", "to": u(0.45, 0.75), "over": "60m"}, [f"caster.spray_zone{n}"]
    if label == "entry_nozzle_clogging":
        return "caster", {"ramp": "caster.sen_clogging", "to": u(0.45, 0.65), "over": "60m"}, ["caster.sen"]
    if label == "mould_water_restriction":
        f = rng.choice(["fixed", "loose", "left", "right"])
        return "caster", {"ramp": f"caster.mould_water.{f}.flow_factor", "to": u(0.6, 0.82), "over": "20m"}, [f"caster.mould_water.{f}"]
    if label == "low_steel_temperature":
        return "caster", {"set": "lf.target_superheat_c", "value": u(3.0, 8.0)}, ["lf.target_superheat_c"]
    if label == "burner_outage":
        z = rng.choice(["preheat", "heating", "soak"])
        return "reheat", {"set": f"reheat.{z}.burners_out", "value": rng.randint(1, 4)}, [f"reheat.{z}.burners"]
    if label == "combustion_air_meter_error":
        z = rng.choice(["preheat", "heating", "soak"])
        return "reheat", {"ramp": f"reheat.{z}.air_meter_error_pct", "to": u(-12.0, -7.0), "over": "40m"}, [f"reheat.{z}.air_meter"]
    if label == "recuperator_fouling":
        return "reheat", {"ramp": "reheat.recuperator_fouling", "to": u(0.35, 0.7), "over": "60m"}, ["reheat.recuperator"]
    if label == "mill_bearing_wear":
        n = rng.randint(1, 6)
        return "mill", {"ramp": f"mill.f{n}.bearing_wear", "to": u(0.45, 0.8), "over": "60m"}, [f"mill.f{n}.bearing"]
    if label == "cooling_fan_outage":
        return "utilities", {"set": f"utilities.cooling_tower.fan{rng.randint(1, 4)}", "value": False}, ["utilities.cooling_tower"]
    if label == "cooling_tower_fouling":
        return "utilities", {"ramp": "utilities.tower_fill_fouling", "to": u(0.7, 1.2), "over": "40m"}, ["utilities.cooling_tower"]
    if label == "cooling_pump_wear":
        n = rng.randint(1, 2)
        return "utilities", {"ramp": f"utilities.cw_pump{n}.wear", "to": u(0.4, 0.8), "over": "60m"}, [f"utilities.cw_pump{n}"]
    if label == "sensor_fault":
        unit, sig, cond = rng.choice([
            ("reheat", "flue_o2_pct", {"kind": "stuck", "value": 1}),
            ("eaf", f"panel_{rng.randint(1, 10)}_water_out_c", {"kind": "dropout", "value": 0.4}),
            ("caster", "tundish_temp_c", {"kind": "offset", "value": 45.0}),
            ("mill", f"bearing_temp_c_f{rng.randint(1, 6)}", {"kind": "stuck", "value": 1}),
            ("utilities", "cw_supply_temp_c", {"kind": "dropout", "value": 0.5})])
        return unit, {"set": f"{unit}.sensor.{sig}.{cond['kind']}", "value": cond["value"]}, [f"{unit}.sensor.{sig}"]
    raise ValueError(f"unknown fault {label!r}")


FAULTS = ("panel_water_leak", "hearth_refractory_wear", "porous_plug_blockage", "spray_nozzle_blockage",
          "entry_nozzle_clogging", "mould_water_restriction", "low_steel_temperature", "burner_outage",
          "combustion_air_meter_error", "recuperator_fouling", "mill_bearing_wear", "cooling_fan_outage",
          "cooling_tower_fouling", "cooling_pump_wear", "sensor_fault")

# Fault-free runs with unusual but normal operation. The detector should stay quiet on these.
NORMAL_VARIANTS: dict[str, list[dict]] = {
    "steady": [],
    "slow_casting": [{"at": "01:00", "set": "caster.casting_speed_sp_mpm", "value": 0.82},
                     {"at": "01:00", "set": "plant.target_tph", "value": 95}],
    "high_output": [{"at": "01:00", "set": "caster.casting_speed_sp_mpm", "value": 1.0},
                    {"at": "01:00", "set": "plant.target_tph", "value": 122}],
    "high_carbon_grade": [{"at": "00:30", "set": "plant.grades", "value": ["SAE1045"]}],
    "thick_products": [{"at": "00:30", "set": "plant.products_mm", "value": [6.0, 8.0]}],
    "high_dri_charge": [{"at": "00:00", "set": "eaf.scrap_mix",
                         "value": {"heavy": 0.30, "shredded": 0.20, "pig_iron": 0.15, "dri": 0.35}}],
}


@dataclass
class RunSpec:
    experiment_id: str
    label: str                      # a fault, or "normal"
    split: str                      # baseline | train | test | live
    seed: int
    start: float
    hours: float = 5.0
    onset_h: float = 1.0
    variant: str = "steady"
    climate: str | None = None      # None = chosen from the seed

    def scenario(self) -> tuple[dict, dict]:
        """(scenario for the simulator, ground truth)"""
        rng = random.Random(f"{self.label}-{self.seed}")
        climate = self.climate or rng.choice(CLIMATES)
        truth = {"label": self.label, "variant": self.variant, "climate": climate, "unit": None, "onset_ts": None, "fix": []}
        conditions = list(NORMAL_VARIANTS[self.variant])
        if self.label != "normal":
            unit, cond, fix = _fault(self.label, rng)
            conditions.append({"at": f"{round(self.onset_h * 60)}m", **cond})
            truth.update(unit=unit, onset_ts=self.start + self.onset_h * 3600, fix=fix, condition=cond)
        return {"scenario": self.experiment_id, "duration": f"{round(self.hours * 60)}m", "seed": self.seed,
                "plant": {"ambient": {"climate": climate}}, "conditions": conditions}, truth


@dataclass
class RunData:
    spec: RunSpec
    truth: dict
    minutes: list[list[FeatureWindow]] = field(default_factory=list)    # one list of unit windows per minute
    process_events: list[dict] = field(default_factory=list)


def simulate(spec: RunSpec) -> RunData:
    """Run the simulator and reduce it to windows. Top-level function so it can run in a worker process."""
    sc, truth = spec.scenario()
    out = RunData(spec, truth)
    agg = Aggregator(spec.experiment_id)

    def on_message(m: dict) -> None:
        if m["schema"] == TELEMETRY:
            wins = agg.push(m)
            if wins:
                out.minutes.append(wins)
        elif m["schema"] == PROCESS_EVENT:
            out.process_events.append({"unit": m["unit"], "ts": parse_ts(m["ts"]), "event": m["event"],
                                       "material": m["material"], "data": m["data"]})

    SimSource(sc, on_message, seed=spec.seed, start=spec.start).run()
    if wins := agg.flush():
        out.minutes.append(wins)
    return out
