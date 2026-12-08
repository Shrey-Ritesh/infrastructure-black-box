"""Labelled simulator runs for the ML classifier. Split by whole run; test seeds are never trained on.

Test groups:  standard   one clear fault
              mild       the same faults at 35-65% of their usual strength
              lookalike  a faulty gauge that imitates a real fault (true cause: sensor_fault)
              unseen     lookalike gauges that never appear in training
              double     two faults on the same unit
              normal     no fault, including unusual but normal operation
              day        a full fault-free day with randomly chosen grades, products, pace, charging and scrap
"""

from __future__ import annotations

import gzip
import pickle
import random
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ..evaluation.faults import CLIMATES, FAULTS, NORMAL_VARIANTS, RunData, _fault, simulate

EPOCH = 1_767_200_000.0
STARTS_AT_ONE = ("porous_plug_condition", "nozzle_capacity", "flow_factor")
DOUBLES = [("panel_water_leak", "hearth_refractory_wear"), ("spray_nozzle_blockage", "entry_nozzle_clogging"),
           ("spray_nozzle_blockage", "mould_water_restriction"), ("entry_nozzle_clogging", "low_steel_temperature"),
           ("burner_outage", "recuperator_fouling"), ("combustion_air_meter_error", "recuperator_fouling"),
           ("burner_outage", "combustion_air_meter_error"), ("cooling_fan_outage", "cooling_pump_wear"),
           ("cooling_tower_fouling", "cooling_pump_wear")]
LOOKALIKES = {    # name -> (unit, signal, smallest and largest reading error)
    "spray_pressure": ("caster", "spray_pressure_bar_z{8}", 1.2, 3.5),
    "mould_water_flow": ("caster", "mould_water_flow_m3h_{face}", -55.0, -28.0),
    "stopper_position": ("caster", "stopper_position_pct", 15.0, 25.0),
    "panel_flow": ("eaf", "panel_{10}_flow_out_m3h", -7.0, -2.0),
    "argon_pressure": ("lf", "argon_pressure_bar", 1.5, 4.0),
    "flue_oxygen": ("reheat", "flue_o2_pct", -1.2, -0.5),
    "recuperator_air": ("reheat", "recuperator_air_out_c", -150.0, -65.0),
    "bearing_temp": ("mill", "bearing_temp_c_f{6}", 12.0, 25.0),
    "water_temp": ("utilities", "cw_supply_temp_c", 4.0, 8.0),
}
UNSEEN = {
    "shell_temp": ("eaf", "shell_tc_{6}_c", 110.0, 160.0),
    "pump_pressure": ("utilities", "cw_pump_{2}_pressure_bar", -1.0, -0.4),
}


