"""Plain-language names for everything the dashboard shows."""

from __future__ import annotations

import datetime as dt
import re

from ..investigation_tools.knowledge import ML_PREFIX
from ..schema import Event

SHORT_NAMES = {"eaf": "Arc furnace", "lf": "Ladle furnace", "caster": "Caster", "reheat": "Reheating furnace",
               "mill": "Rolling mill", "utilities": "Utilities"}
WHAT_IT_DOES = {"eaf": "Melts scrap", "lf": "Adjusts the steel", "caster": "Casts slabs", "reheat": "Heats slabs",
                "mill": "Rolls coils", "utilities": "Cooling water and power"}
KEY_SIGNALS = {   # unit -> [(signal, label, unit of measure, decimals)]
    "eaf": [("active_power_mw", "Arc power", "MW", 0), ("offgas_temp_c", "Off-gas", "°C", 0)],
    "lf": [("lf_arc_power_mw", "Arc power", "MW", 0), ("argon_flow_nlmin", "Argon", "NL/min", 0)],
    "caster": [("casting_speed_mpm", "Speed", "m/min", 2), ("tundish_temp_c", "Steel", "°C", 0)],
    "reheat": [("zone_temp_c_heating_top", "Furnace", "°C", 0), ("fuel_flow_nm3h_heating", "Fuel", "Nm³/h", 0)],
    "mill": [("finish_temp_c", "Last strip", "°C", 0), ("bearing_temp_c_f1", "Bearing F1", "°C", 0)],
    "utilities": [("cw_supply_temp_c", "Cooling water", "°C", 1), ("plant_power_mw", "Plant power", "MW", 0),
                  ("ambient_temp_c", "Outside air", "°C", 0)],
}
CHART_TITLES = {
    "active_power_mw": "Arc power", "offgas_temp_c": "Off-gas temperature", "lf_arc_power_mw": "Arc power",
    "argon_flow_nlmin": "Argon stirring flow", "casting_speed_mpm": "Casting speed", "tundish_temp_c": "Liquid steel temperature",
    "zone_temp_c_heating_top": "Heating zone temperature", "fuel_flow_nm3h_heating": "Heating zone fuel flow",
    "finish_temp_c": "Strip temperature after rolling", "bearing_temp_c_f1": "Bearing temperature, stand F1",
    "cw_supply_temp_c": "Cooling water temperature", "plant_power_mw": "Plant power",
}
INDICATORS = {    # indicator -> (label, unit of measure); {p} = the place
    "panel_water_loss": ("Water lost in {p}", "m³/h"),
    "shell_temp": ("Furnace shell temperature at {p}", "°C"),
    "offgas_h2": ("Hydrogen in the off-gas", "%"),
    "argon_resistance": ("Resistance to argon flow", ""),
    "spray_capacity": ("Spray capacity in {p}", ""),
    "nozzle_resistance": ("Resistance of the entry nozzle", ""),
    "mould_water_flow": ("Mould cooling water on the {p}", "m³/h"),
    "mould_level_std": ("Variation in mould level", "mm"),
    "superheat": ("Steel temperature above freezing point", "°C"),
    "tundish_temp_mismatch": ("Error in the tundish temperature reading", "°C"),
    "zone_temp_deficit": ("Temperature shortfall in the {p}", "°C"),
    "burner_output": ("Burner output in the {p}", ""),
    "flue_o2_residual": ("Oxygen balance in the flue gas", "%"),
    "flue_co": ("Carbon monoxide in the flue gas", "ppm"),
    "recuperator_effectiveness": ("Heat recovered by the recuperator", ""),
    "bearing_vibration": ("Vibration of {p} against the other stands", ""),
    "bearing_temp_excess": ("Bearing temperature of {p} above the other stands", "°C"),
    "tower_approach": ("Cooling water temperature above the weather limit", "°C"),
    "fans_running": ("Cooling tower fans running", ""),
    "pump_head": ("Pressure from {p}", "bar"),
}
PLACES = {"p": "wall panel", "t": "point", "z": "zone", "f": "stand F", "pump": "pump"}
UOM = [("_nm3h", "Nm³/h"), ("_m3h", "m³/h"), ("_nlmin", "NL/min"), ("_lmin", "L/min"), ("_mpm", "m/min"), ("_mms", "mm/s"),
       ("_mps", "m/s"), ("_kgmin", "kg/min"), ("_kwh", "kWh"), ("_knm", "kNm"), ("_bar", "bar"), ("_pct", "%"), ("_ppm", "ppm"),
       ("_tph", "t/h"), ("_min", "min"), ("_mw", "MW"), ("_mn", "MN"), ("_kn", "kN"), ("_kv", "kV"), ("_ka", "kA"), ("_mm", "mm"),
       ("_hz", "Hz"), ("_pa", "Pa"), ("_c", "°C"), ("_t", "t"), ("_m", "m"), ("_a", "A"), ("_v", "V")]


