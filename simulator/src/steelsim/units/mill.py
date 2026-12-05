"""M3 — Hot strip mill: roughing, 6 finishing stands, run-out table, coiler.

Each discharged slab becomes one bar: roughing (5 passes to a 35 mm transfer bar), finishing through
F1–F6 to product thickness, run-out-table cooling to the coiling temperature, coil.

Model (docs/PHYSICS.md §5, §7):
  * thickness schedule from fixed relative reductions scaled to reach the product thickness
  * constant mass flow through the stands: v_i · h_i = v_exit · h_exit
  * strip temperature per stand: radiation over the interstand time, roll contact loss, deformation heat,
    interstand cooling (controlled to hit the finishing temperature target)
  * roll force from a temperature-, strain-rate- and grade-dependent flow stress
  * torque / power / motor current from force and speed
  * bearing temperature and vibration from load, hours run and wear
  * run-out-table water controlled to hit the coiling temperature target
"""

from __future__ import annotations

import math
from typing import Any, Callable

import numpy as np

from ..core.steel import K0, SIGMA, grade
from ..core.unit import PlantContext, Unit
from ..instrumentation.control import PID, FirstOrder, RampLimiter
from ..plant.material import Coil, Slab

N_STANDS = 6
REDUCTIONS = np.array([0.42, 0.38, 0.32, 0.26, 0.18, 0.11])
ROLL_R = np.array([0.36, 0.36, 0.34, 0.32, 0.30, 0.30])   # work-roll radius [m]
INTERSTAND_M = 5.5
TRANSFER_BAR_MM = 35.0
N_LOOPERS = N_STANDS - 1
N_BANKS = 4
BANK_MAX_LMIN = 3000.0


def thickness_schedule(h0: float, hf: float) -> np.ndarray:
    lo, hi = 0.0, 3.0
    for _ in range(60):
        k = 0.5 * (lo + hi)
        h = h0 * np.cumprod(1 - np.clip(REDUCTIONS * k, 0, 0.6))
        if h[-1] > hf:
            lo = k
        else:
            hi = k
    return h0 * np.cumprod(1 - np.clip(REDUCTIONS * 0.5 * (lo + hi), 0, 0.6))


def flow_stress_mpa(T_c, strain_rate, flow_k: float):
    return 150.0 * np.exp(-0.0026 * (np.asarray(T_c) - 900.0)) * np.power(np.maximum(strain_rate, 0.1) / 10.0, 0.12) * flow_k


