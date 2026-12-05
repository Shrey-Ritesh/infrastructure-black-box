"""M5 — Ladle furnace (secondary metallurgy).

One ladle is treated at a time:
  arrival (temperature dip + sample) → alloy additions → arc heating with argon stirring → trim →
  final dip + sample → hold until the caster needs it → dispatch.
Steel temperature itself is integrated by the ladle fleet model (heat to lining, surface loss); the LF adds
arc heat and stirring losses. Chemistry moves toward the additions with a mixing time set by argon flow.
Lab results arrive a few minutes after sampling.
"""

from __future__ import annotations

import math
from typing import Any, Callable

from ..core.clock import iso
from ..core.steel import grade
from ..core.unit import PlantContext, Unit
from ..instrumentation.control import FirstOrder, RampLimiter
from ..plant.ladles import LadleFleet
from ..plant.material import Ladle

ALLOYS = {  # element -> (material name, content, recovery)
    "Mn": ("FeMn_HC", 0.75, 0.92),
    "Si": ("FeSi75", 0.75, 0.80),
    "Al": ("Al_wire", 1.00, 0.55),
    "C":  ("carbon_raiser", 0.98, 0.85),
}


class LadleFurnace(Unit):
    name = "lf"

    def __init__(self, ctx: PlantContext, fleet: LadleFleet, cfg: dict[str, Any] | None = None,
                 dispatch_ok: Callable[[], bool] | None = None,
                 on_dispatch: Callable[[Ladle], None] | None = None):
        super().__init__(ctx, cfg)
        self.fleet = fleet
        self.dispatch_ok = dispatch_ok or (lambda: True)
        self.on_dispatch = on_dispatch or (lambda l: None)
        self.queue: list[Ladle] = []
        self.ladle: Ladle | None = None
        self.state = "idle"     # idle | treating | holding
        self.state_t = 0.0
        self.power = RampLimiter(rate=4.0, value=0.0)        # MW/s
        self.argon = FirstOrder(tau=3.0, value=0.0)
        self.electrode_mm = 0.0
        self.pending_additions: list[tuple[float, str, float]] = []
        self.pending_lab: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
        self.next_dip_t = 0.0
        self.energy_kwh = 0.0
        self.arrival_t = 0.0
        self.chem_target: dict[str, float] = {}
        self.cond.update({
            "target_superheat_c": 25.0,
            "arc_power_mw": 18.0,
            "arc_efficiency": 0.45,
            "argon_flow_sp_nlmin": 0.0,          # 0 = automatic recipe
            "porous_plug_condition": 1.0,        # gas permeability factor (1 = new plug)
            "min_treatment_min": 28.0,
        })
        self._register()

    def _register(self) -> None:
        eq = "lf1"
        self.register(eq, "lf_arc_power_mw", "MW", "electrical", 1)
        self.register(eq, "lf_electrode_position_mm", "mm", "position", 1)
        self.register(eq, "argon_flow_nlmin", "NL/min", "flow", 1, has_sp=True)
        self.register(eq, "argon_pressure_bar", "bar", "pressure", 1)
        self.register(eq, "ladle_shell_temp_c_max", "degC", "scanner", 30)
        self.register(eq, "ladle_shell_temp_c_mean", "degC", "scanner", 30)
        self.register(eq, "lf_roof_water_dt_c", "degC", "tc_water", 2)
        self.register(eq, "ladle_wait_time_min", "min", "exact", 10, resolution=0.1)
        self.register(eq, "lf_energy_kwh", "kWh", "counter", 5)

    # ---------------------------------------------------------------------------------
    def arrive(self, lad: Ladle) -> None:
        lad.location = "lf_queue"
        self.queue.append(lad)

    def target_temp(self, lad: Ladle) -> float:
        g = grade(lad.heat.grade)
        return g["liquidus"] + self.cond["target_superheat_c"] + 14.0 + 22.0   # + tundish drop + casting-time loss

    def _start(self, lad: Ladle) -> None:
        now = self.ctx.now()
        self.ladle, self.state, self.state_t = lad, "treating", now
        self.arrival_t = now
        lad.location = "lf"
        self.energy_kwh = 0.0
        self.material_ids["lf1"] = {"heat_id": lad.heat.heat_id, "ladle_id": lad.ladle_id}
        g = grade(lad.heat.grade)
        self.chem_target = {k: g[k] for k in ("C", "Mn", "Si", "S", "Al")}
        T = self.spot("steel_temp", lad.heat.temp_c)
        self.event("lf1", "ladle_arrived", {"ladle_id": lad.ladle_id, "grade": lad.heat.grade,
                                            "steel_t": lad.heat.mass_t, "lining_heats": lad.lining_heats,
                                            "ladle_preheat_temp_c": lad.lining_temp_c})
        self.event("lf1", "temp_dip", {"steel_temp_c": T})
        self._sample()
        # plan additions from the arrival chemistry (operators use the EAF tap sample)
        mass_kg = lad.heat.mass_t * 1000.0
        t_add = now + 180.0
        for el in ("Al", "Mn", "Si", "C"):
            need = self.chem_target[el] - lad.heat.chem.get(el, 0.0)
            if el == "Al":
                need = self.chem_target["Al"] + 0.02 - lad.heat.chem.get("Al", 0.0)   # deoxidation consumes Al
            if need > 0.002:
                mat, content, rec = ALLOYS[el]
                kg = need / 100.0 * mass_kg / (content * rec)
                kg *= 1.0 + float(self.rng.normal(0, 0.03))
                self.pending_additions.append((t_add, el, kg))
                t_add += 120.0
        self.next_dip_t = now + 12 * 60.0

    def _sample(self) -> None:
        lad = self.ladle
        sampled = {k: max(0.0, v + float(self.rng.normal(0, 0.003 if k != "S" else 0.0006)))
                   for k, v in lad.heat.chem.items() if not k.startswith("_")}
        due = self.ctx.now() + float(self.rng.uniform(180.0, 300.0))
        self.pending_lab.append((due, {"sampled_at": iso(self.ctx.ts()), **{f"{k.lower()}_pct": round(v, 4) for k, v in sampled.items()}},
                                 {"heat_id": lad.heat.heat_id, "ladle_id": lad.ladle_id}))

    def _dispatch(self) -> None:
        lad = self.ladle
        T = self.spot("steel_temp", lad.heat.temp_c)
        self.event("lf1", "temp_dip", {"steel_temp_c": T})
        self.event("lf1", "ladle_to_caster", {"ladle_id": lad.ladle_id, "treatment_min": (self.ctx.now() - self.arrival_t) / 60.0,
                                              "lf_energy_kwh": self.energy_kwh})
        self.fleet.stirring.pop(lad.ladle_id, None)
        self.fleet.heating.pop(lad.ladle_id, None)
        self.ladle = None
        self.state, self.state_t = "idle", self.ctx.now()
        self.material_ids["lf1"] = {}
        lad.location = "transfer"
        self.on_dispatch(lad)

    # ---------------------------------------------------------------------------------
    def step(self, dt: float) -> None:
        now = self.ctx.now()
        tr = self.true
        amb = self.ctx.ambient["temp_c"]
        # lab results are delivered even after the ladle has left
        while self.pending_lab and self.pending_lab[0][0] <= now:
            _, data, mat = self.pending_lab.pop(0)
            self.event("lf1", "lab_result", data, mat)

        if self.ladle is None and self.queue:
            self._start(self.queue.pop(0))

        p_target = 0.0
        ar_sp = 0.0
        lad = self.ladle
        if lad is not None:
            heat = lad.heat
            el = now - self.state_t
            tgt = self.target_temp(lad)
            # additions
            while self.pending_additions and self.pending_additions[0][0] <= now:
                _, elem, kg = self.pending_additions.pop(0)
                mat, content, rec = ALLOYS[elem]
                self.event("lf1", "alloy_added", {"material": mat, "kg": round(kg, 1)})
                heat.chem[f"_{elem}_pending"] = heat.chem.get(f"_{elem}_pending", 0.0) + kg * content * rec / (heat.mass_t * 1000.0) * 100.0
                heat.temp_c -= 0.012 * kg if elem != "Al" else -0.004 * kg
            # argon recipe
            recent_add = any(k.endswith("_pending") and v > 1e-4 for k, v in heat.chem.items())
            ar_sp = 450.0 if recent_add else (250.0 if self.state == "treating" else 90.0)
            if self.cond["argon_flow_sp_nlmin"] > 0:
                ar_sp = self.cond["argon_flow_sp_nlmin"]
            # heating: treat to target, then hold within a band
            if self.state == "treating":
                if heat.temp_c < tgt - 1.0:
                    p_target = self.cond["arc_power_mw"]
                done_chem = not recent_add and not self.pending_additions
                if el >= self.cond["min_treatment_min"] * 60.0 and done_chem and abs(heat.temp_c - tgt) < 4.0:
                    self.state, self.state_t = "holding", now
                    self._sample()
            elif self.state == "holding":
                if heat.temp_c < tgt - 4.0:
                    p_target = self.cond["arc_power_mw"] * 0.6
                if self.dispatch_ok():
                    self._dispatch()
                    lad = None
            if lad is not None and now >= self.next_dip_t:
                self.event("lf1", "temp_dip", {"steel_temp_c": self.spot("steel_temp", heat.temp_c)})
                self.next_dip_t = now + 10 * 60.0
        p = self.power.update(p_target, dt)
        flow = self.argon.update(ar_sp, dt)
        perm = max(self.cond["porous_plug_condition"], 0.05) * (lad.plug_permeability if lad else 1.0)
        if lad is not None:
            heat = lad.heat
            self.fleet.heating[lad.ladle_id] = p * 1e6 * self.cond["arc_efficiency"]
            self.fleet.stirring[lad.ladle_id] = 0.12e6 * flow / 300.0
            # mixing of additions and desulphurisation
            tau_mix = 150.0 * math.sqrt(300.0 / max(flow, 20.0))
            for elem in ("Mn", "Si", "Al", "C"):
                k = f"_{elem}_pending"
                pend = heat.chem.get(k, 0.0)
                if pend > 0:
                    moved = pend * (1.0 - math.exp(-dt / tau_mix))
                    heat.chem[k] = pend - moved
                    heat.chem[elem] = heat.chem.get(elem, 0.0) + moved
            heat.chem["S"] = heat.chem.get("S", 0.02) * math.exp(-dt * (flow / 300.0) / 1500.0)
            self.energy_kwh += p * 1000.0 * dt / 3600.0
            shell_mean, shell_max = self.fleet.shell_temp(lad, amb)
            tr["ladle_shell_temp_c_mean"] = shell_mean
            tr["ladle_shell_temp_c_max"] = shell_max
            tr["ladle_wait_time_min"] = (now - self.arrival_t) / 60.0
        else:
            tr["ladle_shell_temp_c_mean"] = None
            tr["ladle_shell_temp_c_max"] = None
            tr["ladle_wait_time_min"] = 0.0
        self.electrode_mm += ((1800.0 if p > 0.5 else 300.0) - self.electrode_mm) * min(1.0, dt / 20.0)
        tr["lf_arc_power_mw"] = p
        tr["lf_electrode_position_mm"] = self.electrode_mm
        tr["argon_flow_nlmin"] = flow
        self.sp["argon_flow_nlmin"] = ar_sp
        tr["argon_pressure_bar"] = (2.0 + 0.006 * flow / perm) if flow > 5 else 0.2
        tr["lf_roof_water_dt_c"] = 2.0 + 0.45 * p
        tr["lf_energy_kwh"] = self.energy_kwh
        self._p = p

    def heat_to_cooling_water_mw(self) -> float:
        return 0.5 + 0.15 * getattr(self, "_p", 0.0)

    def electrical_load_mw(self) -> float:
        return 0.3 + getattr(self, "_p", 0.0)

    def maintenance(self, target: str) -> str:
        if target in ("porous_plug", "plug"):
            self.cond["porous_plug_condition"] = 1.0
            if self.ladle is not None:
                self.ladle.plug_permeability = 1.0
            return "porous plug replaced / cleaned"
        return super().maintenance(target)
