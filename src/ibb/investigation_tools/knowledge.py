"""Steel-plant knowledge base: what each fault looks like, how to inspect it and how to fix it.

Every entry is a hypothesis template, not a fact. `fix` lists the commands a human may approve:
{c} = affected component (zone, face or signal), {n} = its number, {unit} = plant unit.
"""

from __future__ import annotations

import re

from ..schema import Event

FAULT_KB: dict[str, dict] = {
    "panel_water_leak": {
        "units": ["eaf"],
        "description": "A water-cooled EAF wall panel is leaking into the furnace: less water returns than goes in, "
                       "and the steam raises hydrogen in the off-gas. Explosion hazard.",
        "expected": {"panel_water_loss": 4.0, "offgas_hydrogen_high": 2.0},
        "leading": ["panel_water_loss"],
        "inspection": ["Cut power to the furnace and keep people clear before anything else.",
                       "Isolate the panel's water circuit and pressure-test it."],
        "fix": [{"action": "maintenance", "target": "eaf.panel{n}"}],
        "fix_text": "Repair EAF wall panel {n}",
    },
    "hearth_refractory_wear": {
        "units": ["eaf"],
        "description": "The furnace hearth lining has worn thin, so the steel shell outside it runs hot. Breakout risk.",
        "expected": {"shell_hot_spot": 4.0},
        "leading": ["shell_hot_spot"],
        "inspection": ["Scan the shell with a thermal camera around the hot thermocouple.",
                       "Measure the remaining lining with a laser profile after the next tap."],
        "fix": [{"action": "maintenance", "target": "eaf.hearth"}],
        "fix_text": "Repair the hearth lining (gunning)",
    },
    "porous_plug_blockage": {
        "units": ["lf"],
        "description": "The ladle's porous plug is blocking: argon needs more pressure for the same flow, so stirring suffers.",
        "expected": {"argon_resistance_high": 4.0},
        "leading": ["argon_resistance_high"],
        "inspection": ["Check the argon line for a closed valve or kink, then inspect the plug after the ladle is emptied."],
        "fix": [{"action": "maintenance", "target": "lf.porous_plug"}],
        "fix_text": "Replace or clean the porous plug",
    },
    "spray_nozzle_blockage": {
        "units": ["caster"],
        "description": "Secondary-cooling spray nozzles are clogging: the zone needs more pressure for the same water flow.",
        "expected": {"spray_capacity_low": 4.0},
        "leading": ["spray_capacity_low"],
        "inspection": ["Inspect the zone's nozzles and strainer for scale.",
                       "Check slabs cast since the incident began for surface and internal cracks."],
        "fix": [{"action": "maintenance", "target": "caster.spray_zone{n}"}],
        "fix_text": "Clean the spray header in zone {n}",
    },
    "entry_nozzle_clogging": {
        "units": ["caster"],
        "description": "The submerged entry nozzle is clogging (alumina build-up): the stopper must open further for the "
                       "same casting speed.",
        "expected": {"nozzle_resistance_high": 4.0, "mould_level_noisy": 0.5},
        "leading": ["nozzle_resistance_high"],
        "inspection": ["Check the stopper-position trend and argon flow; plan a nozzle change at the next ladle."],
        "fix": [{"action": "maintenance", "target": "caster.sen"}],
        "fix_text": "Change the submerged entry nozzle",
    },
    "mould_water_restriction": {
        "units": ["caster"],
        "description": "Cooling water to one mould face is restricted. The steel shell may form too thin. Breakout risk.",
        "expected": {"mould_water_low": 4.0},
        "leading": ["mould_water_low"],
        "inspection": ["Reduce casting speed, then check that face's valve, strainer and pump."],
        "fix": [{"action": "maintenance", "target": "caster.mould_water.{c}"}],
        "fix_text": "Restore mould cooling water on the {c} face",
    },
    "low_steel_temperature": {
        "units": ["caster"],
        "description": "Steel reaches the caster too cold (low superheat), so it may freeze in the nozzle.",
        "expected": {"superheat_low": 4.0},
        "leading": ["superheat_low"],
        "inspection": ["Check the ladle-furnace target temperature, ladle preheat and waiting time."],
        "fix": [{"target": "lf.target_superheat_c", "value": 25.0}],
        "fix_text": "Set the ladle-furnace target superheat back to 25 °C",
    },
    "burner_outage": {
        "units": ["reheat"],
        "description": "Burners in one furnace zone are out: less fuel flows for the same valve opening, and the zone may "
                       "fall below its setpoint.",
        "expected": {"burner_output_low": 4.0, "zone_temp_low": 1.5},
        "leading": ["burner_output_low", "zone_temp_low"],
        "inspection": ["Check flame detectors and ignition in that zone.",
                       "Check discharge temperature of slabs heated since the incident began."],
        "fix": [{"action": "maintenance", "target": "reheat.{c}.burners"}],
        "fix_text": "Restore the burners in the {c} zone",
    },
    "combustion_air_meter_error": {
        "units": ["reheat"],
        "description": "A combustion-air meter reads high, so the furnace gets less air than it thinks: flue oxygen falls "
                       "and CO can rise while the metered air/fuel ratio looks normal.",
        "expected": {"flue_oxygen_low": 4.0, "flue_co_high": 2.0},
        "leading": ["flue_oxygen_low", "flue_co_high"],
        "inspection": ["Confirm flue oxygen with a portable analyser. CO is toxic: use a personal CO alarm.",
                       "The flue is shared, so check the air meters of all three zones."],
        "fix": [{"action": "maintenance", "target": f"reheat.{z}.air_meter"} for z in ("preheat", "heating", "soak")],
        "fix_text": "Recalibrate the combustion-air meters in all three zones",
    },
    "recuperator_fouling": {
        "units": ["reheat"],
        "description": "The recuperator is fouled: combustion air is preheated less, so the furnace burns more fuel.",
        "expected": {"recuperator_weak": 4.0},
        "leading": ["recuperator_weak"],
        "inspection": ["Check the pressure drop across the recuperator and inspect its tubes at the next stop."],
        "fix": [{"action": "maintenance", "target": "reheat.recuperator"}],
        "fix_text": "Clean the recuperator",
    },
    "mill_bearing_wear": {
        "units": ["mill"],
        "description": "A finishing-stand bearing is wearing: that stand vibrates more than its neighbours and runs hotter.",
        "expected": {"bearing_vibration_high": 4.0, "bearing_temp_high": 2.0},
        "leading": ["bearing_vibration_high", "bearing_temp_high"],
        "inspection": ["Check lubrication and take a vibration spectrum on that stand."],
        "fix": [{"action": "maintenance", "target": "mill.f{n}.bearing"}],
        "fix_text": "Replace the bearing on stand F{n}",
    },
    "cooling_fan_outage": {
        "units": ["utilities"],
        "description": "Cooling-tower fans are out of service, so plant cooling water warms up.",
        "expected": {"cooling_fans_down": 4.0, "tower_approach_high": 1.5},
        "leading": ["cooling_fans_down"],
        "inspection": ["Check the fan motors, gearboxes and starters."],
        "fix": [{"action": "maintenance", "target": "utilities.cooling_tower"}],
        "fix_text": "Return all cooling-tower fans to service",
    },
    "cooling_tower_fouling": {
        "units": ["utilities"],
        "description": "The cooling-tower fill is fouled: water leaves warmer than the weather explains, with all fans running.",
        "expected": {"tower_approach_high": 4.0},
        "contradicting": {"cooling_fans_down": 4.0},
        "leading": ["tower_approach_high"],
        "inspection": ["Inspect the fill for scale and algae, and check water distribution."],
        "fix": [{"action": "maintenance", "target": "utilities.cooling_tower"}],
        "fix_text": "Clean the cooling-tower fill",
    },
    "cooling_pump_wear": {
        "units": ["utilities"],
        "description": "A cooling-water pump impeller is worn and delivers less pressure.",
        "expected": {"pump_head_low": 4.0},
        "leading": ["pump_head_low"],
        "inspection": ["Start the standby pump, then inspect the worn pump's impeller."],
        "fix": [{"action": "maintenance", "target": "utilities.cw_pump{n}"}],
        "fix_text": "Overhaul cooling-water pump {n}",
    },
    "sensor_fault": {
        "units": ["eaf", "lf", "caster", "reheat", "mill", "utilities"],
        "description": "An instrument is faulty (frozen, dropping out, drifting or noisy) while the process itself looks normal.",
        "expected": {"sensor_frozen": 4.0, "sensor_dropout": 4.0, "sensor_drift": 4.0, "mould_level_noisy": 1.0},
        "leading": ["sensor_frozen", "sensor_dropout", "sensor_drift"],
        "inspection": ["Compare the instrument with a portable reference and check its wiring."],
        "fix": [{"action": "maintenance", "target": "{unit}.sensor.{c}"}],
        "fix_text": "Repair and recalibrate {c}",
    },
}