class HotStripMill(Unit):
    name = "mill"

    def __init__(self, ctx: PlantContext, cfg: dict[str, Any] | None = None,
                 on_coil: Callable[[Coil], None] | None = None):
        super().__init__(ctx, cfg)
        self.on_coil = on_coil or (lambda c: None)
        self.state = "idle"        # idle | roughing | transfer | finishing | tail_out
        self.state_t = 0.0
        self.bar: Slab | None = None
        self.products = list(self.cfg.get("products_mm", [3.0, 2.5, 4.0, 3.0, 6.0]))
        self._prod_i = 0
        self.coils = 0
        self.rolled_t = 0.0
        self.isc_pid = PID(kp=0.6, ki=0.05, out_min=0, out_max=100, out0=30, direct=False)
        self.rot_pid = PID(kp=0.05, ki=0.02, out_min=30, out_max=70, out0=50, direct=False)
        self.rot_flow = FirstOrder(tau=2.0, value=0.0)
        self.T_bearing = np.full(N_STANDS, 45.0)
        self.hours_run = np.zeros(N_STANDS)
        self.speed_ramp = [RampLimiter(rate=3.0, value=1.5) for _ in range(N_STANDS)]
        self.hyd = FirstOrder(tau=4.0, value=285.0)
        self.tension_tr = np.zeros(N_LOOPERS)
        self._P = np.zeros(N_STANDS)
        self.cond.update({
            "fdt_sp_c": 880.0,
            "coil_temp_sp_c": 600.0,
            "exit_speed_factor": 1.0,
            "isc_capacity": 1.0,
        })
        for i in range(N_STANDS):
            self.cond[f"f{i+1}.bearing_wear"] = 0.0
            self.cond[f"f{i+1}.roll_wear"] = 0.0
        for b in range(N_BANKS):
            self.cond[f"rot.bank{b+1}.capacity"] = 1.0
        self._register()
        self._idle_values()

    def _register(self) -> None:
        eq = "hsm1"
        self.register(eq, "rougher_force_mn", "MN", "force", 0.5)
        self.register(eq, "transfer_bar_temp_c", "degC", "pyro_strip", 1)
        for i in range(1, N_STANDS + 1):
            f = f"f{i}"
            self.register(eq, f"roll_force_mn_{f}", "MN", "force", 0.5)
            self.register(eq, f"motor_torque_knm_{f}", "kNm", "electrical", 0.5)
            self.register(eq, f"motor_current_a_{f}", "A", "electrical", 0.5)
            self.register(eq, f"roll_speed_mps_{f}", "m/s", "speed", 0.5)
            self.register(eq, f"roll_gap_mm_{f}", "mm", "position", 0.5, resolution=0.01, sigma=0.01)
            self.register(eq, f"strip_temp_c_after_{f}", "degC", "pyro_strip", 1)
            self.register(eq, f"bearing_temp_c_{f}", "degC", "tc_bearing", 2)
            self.register(eq, f"stand_vibration_mms_{f}", "mm/s", "vibration", 2)
        for i in range(1, N_LOOPERS + 1):
            self.register(eq, f"looper_tension_kn_{i}", "kN", "force", 0.5, has_sp=True, hi=200)
        self.register(eq, "isc_water_pct", "%", "position", 1, resolution=0.1)
        self.register(eq, "hydraulic_pressure_bar", "bar", "pressure", 1)
        for b in range(1, N_BANKS + 1):
            self.register(eq, f"rot_water_flow_lmin_bank{b}", "L/min", "flow", 1)
        self.register(eq, "finish_temp_c", "degC", "pyro_strip", 1, has_sp=True)
        self.register(eq, "coil_temp_c", "degC", "pyro_strip", 1, has_sp=True)
        self.register(eq, "exit_thickness_mm", "mm", "gauge", 1, has_sp=True)
        self.register(eq, "exit_width_mm", "mm", "gauge_width", 1, has_sp=True)
        self.register(eq, "flatness_iu", "I-units", "exact", 1, resolution=0.1)

    # ---------------------------------------------------------------------------------
    def ready(self) -> bool:
        return self.state == "idle" and self.ctx.now() - self.state_t > 15.0

    def receive(self, slab: Slab) -> None:
        self.bar = slab
        self.hf = float(self.products[self._prod_i % len(self.products)])
        self._prod_i += 1
        self.h = thickness_schedule(TRANSFER_BAR_MM, self.hf)
        self.v_exit = float(np.clip(9.0 + 4.0 * (3.0 / self.hf - 1.0), 6.0, 13.0)) * self.cond["exit_speed_factor"]
        self.v = self.v_exit * self.hf / self.h
        L_bar = slab.length_m * slab.thickness_m * 1000.0 / TRANSFER_BAR_MM
        self.finish_s = L_bar * TRANSFER_BAR_MM / (self.hf * self.v_exit) + 4.0
        self.T_rough_out = slab.mean_c - 175.0 - 0.5 * max(0.0, slab.mean_c - slab.surface_c)
        self.state, self.state_t = "roughing", self.ctx.now()
        self.material_ids["hsm1"] = {"heat_id": slab.heat_id, "slab_id": slab.slab_id}
        self.event("hsm1", "bar_entry", {"slab_id": slab.slab_id, "product_thickness_mm": self.hf,
                                         "product_width_mm": slab.width_m * 1000.0})

    # ---------------------------------------------------------------------------------
    def _idle_values(self) -> None:
        tr = self.true
        tr["rougher_force_mn"] = 0.02
        tr["transfer_bar_temp_c"] = 300.0   # below pyrometer range when no material
        for i in range(N_STANDS):
            f = f"f{i+1}"
            tr[f"roll_force_mn_{f}"] = 0.02
            tr[f"motor_torque_knm_{f}"] = 2.0
            tr[f"motor_current_a_{f}"] = 45.0
            tr[f"roll_speed_mps_{f}"] = self.speed_ramp[i].value
            tr[f"strip_temp_c_after_{f}"] = 300.0
        for j in range(N_LOOPERS):
            tr[f"looper_tension_kn_{j+1}"] = 0.0
            self.sp[f"looper_tension_kn_{j+1}"] = 0.0
        tr["finish_temp_c"] = 300.0
        tr["coil_temp_c"] = 300.0
        tr["flatness_iu"] = None
        tr["exit_thickness_mm"] = None
        tr["exit_width_mm"] = None

    def step(self, dt: float) -> None:
        t = self.ctx.now()
        el = t - self.state_t
        tr = self.true
        cw = self.ctx.ambient["cw_supply_c"]
        F = np.zeros(N_STANDS)
        P = np.zeros(N_STANDS)
        v_now = np.array([r.value for r in self.speed_ramp])

        if self.state == "idle":
            self._idle_values()
            for r in self.speed_ramp:
                r.update(1.5, dt)
        elif self.state == "roughing":
            # 5 passes, ~16 s each, force pulses while the bar is in the roll gap
            n_pass = int(el // 18.0)
            in_gap = (el % 18.0) < 10.0
            frac = min(el / 90.0, 1.0)
            T_bar = self.bar.mean_c - 175.0 * frac
            sig = flow_stress_mpa(T_bar, 5.0, grade(self.bar.grade)["flow_k"])
            tr["rougher_force_mn"] = (1.15 * sig * self.bar.width_m * math.sqrt(0.55 * 0.04) * 1.1) if in_gap and n_pass < 5 else 0.05
            tr["transfer_bar_temp_c"] = 300.0
            if el >= 90.0:
                self.state, self.state_t = "transfer", t
        elif self.state == "transfer":
            tr["rougher_force_mn"] = 0.02
            tr["transfer_bar_temp_c"] = self.T_rough_out
            for i, r in enumerate(self.speed_ramp):
                r.update(self.v[i] * 0.6, dt)   # threading speed
            if el >= 25.0:
                self.state, self.state_t = "finishing", t
                self.tension_tr[:] = 1.0
        elif self.state == "finishing":
            frac = min(el / self.finish_s, 1.0)
            for i, r in enumerate(self.speed_ramp):
                r.update(self.v[i] * (1.0 + 0.04 * frac), dt)   # zoom (speed-up) through the coil
            v_now = np.array([r.value for r in self.speed_ramp])
            T_entry = self.T_rough_out - 30.0 * frac              # tail waits longer -> colder
            g = grade(self.bar.grade)
            T = T_entry
            h_prev = TRANSFER_BAR_MM
            temps = np.zeros(N_STANDS)
            isc = self.isc_pid.out * self.cond["isc_capacity"]
            for i in range(N_STANDS):
                h_i = self.h[i]
                hm = 0.5 * (h_prev + h_i) / 1000.0
                t_is = INTERSTAND_M / max(v_now[i], 0.3)
                dT_rad = 2 * 0.8 * SIGMA * ((T + K0) ** 4 - (40 + K0) ** 4) / (7800 * 650 * hm) * t_is
                dh = (h_prev - h_i) / 1000.0
                ld = math.sqrt(ROLL_R[i] * dh)
                eps_rate = v_now[i] / ld * math.log(h_prev / h_i)
                sig = flow_stress_mpa(T, eps_rate, g["flow_k"]) * (1.0 + 0.08 * self.cond[f"f{i+1}.roll_wear"])
                dT_def = 0.9 * sig * 1e6 * math.log(h_prev / h_i) / (7800 * 650)
                dT_contact = 21.0 * (3.0 / max(h_i, 1.0)) ** 0.3
                dT_isc = (0.2 * isc) if 1 <= i <= 4 else 0.0
                T = T - dT_rad - dT_contact + dT_def - dT_isc
                temps[i] = T
                Qp = 0.8 + 0.25 * ld / hm
                F[i] = 1.15 * sig * 1e6 * self.bar.width_m * ld * Qp / 1e6     # MN
                torque = F[i] * 1e6 * ld * 0.95                                  # Nm (two rolls, lever arm ~0.48·ld)
                P[i] = torque * v_now[i] / ROLL_R[i]
                tr[f"roll_force_mn_f{i+1}"] = F[i]
                tr[f"motor_torque_knm_f{i+1}"] = torque / 1e3 / 8.0              # at motor shaft (gear 8:1)
                tr[f"motor_current_a_f{i+1}"] = 45.0 + P[i] / (math.sqrt(3) * 3300 * 0.92)
                tr[f"strip_temp_c_after_f{i+1}"] = T
                tr[f"roll_gap_mm_f{i+1}"] = h_i - F[i] / 5.0                     # gap set below exit gauge by mill stretch
                h_prev = h_i
            fdt = temps[-1]
            self.isc_pid.update(self.cond["fdt_sp_c"], fdt, dt)
            # run-out table
            # feed-forward from the measured finishing temperature + PI trim on coiling temperature
            k_rot = 1.05 * N_BANKS * BANK_MAX_LMIN / 100.0 / (self.hf * v_now[-1])   # K per % demand
            ff = (fdt - 45.0 - self.cond["coil_temp_sp_c"]) / k_rot
            trim = self.rot_pid.update(self.cond["coil_temp_sp_c"], getattr(self, "_ct", self.cond["coil_temp_sp_c"]), dt) - 50.0
            demand = min(max(ff + trim, 0.0), 100.0)
            total = self.rot_flow.update(demand / 100.0 * N_BANKS * BANK_MAX_LMIN, dt)
            flows = []
            remaining = total
            eff_total = 0.0
            for b in range(N_BANKS):
                fb = min(BANK_MAX_LMIN, max(remaining, 0.0))
                remaining -= fb
                flows.append(fb)
                eff_total += fb * self.cond[f"rot.bank{b+1}.capacity"]
                tr[f"rot_water_flow_lmin_bank{b+1}"] = fb
            dT_rot = 1.05 * eff_total / (self.hf * v_now[-1]) * 10.0 / 10.0
            ct = fdt - 45.0 - dT_rot
            self._ct = ct
            tr["finish_temp_c"] = fdt
            tr["coil_temp_c"] = ct
            tr["transfer_bar_temp_c"] = T_entry + 5.0
            tr["exit_thickness_mm"] = self.hf * (1.0 + 0.003 * (880.0 - fdt) / 50.0)
            tr["exit_width_mm"] = self.bar.width_m * 1000.0 + 4.0
            tr["flatness_iu"] = 4.0 + abs(float(self.rng.normal(0, 2.0)))
            self.sp["finish_temp_c"] = self.cond["fdt_sp_c"]
            self.sp["coil_temp_c"] = self.cond["coil_temp_sp_c"]
            self.sp["exit_thickness_mm"] = self.hf
            self.sp["exit_width_mm"] = self.bar.width_m * 1000.0
            for j in range(N_LOOPERS):
                sp_t = 6.0 * self.bar.width_m * math.sqrt(self.h[j])
                self.tension_tr[j] *= math.exp(-dt / 3.0)
                tr[f"looper_tension_kn_{j+1}"] = sp_t * (1.0 + 0.6 * self.tension_tr[j])
                self.sp[f"looper_tension_kn_{j+1}"] = sp_t
            if el >= self.finish_s:
                self._finish_coil()
        if self.state != "finishing":
            for b in range(N_BANKS):
                tr[f"rot_water_flow_lmin_bank{b+1}"] = 0.0
            self.sp.pop("finish_temp_c", None)
            self.sp.pop("coil_temp_c", None)
            self.sp.pop("exit_thickness_mm", None)
            self.sp.pop("exit_width_mm", None)
        for i in range(N_STANDS):
            tr[f"roll_speed_mps_f{i+1}"] = v_now[i]
            if self.state != "finishing":
                tr[f"roll_gap_mm_f{i+1}"] = (self.h[i] if self.bar is not None and self.state == "transfer" else 20.0)

        # equipment condition (always)
        for i in range(N_STANDS):
            wear = self.cond[f"f{i+1}.bearing_wear"]
            heat_in = (0.8 + 2.5 * P[i] / 8e6) * (1.0 + 2.5 * wear)
            target = cw + 12.0 + 9.0 * heat_in
            self.T_bearing[i] += (target - self.T_bearing[i]) * dt / 1800.0
            tr[f"bearing_temp_c_f{i+1}"] = self.T_bearing[i]
            rolling = 1.0 if self.state == "finishing" else 0.0
            tr[f"stand_vibration_mms_f{i+1}"] = (0.8 + 0.12 * v_now[i] + rolling * 0.25 * F[i] / 10.0) * (1.0 + 3.0 * wear ** 1.5)
            if rolling:
                self.hours_run[i] += dt / 3600.0
        tr["isc_water_pct"] = self.isc_pid.out if self.state == "finishing" else 0.0
        tr["hydraulic_pressure_bar"] = self.hyd.update(285.0 - 0.9 * F.sum() / N_STANDS, dt)
        self._P = P

    def _finish_coil(self) -> None:
        s = self.bar
        self.coils += 1
        coil = Coil(f"C{self.coils:05d}", s.slab_id, s.heat_id, s.grade, self.hf, s.width_m * 1000.0, s.mass_t * 0.985)
        self.rolled_t += s.mass_t
        self.event("hsm1", "coil_complete", {"coil_id": coil.coil_id, "slab_id": s.slab_id, "grade": s.grade,
                                             "thickness_mm": coil.thickness_mm, "width_mm": coil.width_mm,
                                             "weight_t": coil.weight_t},
                   {"heat_id": s.heat_id, "slab_id": s.slab_id, "coil_id": coil.coil_id})
        self.on_coil(coil)
        self.bar = None
        self.state, self.state_t = "idle", self.ctx.now()
        self.material_ids["hsm1"] = {}

    def heat_to_cooling_water_mw(self) -> float:
        return 1.5 + float(self._P.sum()) / 1e6 * 0.05

    def electrical_load_mw(self) -> float:
        return 2.5 + float(self._P.sum()) / 1e6 / 0.94

    def maintenance(self, target: str) -> str:
        for i in range(N_STANDS):
            if target == f"f{i+1}.bearing":
                self.cond[f"f{i+1}.bearing_wear"] = 0.0
                self.T_bearing[i] = self.ctx.ambient["cw_supply_c"] + 15.0
                return f"F{i+1} bearing replaced"
            if target == f"f{i+1}.rolls":
                self.cond[f"f{i+1}.roll_wear"] = 0.0
                return f"F{i+1} work rolls changed"
        for b in range(N_BANKS):
            if target == f"rot.bank{b+1}":
                self.cond[f"rot.bank{b+1}.capacity"] = 1.0
                return f"ROT bank {b+1} headers cleaned"
        return super().maintenance(target)
