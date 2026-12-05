"""M6 — Electric arc furnace (AC, 3 electrodes, ~100 t tap weight).

Phases: charging → bore_in → melting → (charging → bore_in → melting for bucket 2) → refining →
tapping → turnaround. If no ladle is ready at the end of refining, the furnace holds at low power.

Model (docs/PHYSICS.md §1, §4):
  * Bath energy balance on total enthalpy with latent heat (enthalpy method). Melt fraction follows from H.
  * Arc power to the bath with a phase-dependent efficiency (arcs shielded by scrap during bore-in;
    exposed at flat bath unless covered by foamy slag). The rest goes to water-cooled panels and off-gas.
  * Chemical energy from oxygen lancing (carbon and iron oxidation).
  * Decarburisation from oxygen; CO generation drives off-gas composition, temperature and furnace pressure.
  * Electrical: power from transformer tap and current; current noise by phase (arc stability).
  * Scrap mix (heavy, shredded, pig iron, DRI) sets charge carbon, moisture, energy demand and yield.
"""

from __future__ import annotations

import math
from typing import Any, Callable

import numpy as np

from ..core.rng import OUNoise
from ..core.steel import Enthalpy
from ..core.unit import PlantContext, Unit
from ..instrumentation.control import FirstOrder, RampLimiter
from ..plant.material import Heat, Ladle

N_PANELS = 10
N_SHELL_TC = 6
PHASES = ("charging", "bore_in", "melting", "refining", "holding", "tapping", "turnaround")
TAP_V = {"bore_in": 720.0, "melting": 960.0, "refining": 860.0, "holding": 760.0}
POWER_MW = {"bore_in": 48.0, "melting": 72.0, "refining": 58.0, "holding": 18.0}
CURRENT_NOISE = {"bore_in": 0.12, "melting": 0.07, "refining": 0.025, "holding": 0.03}
ETA = {"bore_in": 0.82, "melting": 0.80, "refining": 0.55, "holding": 0.5}
O2_NM3H = {"charging": 0.0, "bore_in": 600.0, "melting": 2300.0, "refining": 3200.0, "holding": 400.0}
CARBON_KGMIN = {"refining": 28.0, "melting": 8.0}