CAUSES = tuple(FAULT_KB)
ML_PREFIX = "ml_"       # event raised by the ML classifier: ml_<cause>


def points_to(e: Event, cause: str) -> bool:
    """Is this event the main sign of `cause`?"""
    exp = FAULT_KB[cause]["expected"]
    return e.event_type == ML_PREFIX + cause or exp.get(e.event_type) == max(exp.values())


def causes_for(unit: str) -> list[str]:
    return [c for c, kb in FAULT_KB.items() if unit in kb["units"]]


def propose_fix(cause: str, unit: str, events: list[Event]) -> dict:
    """Fill in the fix for `cause` using the components its strongest evidence points at."""
    kb = FAULT_KB[cause]
    signs = [e for e in sorted(events, key=lambda e: -e.score) if points_to(e, cause) and e.component]
    # a passed alarm limit says where the fault is more reliably than the ML classifier does
    signs = [e for e in signs if not e.event_type.startswith(ML_PREFIX)] or signs
    comps = list(dict.fromkeys(e.component for e in signs))
    templated = any("{" in c["target"] for c in kb["fix"])
    if templated and not comps:
        return {"text": "", "commands": []}
    texts, commands = [], []
    for c in comps if templated else [""]:
        v = {"c": c, "n": re.sub(r"\D", "", c), "unit": unit}
        texts.append(kb["fix_text"].format(**v))
        commands += [{**cmd, "target": cmd["target"].format(**v)} for cmd in kb["fix"]]
    return {"text": "; ".join(texts), "commands": commands}