def nice(s: str) -> str:
    s = s.replace("_", " ")
    return s[:1].upper() + s[1:]


def place(component: str) -> str:
    """'z3' -> 'zone 3', 'loose' -> 'loose side', 'soak' -> 'soak zone'"""
    if m := re.fullmatch(r"(pump|[ptzf])(\d+)", component):
        return f"{PLACES[m[1]]}{'' if m[1] == 'f' else ' '}{m[2]}"
    if component in ("fixed", "loose", "left", "right"):
        return f"{component} side"
    if component in ("preheat", "heating", "soak"):
        return f"{component} zone"
    return signal_name(component)[0].lower() if component else ""


def signal_name(signal: str) -> tuple[str, str]:
    """Raw signal -> (name, unit of measure): 'spray_flow_lmin_z3' -> ('Spray flow zone 3', 'L/min')"""
    signal = re.sub(r"^cw_", "cooling_water_", re.sub(r"_temp(?=_|$)", "_temperature", signal))
    for suffix, uom in UOM:
        if m := re.fullmatch(rf"(.+?){suffix}(_.+)?", signal):
            rest = (m[2] or "").strip("_")
            rest = place(rest) if re.fullmatch(r"(pump|[zf])\d+", rest) else rest.replace("_", " ")
            return f"{nice(m[1])} {rest}".strip(), uom
    return nice(signal), ""


def is_ml(e: Event) -> bool:
    return e.event_type.startswith(ML_PREFIX)


def is_sensor_gap(e: Event) -> bool:
    return e.event_type in ("sensor_frozen", "sensor_dropout")


def indicator_name(e: Event) -> tuple[str, str]:
    if is_sensor_gap(e):
        return signal_name(e.component)
    label, uom = INDICATORS[e.feature.split(".")[0]]
    return label.format(p=place(e.component)), uom


def describe(e: Event) -> str:
    if is_ml(e):
        cause = e.event_type.removeprefix(ML_PREFIX).replace("_", " ")
        where = f" in {place(e.component)}" if e.component else ""
        return f"The ML classifier recognised the pattern of {cause}{where} ({e.details['peak_value']:.0%} sure)."
    name, uom = indicator_name(e)
    if e.event_type == "sensor_frozen":
        return f"The reading “{name}” stopped changing."
    if e.event_type == "sensor_dropout":
        return f"The reading “{name}” kept dropping out."
    peak, rule = e.details["peak_value"], e.details["rule"]
    if "ratio" in rule:
        return f"{name} {'rose' if rule['direction'] == 'high' else 'fell'} to {100 * peak / e.baseline_value:.0f}% of normal."
    usual = "" if e.baseline_value is None else f" Normal is about {number(e.baseline_value)}{' ' + uom if uom else ''}."
    return f"{name} reached {number(peak)}{' ' + uom if uom else ''}.{usual}"


def cause_title(cause: str, fix_events: list[Event]) -> str:
    """'Spray nozzle blockage, zone 3'"""
    where = list(dict.fromkeys(place(e.component) for e in fix_events if e.component))
    return nice(cause) + (f", {' and '.join(where)}" if where else "")


def number(v: float | None, decimals: int | None = None) -> str:
    if v is None:
        return "–"
    if abs(v) < 0.005:
        return "0"
    if decimals is None:
        decimals = 0 if abs(v) >= 100 or v == int(v) else 1 if abs(v) >= 1 else 2
    s = f"{v:,.{decimals}f}"
    return s.lstrip("-") if float(s.replace(",", "")) == 0 else s


def clock(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%H:%M")


def day(ts: float) -> str:
    d = dt.datetime.fromtimestamp(ts)
    return f"{d.day} {d:%b}"