@dataclass
class MLSpec:
    experiment_id: str
    split: str              # train | test
    group: str
    names: tuple[str, ...]  # causes, a lookalike gauge, or a normal variant
    seed: int
    start: float
    hours: float = 5.0

    def scenario(self) -> tuple[dict, dict]:
        rng = random.Random(f"ml-{self.experiment_id}-{self.seed}")
        climate, onset = rng.choice(CLIMATES), 60
        conditions, unit, causes, plant = [], None, [], {}
        if self.group == "normal":
            conditions = list(NORMAL_VARIANTS[self.names[0]])
        elif self.group == "day":
            plant = {"production": {"hot_charge_ratio": rng.choice([0.0, 0.3, 0.5, 0.7, 0.9])}}
            pri = rng.uniform(0.05, 0.15)
            dri = rng.uniform(0.0, 0.35)
            heavy = rng.uniform(0.4, 0.6) * (1 - pri - dri)
            conditions = [{"at": "00:00", "set": "eaf.scrap_moisture", "value": rng.uniform(0.2, 0.9)},
                          {"at": "00:00", "set": "eaf.scrap_mix",
                           "value": {"heavy": heavy, "shredded": 1 - pri - dri - heavy, "pig_iron": pri, "dri": dri}}]
            for h in (0, 8, 16):            # every shift runs a little differently
                pace = rng.uniform(0.0, 1.0)
                conditions += [{"at": f"{h:02d}:00", "set": "caster.casting_speed_sp_mpm", "value": 0.85 + 0.15 * pace},
                               {"at": f"{h:02d}:00", "set": "plant.target_tph", "value": 100 + 22 * pace},
                               {"at": f"{h:02d}:00", "set": "plant.grades", "value": rng.choices(["SAE1008", "SAE1020", "SAE1045"], k=rng.randint(1, 4))},
                               {"at": f"{h:02d}:00", "set": "plant.products_mm", "value": rng.choices([2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0], k=4)}]
        elif self.group in ("lookalike", "unseen"):
            unit, sig, lo, hi = {**LOOKALIKES, **UNSEEN}[self.names[0]]
            sig = sig.replace("{face}", rng.choice(["fixed", "loose"]))
            for n in (2, 6, 8, 10):
                sig = sig.replace(f"{{{n}}}", str(rng.randint(1, n)))
            conditions = [{"at": f"{onset}m", "ramp": f"{unit}.sensor.{sig}.offset", "to": rng.uniform(lo, hi),
                           "over": rng.choice(["1m", "30m", "60m"])}]
            causes = ["sensor_fault"]
        else:
            for name in self.names:
                unit, cond, _ = _fault(name, rng)
                strength = 1.0 if self.group in ("standard", "double") else rng.uniform(0.35, 0.65 if self.group == "mild" else 1.0)
                if "ramp" in cond:
                    rest = 1.0 if cond["ramp"].endswith(STARTS_AT_ONE) else 0.0
                    cond["to"] = rest + strength * (cond["to"] - rest)
                conditions.append({"at": f"{onset}m", **cond})
                causes.append(name)
        truth = {"label": "+".join(causes) or "normal", "causes": causes, "unit": unit, "climate": climate, "fix": [],
                 "onset_ts": self.start + onset * 60 if causes else None}
        return {"scenario": self.experiment_id, "duration": f"{round(self.hours * 60)}m", "seed": self.seed,
                "plant": {"ambient": {"climate": climate}, **plant}, "conditions": conditions}, truth


MILD = tuple(f for f in FAULTS if f not in ("burner_outage", "cooling_fan_outage", "low_steel_temperature", "sensor_fault"))


def specs(split: str, size: float = 1.0) -> list[MLSpec]:
    plan = {"train": [("varied", [(f,) for f in FAULTS], 14), ("lookalike", [(n,) for n in LOOKALIKES], 9), ("double", DOUBLES, 6),
                      ("normal", [(v,) for v in NORMAL_VARIANTS], 12), ("day", [("varied",)], 20)],
            "test": [("standard", [(f,) for f in FAULTS], 3), ("mild", [(f,) for f in MILD], 4), ("lookalike", [(n,) for n in LOOKALIKES], 4),
                     ("unseen", [(n,) for n in UNSEEN], 6), ("double", DOUBLES, 4), ("normal", [(v,) for v in NORMAL_VARIANTS], 6), ("day", [("varied",)], 10)]}[split]
    out, seed = [], {"train": 500_000, "test": 900_000}[split]
    for group, cases, n in plan:
        for i in range(max(1, round(n * size))):
            for names in cases:
                seed += 1
                out.append(MLSpec(f"ml-{split}-{group}-{'+'.join(names)}-{i}", split, group, tuple(names), seed,
                                  EPOCH + (seed % 1000) * 7 * 3600.0, 24.0 if group == "day" else 5.0))
    return out


def _make(spec: MLSpec, folder: Path) -> str:
    path = folder / f"{spec.experiment_id}.pkl.gz"
    if not path.exists():
        data = simulate(spec)
        tmp = path.with_suffix(".tmp")
        with gzip.open(tmp, "wb", compresslevel=3) as f:
            pickle.dump(data, f)
        tmp.rename(path)
    return spec.experiment_id


def generate(todo: list[MLSpec], folder: Path, workers: int, log: Callable[[str], None] = print) -> None:
    """Simulate whatever is not on disk yet, so an interrupted run can continue."""
    folder.mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(workers) as ex:
        jobs = [ex.submit(_make, s, folder) for s in todo]
        for i, j in enumerate(as_completed(jobs), 1):
            j.result()
            if i % 25 == 0 or i == len(jobs):
                log(f"  {i} of {len(jobs)} runs ready")


def load(spec: MLSpec, folder: Path) -> RunData:
    with gzip.open(folder / f"{spec.experiment_id}.pkl.gz", "rb") as f:
        return pickle.load(f)
