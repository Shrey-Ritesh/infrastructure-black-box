"""M8 — Plant utilities and environment.

* Ambient temperature/humidity: climate preset + daily cycle + slow weather wander (+ scenario offset).
* Cooling-water circuit: cooling tower basin approaches wet-bulb + approach (depends on heat load and fans in
  service); supply temperature feeds every water-cooled unit; return = supply + load/(flow·cp).
* Pumps, compressed air, oxygen and argon headers, electrical bus.
Runs first in every step so that other units see current ambient and cooling-water conditions.
"""

from __future__ import annotations

import math
from typing import Any

from ..core.rng import OUNoise
from ..core.unit import PlantContext, Unit
from ..instrumentation.control import FirstOrder

CLIMATES = {
    "temperate":     {"mean_c": 15.0, "amp_c": 5.0, "rh_pct": 70.0},
    "india_summer":  {"mean_c": 34.0, "amp_c": 7.0, "rh_pct": 40.0},
    "india_monsoon": {"mean_c": 29.0, "amp_c": 3.0, "rh_pct": 85.0},
    "india_winter":  {"mean_c": 18.0, "amp_c": 7.0, "rh_pct": 55.0},
    "india_mild":    {"mean_c": 27.0, "amp_c": 5.0, "rh_pct": 65.0},
}
N_FANS = 4
N_PUMPS = 3
PUMP_NOM_M3H = 1600.0


def wet_bulb(t_c: float, rh: float) -> float:
    """Stull (2011) approximation."""
    rh = min(max(rh, 5.0), 99.0)
    return (t_c * math.atan(0.151977 * math.sqrt(rh + 8.313659)) + math.atan(t_c + rh) - math.atan(rh - 1.676331)
            + 0.00391838 * rh ** 1.5 * math.atan(0.023101 * rh) - 4.686035)