class ElectricArcFurnace(Unit):
    name = "eaf"

    def __init__(self, ctx: PlantContext, cfg: dict[str, Any] | None = None,
                 get_ladle: Callable[[], Ladle | None] | None = None,
                 on_tap: Callable[[Ladle], None] | None = None,
                 next_grade: Callable[[], str] | None = None):
        super().__init__(ctx, cfg)
        self.get_ladle = get_ladle or (lambda: None)
        self.on_tap = on_tap or (lambda l: None)
        self.next_grade = next_grade or (lambda: "SAE1008")
        self.enth = Enthalpy(1500.0, 1530.0)
        self.heel_t = float(self.cfg.get("hot_heel_t", 15.0))
        self.charge_t = float(self.cfg.get("charge_t", 104.0))
        self.heat_seq = int(self.cfg.get("first_heat_no", 1))
        self.year = 26
        self.phase = "turnaround"
        self.phase_t = 0.0
        self.mass_kg = self.heel_t * 1000.0
        self.H = float(self.enth.H(1590.0))
        self.C_pct = 0.08
        self.bucket = 0
        self.buckets: list[float] = []
        self.heat_id: str | None = None
        self.grade = "SAE1008"
        self.mix: dict[str, float] = {}
        self.latent_factor = 1.0
        self.yield_ = 0.91
        self.moisture = 0.3
        self.power = RampLimiter(rate=6.0, value=0.0)      # MW/s
        self.o2 = FirstOrder(tau=8.0, value=0.0)
        self.carbon = FirstOrder(tau=5.0, value=0.0)
        self.foam = FirstOrder(tau=60.0, value=0.0)
        self.offgas_T = FirstOrder(tau=20.0, value=300.0)
        self.pressure = FirstOrder(tau=1.5, value=-8.0)
        self.T_oil = 55.0
        self.electrode_pos = np.zeros(3)
        self.electrode_used_mm = 0.0
        self.i_noise = [OUNoise(ctx.rng.get(f"eaf.inoise.{k}"), 1.0, 0.6) for k in range(3)]
        self.p_noise = OUNoise(ctx.rng.get("eaf.pnoise"), 1.0, 3.0)
        self.panel_w = np.abs(1.0 + 0.25 * ctx.rng.get("eaf.panels").standard_normal(N_PANELS))
        self.panel_w /= self.panel_w.sum()
        self.panel_noise = [OUNoise(ctx.rng.get(f"eaf.pn.{k}"), 0.06, 20.0) for k in range(N_PANELS)]
        self.shell_T = np.full(N_SHELL_TC, 90.0)
        self.energy_kwh = 0.0
        self.power_on_s = 0.0
        self.heat_start_t = 0.0
        self.last_tap_t: float | None = None
        self.pending_lab: list[tuple[float, dict, dict]] = []
        self.dips_done: set[str] = set()
        self.tapped_t = 0.0
        self.taps = 0
        self.tap_kwh_t: list[float] = []
        self._q_panels = 0.0
        self.cond.update({
            "scrap_mix": {"heavy": 0.45, "shredded": 0.40, "pig_iron": 0.10, "dri": 0.05},
            "scrap_moisture": 0.3,         # relative (0 dry … 1 wet)
            "tap_temp_aim_c": 1635.0,
            "tap_carbon_aim_pct": 0.06,
            "o2_rate_factor": 1.0,
            "carbon_injection_factor": 1.0,
            "foaming_factor": 1.0,
            "power_factor_limit": 1.0,     # transformer/grid limitation (1 = full power available)
            "offgas_fan_capacity": 1.0,
        })
        for i in range(N_PANELS):
            self.cond[f"panel{i+1}.leak_fraction"] = 0.0
        for i in range(N_SHELL_TC):
            self.cond[f"hearth_wear.{i+1}"] = float(np.clip(0.2 + 0.1 * self.rng.standard_normal(), 0, 0.6))
        self._register()

    def _register(self) -> None:
        eq = "eaf1"
        self.register(eq, "active_power_mw", "MW", "electrical", 1)
        self.register(eq, "arc_voltage_v", "V", "electrical", 1)
        self.register(eq, "transformer_tap", "-", "exact", 5, resolution=1)
        for k in "abc":
            self.register(eq, f"electrode_current_ka_{k}", "kA", "electrical", 1)
            self.register(eq, f"electrode_position_mm_{k}", "mm", "position", 1, sigma=1.0, resolution=1)
        self.register(eq, "transformer_oil_temp_c", "degC", "tc_oil", 5)
        self.register(eq, "o2_lance_flow_nm3h", "Nm3/h", "flow", 1, has_sp=True)
        self.register(eq, "carbon_injection_kgmin", "kg/min", "flow", 1, has_sp=True)
        self.register(eq, "offgas_temp_c", "degC", "tc_furnace", 2, tau=10.0)
        self.register(eq, "offgas_co_pct", "%", "gas", 2)
        self.register(eq, "offgas_co2_pct", "%", "gas", 2)
        self.register(eq, "offgas_o2_pct", "%", "gas", 2)
        self.register(eq, "offgas_h2_pct", "%", "gas", 2, sigma=0.03)
        self.register(eq, "furnace_pressure_pa", "Pa", "draft", 1)
        self.register(eq, "panel_water_in_c", "degC", "tc_water", 2)
        for i in range(1, N_PANELS + 1):
            self.register(eq, f"panel_{i}_water_out_c", "degC", "tc_water", 2)
            self.register(eq, f"panel_{i}_flow_in_m3h", "m3/h", "flow", 2)
            self.register(eq, f"panel_{i}_flow_out_m3h", "m3/h", "flow", 2)
        for i in range(1, N_SHELL_TC + 1):
            self.register(eq, f"shell_tc_{i}_c", "degC", "tc_shell", 10)
        self.register(eq, "energy_kwh", "kWh", "counter", 5)

    # ---------------------------------------------------------------------------------
    @property
    def T(self) -> float:
        return float(self.enth.T(self.H))

    @property
    def melt_fraction(self) -> float:
        return float(self.enth.liquid_fraction(self.H))

    def _set_phase(self, ph: str) -> None:
        old = self.phase
        self.phase, self.phase_t = ph, self.ctx.now()
        self.event("eaf1", "phase_change", {"from": old, "to": ph, "bucket": self.bucket})

    def _new_heat(self) -> None:
        self.heat_id = f"H{self.year:02d}-{self.heat_seq:04d}"
        self.heat_seq += 1
        self.grade = self.next_grade()
        base = dict(self.cond["scrap_mix"])
        noise = {k: max(0.0, v * (1.0 + 0.15 * float(self.rng.normal()))) for k, v in base.items()}
        tot = sum(noise.values()) or 1.0
        self.mix = {k: v / tot for k, v in noise.items()}
        dri, pig = self.mix.get("dri", 0.0), self.mix.get("pig_iron", 0.0)
        self.latent_factor = 1.0 + 0.6 * dri + 0.05 * self.mix.get("heavy", 0.0)
        self.yield_ = 0.92 - 0.06 * dri + 0.03 * pig - 0.02 * self.mix.get("shredded", 0.0)
        self.moisture = self.cond["scrap_moisture"] * (0.6 + 0.8 * self.mix.get("shredded", 0.0)) * (1.0 + 0.3 * float(self.rng.normal()))
        self.buckets = [0.62 * self.charge_t, 0.38 * self.charge_t]
        self.bucket = 0
        self.energy_kwh = 0.0
        self.power_on_s = 0.0
        self.heat_start_t = self.ctx.now()
        self.dips_done = set()
        self.material_ids["eaf1"] = {"heat_id": self.heat_id}
        self.event("eaf1", "heat_start", {"grade": self.grade, "scrap_mix": {k: round(v, 3) for k, v in self.mix.items()},
                                          "charge_t": self.charge_t})

    def _charge_bucket(self) -> None:
        m = self.buckets[self.bucket] * 1000.0
        H_scrap = float(self.enth.H(30.0))
        # latent demand of DRI/heavy scrap handled as extra enthalpy deficit
        H_eff = H_scrap - (self.latent_factor - 1.0) * 270e3
        C_scrap = 0.08 + 2.5 * self.mix.get("pig_iron", 0.0) + 1.0 * self.mix.get("dri", 0.0)
        self.C_pct = (self.C_pct * self.mass_kg + C_scrap * m) / (self.mass_kg + m)
        self.H = (self.H * self.mass_kg + H_eff * m) / (self.mass_kg + m)
        self.mass_kg += m
        self.bucket += 1
        self.event("eaf1", "bucket_charged", {"bucket": self.bucket, "scrap_t": m / 1000.0})

    # ---------------------------------------------------------------------------------
    def step(self, dt: float) -> None:
        now = self.ctx.now()
        el = now - self.phase_t
        ph = self.phase
        tr = self.true
        cw = self.ctx.ambient["cw_supply_c"]

        while self.pending_lab and self.pending_lab[0][0] <= now:
            _, data, mat = self.pending_lab.pop(0)
            self.event("eaf1", "lab_result", data, mat)

        # ---- phase logic -------------------------------------------------------------------
        if ph == "turnaround":
            if el >= 180.0:
                if self.electrode_used_mm > 650.0:
                    self.event("eaf1", "electrode_addition", {"length_mm": round(self.electrode_used_mm)})
                    self.electrode_used_mm = 0.0
                self._new_heat()
                self._set_phase("charging")
        elif ph == "charging":
            if el >= 150.0:
                self._charge_bucket()
                self._set_phase("bore_in")
        elif ph == "bore_in":
            if el >= (240.0 if self.bucket == 1 else 120.0):
                self._set_phase("melting")
        elif ph == "melting":
            mf = self.melt_fraction
            if self.bucket == 1 and mf >= 0.62:
                self._set_phase("charging")
            elif self.bucket >= 2 and mf >= 0.995:
                self._set_phase("refining")
                lab_due = now + 180.0
                self.pending_lab.append((lab_due, {"sample": "refining_start", "c_pct": round(self.C_pct + float(self.rng.normal(0, 0.004)), 4)},
                                         {"heat_id": self.heat_id}))
        elif ph == "refining":
            if el >= 240.0 and "r1" not in self.dips_done:
                self.dips_done.add("r1")
                self.event("eaf1", "temp_dip", {"bath_temp_c": self.spot("bath_temp", self.T)})
            c_ok = (self.C_pct <= self.cond["tap_carbon_aim_pct"] + 0.05 or el >= 900.0
                    or self.T >= self.cond["tap_temp_aim_c"] + 12.0)
            if self.T >= self.cond["tap_temp_aim_c"] and c_ok and el >= 240.0:
                self.event("eaf1", "temp_dip", {"bath_temp_c": self.spot("bath_temp", self.T)})
                self._try_tap()
        elif ph == "holding":
            if el % 60.0 < dt:
                self._try_tap()
        elif ph == "tapping":
            if el >= 240.0:
                self._finish_tap()

        ph = self.phase
        # ---- electrical ---------------------------------------------------------------------
        powered = ph in POWER_MW
        p_target = POWER_MW.get(ph, 0.0) * self.cond["power_factor_limit"]
        if ph == "bore_in":
            p_target *= min(1.0, 0.4 + el / 90.0)
        if ph == "refining" and self.T >= self.cond["tap_temp_aim_c"]:
            p_target = 8.0      # at temperature, waiting for carbon: arcs back
        if ph == "holding":
            p_target = POWER_MW["holding"] if self.T < self.cond["tap_temp_aim_c"] else 4.0
        p = self.power.update(p_target, dt)
        sig = CURRENT_NOISE.get(ph, 0.0)
        p_inst = max(0.0, p * (1.0 + 0.5 * sig * self.p_noise.step(dt))) if powered else 0.0
        V = TAP_V.get(ph, 0.0)
        pf = 0.82
        I_mean = p_inst * 1e6 / (math.sqrt(3) * V * pf) / 1000.0 if V > 0 and p_inst > 0.05 else 0.0
        currents = [max(0.0, I_mean * (1.0 + sig * n.step(dt))) for n in self.i_noise]
        if p_inst > 0.5:
            self.power_on_s += dt
        self.energy_kwh += p_inst * 1000.0 * dt / 3600.0

        # ---- chemistry & energy -----------------------------------------------------------------
        o2_sp = O2_NM3H.get(ph, 0.0) * self.cond["o2_rate_factor"] if ph != "tapping" else 0.0
        if ph == "melting" and self.melt_fraction < 0.2:
            o2_sp *= 0.5
        o2 = self.o2.update(o2_sp, dt)
        c_sp = CARBON_KGMIN.get(ph, 0.0) * self.cond["carbon_injection_factor"]
        carb = self.carbon.update(c_sp, dt)
        liquid = self.melt_fraction
        C_kg = self.C_pct / 100.0 * self.mass_kg
        o2_s = o2 / 3600.0
        decarb_kg_s = o2_s * 0.72 / 0.93 * (self.C_pct / (self.C_pct + 0.04)) * max(liquid, 0.45)
        decarb_kg_s = min(decarb_kg_s, C_kg / max(dt, 1e-6))
        C_kg += (carb / 60.0 * 0.35 - decarb_kg_s) * dt
        self.C_pct = max(0.02, C_kg / self.mass_kg * 100.0)
        foam_target = min(1.0, carb / 25.0) * min(1.0, o2 / 2500.0) * self.cond["foaming_factor"] if ph in ("refining", "holding") else 0.1
        foam = self.foam.update(foam_target, dt)
        eta = ETA.get(ph, 0.0)
        if ph in ("refining", "holding"):
            eta = 0.52 + 0.22 * foam
        p_chem = o2_s * 4.0 * 3.6e6 * 0.62 + (1.2e6 if ph == "melting" else 0.0)
        q_bath_loss = 1.6e6 * liquid
        self.H += (p_inst * 1e6 * eta + p_chem - q_bath_loss) * dt / self.mass_kg
        # panels and off-gas
        leak = np.array([self.cond[f"panel{i+1}.leak_fraction"] for i in range(N_PANELS)])
        exposure = (1.0 - eta) * (0.55 if ph != "bore_in" else 0.35)
        q_panels = p_inst * 1e6 * exposure + 1.5e6 * liquid + (0.8e6 if ph == "charging" else 0.0)
        self._q_panels = q_panels

        # off-gas composition
        co_gen = decarb_kg_s * 1.87                           # Nm³/s
        roof_open = ph in ("charging", "tapping", "turnaround")
        fan = self.cond["offgas_fan_capacity"]
        air_in = (12.0 if roof_open else 4.0) * fan
        o2_avail = 0.21 * air_in + 0.05 * o2_s
        burned = min(0.38 * co_gen, 2.0 * o2_avail)
        co = co_gen - burned
        co2 = burned + (0.05 if ph == "melting" else 0.0)
        o2_left = max(o2_avail - burned / 2.0, 0.0)
        steam_leak = float(leak.sum()) * 90.0 / 3600.0 * 1000.0 * 1.24 * 0.10 * (0.3 + 0.7 * liquid)   # kg/s water -> Nm³/s H2 (part reacts)
        h2 = 0.004 * self.moisture * (1.0 if powered else 0.2) + steam_leak + 0.0005
        n2 = 0.79 * air_in
        total = co + co2 + o2_left + h2 + n2
        T_off_target = 220.0 + 14.0 * p_inst * (1.0 - eta) + 220.0 * min(co_gen, 3.0) * 0.38
        T_off = self.offgas_T.update(T_off_target, dt)
        p_target_pa = (-2.0 if roof_open else -10.0 + 6.0 * (co_gen + o2_s * 0.2) - 8.0 * (fan - 1.0) + 25.0 * max(0.0, 1.0 - fan))
        if ph == "charging" and el > 140.0:
            p_target_pa += 30.0                                 # puff when the bucket drops
        if ph == "melting" and self.rng.random() < dt / 90.0:   # scrap cave-in
            self.pressure.value += float(self.rng.uniform(5, 20))
        pr = self.pressure.update(p_target_pa, dt)

        # electrodes
        pos_target = {"charging": 0.0, "turnaround": 0.0, "tapping": 300.0, "bore_in": 600.0 + 2000.0 * min(el / 240.0, 1.0),
                      "melting": 2850.0, "refining": 2500.0, "holding": 2500.0}[ph]
        for k in range(3):
            noise = (currents[k] / max(I_mean, 1e-6) - 1.0) * 120.0 if I_mean > 0 else 0.0
            self.electrode_pos[k] += (pos_target + self.electrode_used_mm + noise - self.electrode_pos[k]) * min(1.0, dt / 4.0)
        self.electrode_used_mm += (2.0 / 60.0) * dt * (p_inst / 70.0)

        # transformer oil, shell
        load = (I_mean / 60.0) ** 2
        self.T_oil += ((cw + 18.0 + 30.0 * load) - self.T_oil) * dt / 4000.0
        for i in range(N_SHELL_TC):
            wear = self.cond[f"hearth_wear.{i+1}"]
            target = self.ctx.ambient["temp_c"] + 40.0 + 220.0 * wear * (0.5 + 0.5 * liquid)
            self.shell_T[i] += (target - self.shell_T[i]) * dt / 1800.0

        # ---- telemetry values ---------------------------------------------------------------------
        tr["active_power_mw"] = p_inst
        tr["arc_voltage_v"] = V * (1.0 + 0.3 * sig * self.p_noise.x) if powered else 0.0
        tr["transformer_tap"] = {720.0: 6, 760.0: 7, 860.0: 9, 960.0: 11}.get(V, 0)
        for k, n in zip("abc", range(3)):
            tr[f"electrode_current_ka_{k}"] = currents[n]
            tr[f"electrode_position_mm_{k}"] = self.electrode_pos[n]
        tr["transformer_oil_temp_c"] = self.T_oil
        tr["o2_lance_flow_nm3h"] = o2
        self.sp["o2_lance_flow_nm3h"] = o2_sp
        tr["carbon_injection_kgmin"] = carb
        self.sp["carbon_injection_kgmin"] = c_sp
        tr["offgas_temp_c"] = T_off
        tr["offgas_co_pct"] = 100.0 * co / total
        tr["offgas_co2_pct"] = 100.0 * co2 / total
        tr["offgas_o2_pct"] = 100.0 * o2_left / total
        tr["offgas_h2_pct"] = 100.0 * h2 / total
        tr["furnace_pressure_pa"] = pr
        tr["panel_water_in_c"] = cw
        for i in range(N_PANELS):
            q_i = q_panels * self.panel_w[i] * (1.0 + self.panel_noise[i].step(dt))
            flow_in = 90.0
            flow_out = flow_in * (1.0 - leak[i])
            tr[f"panel_{i+1}_flow_in_m3h"] = flow_in
            tr[f"panel_{i+1}_flow_out_m3h"] = flow_out
            tr[f"panel_{i+1}_water_out_c"] = cw + q_i / (flow_out / 3600.0 * 1000.0 * 4186.0)
        for i in range(N_SHELL_TC):
            tr[f"shell_tc_{i+1}_c"] = self.shell_T[i]
        tr["energy_kwh"] = self.energy_kwh
        self._p = p_inst

    # ---------------------------------------------------------------------------------
    def _try_tap(self) -> None:
        lad = self.get_ladle()
        if lad is None:
            if self.phase != "holding":
                self._set_phase("holding")
            return
        self._ladle = lad
        lad.location = "eaf"
        self._set_phase("tapping")

    def _finish_tap(self) -> None:
        lad = self._ladle
        tapped_t = max(self.mass_kg / 1000.0 - self.heel_t, 0.0) * self.yield_ / 0.92
        T_tap = self.T
        chem = {"C": self.C_pct, "Mn": 0.08 + float(self.rng.normal(0, 0.01)), "Si": 0.01,
                "S": max(0.015, 0.025 + float(self.rng.normal(0, 0.004))), "Al": 0.0}
        lad.heat = Heat(self.heat_id, self.grade, tapped_t, T_tap - 38.0, chem, tapped_at=self.ctx.now())
        lad.lining_heats += 1
        lad.location = "transfer"
        kwh_t = self.energy_kwh / max(tapped_t, 1.0)
        ttt = (self.ctx.now() - self.last_tap_t) / 60.0 if self.last_tap_t is not None else None
        self.last_tap_t = self.ctx.now()
        self.taps += 1
        self.tapped_t += tapped_t
        self.tap_kwh_t.append(kwh_t)
        self.event("eaf1", "tap_end", {"ladle_id": lad.ladle_id, "tapped_t": tapped_t, "tap_temp_c": self.spot("bath_temp", T_tap),
                                       "energy_kwh": self.energy_kwh, "kwh_per_t": kwh_t,
                                       "power_on_min": self.power_on_s / 60.0, "tap_to_tap_min": ttt, "grade": self.grade},
                   {"heat_id": self.heat_id, "ladle_id": lad.ladle_id})
        # keep the hot heel
        self.mass_kg = self.heel_t * 1000.0
        self.H = float(self.enth.H(T_tap))
        self.on_tap(lad)
        self._ladle = None
        self.material_ids["eaf1"] = {}
        self._set_phase("turnaround")

    def warm_start(self) -> None:
        """Begin at the start of a heat (turnaround almost done)."""
        self.phase, self.phase_t = "turnaround", self.ctx.now() - 170.0
        self.last_tap_t = self.ctx.now() - 180.0

    def heat_to_cooling_water_mw(self) -> float:
        return self._q_panels / 1e6 + 1.0

    def electrical_load_mw(self) -> float:
        return 1.5 + getattr(self, "_p", 0.0)

    def maintenance(self, target: str) -> str:
        for i in range(N_PANELS):
            if target == f"panel{i+1}":
                self.cond[f"panel{i+1}.leak_fraction"] = 0.0
                return f"panel {i+1} repaired"
        if target.startswith("hearth"):
            for i in range(N_SHELL_TC):
                self.cond[f"hearth_wear.{i+1}"] = 0.1
            return "hearth gunned"
        return super().maintenance(target)