class Utilities(Unit):
    name = "utilities"

    def __init__(self, ctx: PlantContext, cfg: dict[str, Any] | None = None, climate: str = "india_mild"):
        super().__init__(ctx, cfg)
        self.units: list[Unit] = []
        self.weather = OUNoise(ctx.rng.get("utilities.weather"), sigma=1.5, tau=6 * 3600.0)
        self.basin = FirstOrder(tau=20 * 60.0, value=30.0)
        self.flicker = OUNoise(ctx.rng.get("utilities.flicker"), sigma=1.0, tau=0.3)
        self.cond.update({
            "climate": climate,
            "ambient_offset_c": 0.0,      # heat wave / cold spell
            "rh_offset_pct": 0.0,
            "tower_fill_fouling": 0.0,    # raises approach
            "compressor_capacity": 1.0,
            "base_load_mw": 6.0,
        })
        for i in range(1, N_FANS + 1):
            self.cond[f"cooling_tower.fan{i}"] = True
        for i in range(1, N_PUMPS + 1):
            self.cond[f"cw_pump{i}"] = i <= 2      # pump 3 on standby
            self.cond[f"cw_pump{i}.wear"] = 0.0
        self._last_shift: int | None = None
        self._register()
        self.update_ambient(0.0)

    def _register(self) -> None:
        eq = "site"
        self.register(eq, "ambient_temp_c", "degC", "ambient", 60)
        self.register(eq, "ambient_rh_pct", "%", "humidity", 60)
        self.register(eq, "cw_supply_temp_c", "degC", "tc_water", 5)
        self.register(eq, "cw_return_temp_c", "degC", "tc_water", 5)
        self.register(eq, "cw_flow_m3h", "m3/h", "flow", 5)
        self.register(eq, "cooling_tower_fans_running", "-", "exact", 10, resolution=1)
        for i in range(1, N_PUMPS + 1):
            self.register(eq, f"cw_pump_{i}_pressure_bar", "bar", "pressure", 2)
            self.register(eq, f"cw_pump_{i}_current_a", "A", "electrical", 2)
        self.register(eq, "compressed_air_bar", "bar", "pressure", 5)
        self.register(eq, "o2_header_bar", "bar", "pressure", 5)
        self.register(eq, "argon_header_bar", "bar", "pressure", 5)
        self.register(eq, "plant_power_mw", "MW", "electrical", 1)
        self.register(eq, "bus_voltage_kv", "kV", "electrical", 1, sigma_pct=0.05)
        self.register(eq, "power_factor", "-", "exact", 1, resolution=0.001)

    # ---------------------------------------------------------------------------------
    def update_ambient(self, dt: float) -> None:
        clim = CLIMATES.get(str(self.cond["climate"]), CLIMATES["india_mild"])
        hour = (self.ctx.ts() % 86400) / 3600.0 + 5.5      # IST local time for the daily cycle
        w = self.weather.step(dt) if dt > 0 else self.weather.x
        T = clim["mean_c"] + clim["amp_c"] * math.sin(2 * math.pi * (hour - 9.0) / 24.0) + w + self.cond["ambient_offset_c"]
        rh = min(max(clim["rh_pct"] - 2.0 * (T - clim["mean_c"]) + self.cond["rh_offset_pct"], 10.0), 98.0)
        amb = self.ctx.ambient
        amb["temp_c"] = T
        amb["rh_pct"] = rh
        amb["wetbulb_c"] = wet_bulb(T, rh)
        amb["cw_supply_c"] = self.basin.value

    def step(self, dt: float) -> None:
        self.update_ambient(dt)
        tr = self.true
        amb = self.ctx.ambient
        q_mw = sum(u.heat_to_cooling_water_mw() for u in self.units)
        fans = sum(1 for i in range(1, N_FANS + 1) if self.cond[f"cooling_tower.fan{i}"])
        approach = (3.5 + 5.0 * (q_mw / 45.0) * (N_FANS / max(fans, 0.5)) ** 0.7) * (1.0 + self.cond["tower_fill_fouling"])
        self.basin.update(amb["wetbulb_c"] + approach, dt)
        amb["cw_supply_c"] = self.basin.value
        pumps = [i for i in range(1, N_PUMPS + 1) if self.cond[f"cw_pump{i}"]]
        flow = 0.0
        for i in range(1, N_PUMPS + 1):
            wear = self.cond[f"cw_pump{i}.wear"]
            if i in pumps:
                q_i = PUMP_NOM_M3H * (1.0 - 0.25 * wear) * (2.0 / max(len(pumps), 1)) ** 0.15
                flow += q_i
                tr[f"cw_pump_{i}_pressure_bar"] = (5.6 - 1.4 * (q_i / PUMP_NOM_M3H) ** 2) * (1.0 - 0.3 * wear)   # worn impeller: less head
                tr[f"cw_pump_{i}_current_a"] = 95.0 + 85.0 * (q_i / PUMP_NOM_M3H) * (1.0 + 0.3 * wear)
            else:
                tr[f"cw_pump_{i}_pressure_bar"] = 0.4
                tr[f"cw_pump_{i}_current_a"] = 0.0
        amb["cw_flow_m3h"] = flow
        tr["ambient_temp_c"] = amb["temp_c"]
        tr["ambient_rh_pct"] = amb["rh_pct"]
        tr["cw_supply_temp_c"] = self.basin.value
        tr["cw_return_temp_c"] = self.basin.value + (q_mw * 1e6 / (flow / 3600.0 * 1000.0 * 4186.0) if flow > 1 else 0.0)
        tr["cw_flow_m3h"] = flow
        tr["cooling_tower_fans_running"] = float(fans)

        loads = {u.name: u.electrical_load_mw() for u in self.units}
        total = sum(loads.values()) + self.cond["base_load_mw"] + 0.25 * fans + 0.3 * len(pumps)
        eaf = loads.get("eaf", 0.0)
        tr["plant_power_mw"] = total
        tr["bus_voltage_kv"] = 33.0 * (1.0 - 0.0007 * total) + 0.004 * eaf * self.flicker.step(dt)
        tr["power_factor"] = 0.95 - 0.12 * eaf / max(total, 1.0)
        o2_flow = 0.0
        ar_flow = 0.0
        for u in self.units:
            if u.name == "eaf":
                o2_flow = u.true.get("o2_lance_flow_nm3h") or 0.0
            if u.name == "lf":
                ar_flow = u.true.get("argon_flow_nlmin") or 0.0
        tr["compressed_air_bar"] = 6.6 * min(1.0, 0.85 + 0.15 * self.cond["compressor_capacity"]) - 0.002 * total
        tr["o2_header_bar"] = 12.0 - 0.0007 * o2_flow
        tr["argon_header_bar"] = 16.0 - 0.003 * ar_flow

        # shift changes 06:00 / 14:00 / 22:00 IST
        local_h = ((self.ctx.ts() + 5.5 * 3600) % 86400) / 3600.0
        shift = 0 if 6 <= local_h < 14 else (1 if 14 <= local_h < 22 else 2)
        if self._last_shift is not None and shift != self._last_shift:
            self.event("site", "shift_change", {"shift": "ABC"[shift]})
        self._last_shift = shift

    def maintenance(self, target: str) -> str:
        if target == "cooling_tower":
            self.cond["tower_fill_fouling"] = 0.0
            for i in range(1, N_FANS + 1):
                self.cond[f"cooling_tower.fan{i}"] = True
            return "cooling tower restored"
        for i in range(1, N_PUMPS + 1):
            if target == f"cw_pump{i}":
                self.cond[f"cw_pump{i}.wear"] = 0.0
                return f"CW pump {i} overhauled"
        return super().maintenance(target)
