"""M4 — Single-strand slab caster.

Model (docs/PHYSICS.md §1, §3–5):
  * Tundish mass and heat balance; ladle slide gate PID holds tundish weight.
  * Mould level: integrating balance of stopper inflow vs strand outflow, PID moves the stopper.
  * Strand thermal model: Lagrangian slices that travel with the strand. Each slice carries a
    half-thickness enthalpy profile (solidification with latent heat). Boundary conditions: mould heat
    flux (Savage–Pritchard), spray zones (heat-transfer coefficient from water flux), then radiation.
  * Mould heat removal per face → cooling-water ΔT; mould thermocouple grid from local heat flux.
  * Spray zones: flow setpoint from a table vs casting speed; flow PID → valve; nozzle capacity sets the
    flow a given valve opening can pass (and the header pressure needed).
  * Sequence: ladle open → tundish fill → start → casting → ladle change → … → end of cast. Slabs are
    torch-cut to length.
"""

from __future__ import annotations

import math
from typing import Any, Callable

import numpy as np

from ..core.rng import OUNoise
from ..core.steel import CP_LIQ, K0, RHO, SIGMA, Enthalpy, grade
from ..core.unit import PlantContext, Unit
from ..instrumentation.control import PID, FirstOrder, RampLimiter, Valve
from ..plant.material import SLAB_NODES, Ladle, Slab

WIDTH = 1.25
THICK = 0.20
HALF = THICK / 2
N_NODES = 11
MOULD_LEN = 0.80                 # effective (meniscus to mould exit)
TORCH_M = 28.0
SLICE_DX = 0.5
ZONES = [(0.8, 1.9), (1.9, 3.5), (3.5, 6.0), (6.0, 9.0), (9.0, 13.0), (13.0, 17.0), (17.0, 21.0), (21.0, 25.0)]
SPRAY_BASE_LMIN = np.array([380.0, 520.0, 470.0, 380.0, 300.0, 230.0, 180.0, 140.0])   # at 1.0 m/min
SPRAY_MAX_LMIN = SPRAY_BASE_LMIN * 1.9
FACES = ("fixed", "loose", "left", "right")
FACE_FLOW_M3H = {"fixed": 170.0, "loose": 170.0, "left": 22.0, "right": 22.0}
TC_ROWS_MM = (120.0, 250.0, 450.0)        # below mould top (meniscus ~100 mm)
TC_COLS = {"fixed": 6, "loose": 6, "left": 2, "right": 2}
R_TC = 5.0e-5                             # copper + contact: K per W/m²
STEEL_DENSITY_T_M3 = 7.8


class Caster(Unit):
    name = "caster"

    def __init__(self, ctx: PlantContext, cfg: dict[str, Any] | None = None,
                 next_ladle: Callable[[], Ladle | None] | None = None,
                 on_ladle_empty: Callable[[Ladle], None] | None = None,
                 on_slab: Callable[[Slab], None] | None = None,
                 grade_name: str = "SAE1008"):
        super().__init__(ctx, cfg)
        self.next_ladle = next_ladle or (lambda: None)
        self.on_ladle_empty = on_ladle_empty or (lambda l: None)
        self.on_slab = on_slab or (lambda s: None)
        self.next_ladle_coming: Callable[[], bool] | None = None
        self.slab_len = float(self.cfg.get("slab_length_m", 10.0))
        self.tundish_t = 0.0
        self.set_grade(grade_name)

        self.state = "waiting"
        self.state_t = 0.0
        self.ladle: Ladle | None = None
        self.turret_until = 0.0
        self.tundish_T = 1540.0
        self.level = 0.0               # mm, + = above setpoint reference
        self.speed = RampLimiter(rate=0.25 / 60.0, value=0.0)   # m/min per s
        self.stopper_pid = PID(kp=2.0, ki=0.25, out_min=0, out_max=100, out0=0)
        self.gate_pid = PID(kp=0.9, ki=0.01, out_min=0, out_max=100, out0=0)
        self.stopper = Valve(stroke_time=4.0, deadband=0.05, pos=0.0)
        self.spray_pid = [PID(kp=0.05, ki=0.15, out_min=0, out_max=100, out0=40) for _ in ZONES]
        self.spray_valve = [Valve(stroke_time=6.0, deadband=0.2, pos=40.0) for _ in ZONES]
        self.level_noise = OUNoise(ctx.rng.get("caster.level"), sigma=0.9, tau=1.2)
        self.flux_noise = OUNoise(ctx.rng.get("caster.flux"), sigma=0.025, tau=15.0)
        self.tc_pattern = {f: 1.0 + 0.035 * ctx.rng.get(f"caster.tcpat.{f}").standard_normal((3, TC_COLS[f])) for f in FACES}
        self.z = np.zeros(0)                       # slice positions [m]
        self.H = np.zeros((0, N_NODES))            # slice enthalpy profiles [J/kg]
        self.tags: list[str] = []                  # heat id per slice
        self.heat_grades: dict[str, str] = {}
        self.cast_len_since_cut = 0.0
        self.slab_count = 0
        self.cast_t = 0.0
        self._strand_acc = 0.0
        self._last_slice_z = 0.0
        self.q_mould_w = 0.0
        self._surf_cache = np.zeros(len(ZONES))
        self._met_len = 0.0
        self._shell_exit = 0.0
        self.cond.update({
            "casting_speed_sp_mpm": float(self.cfg.get("casting_speed_mpm", 1.0)),
            "mould_level_sp_mm": 0.0,
            "tundish_weight_sp_t": 28.0,
            "sen_clogging": 0.0,
            "mould_flux_factor": 1.0,
            "mould_lubrication": 1.0,
            "spray_intensity": 1.0,
            "turret_time_s": 90.0,
        })
        for i in range(len(ZONES)):
            self.cond[f"spray_zone{i+1}.nozzle_capacity"] = 1.0
            self.cond[f"spray_zone{i+1}.flow_trim"] = 1.0
        for f in FACES:
            self.cond[f"mould_water.{f}.flow_factor"] = 1.0
        self._register()

    def set_grade(self, name: str) -> None:
        """Grade of the steel being poured. `liquidus` is that of the steel in the tundish: it takes the
        grade's value at once only when the tundish is empty, otherwise it follows the mixing in `step`.
        The strand thermal model keeps one reference solidification range so a grade change in sequence
        does not re-interpret the strand's enthalpy."""
        self.grade_name = name
        if self.tundish_t <= 0.5:
            self.liquidus = grade(name)["liquidus"]
        if not hasattr(self, "enth"):
            self.enth = Enthalpy(1480.0, 1520.0)

    # ---------------------------------------------------------------------------------
    def _register(self) -> None:
        eq = "strand1"
        self.register(eq, "tundish_weight_t", "t", "weight", 2, has_sp=True)
        self.register(eq, "tundish_temp_c", "degC", "tc_furnace", 2, sigma=1.0, tau=8.0)
        self.register(eq, "superheat_c", "degC", "exact", 2, resolution=0.1)
        self.register(eq, "ladle_gate_pct", "%", "position", 1, resolution=0.1)
        self.register(eq, "ladle_weight_t", "t", "weight", 2, sigma=0.15)
        self.register(eq, "stopper_position_pct", "%", "position", 1, resolution=0.01)
        self.register(eq, "stopper_argon_nlmin", "NL/min", "flow", 2)
        self.register(eq, "mould_level_mm", "mm", "level", 0.5, has_sp=True)
        self.register(eq, "casting_speed_mpm", "m/min", "speed", 1, has_sp=True)
        for f in FACES:
            self.register(eq, f"mould_water_flow_m3h_{f}", "m3/h", "flow", 1)
            self.register(eq, f"mould_water_dt_c_{f}", "degC", "tc_water", 1, tau=3.0, sigma=0.03)
        self.register(eq, "mould_water_in_c", "degC", "tc_water", 2)
        for f in FACES:
            for r in range(3):
                for c in range(TC_COLS[f]):
                    self.register(eq, f"mould_tc_{f}_{r+1}_{c+1}_c", "degC", "tc_mould", 1)
        self.register(eq, "osc_freq_hz", "Hz", "speed", 1)
        self.register(eq, "osc_stroke_mm", "mm", "position", 1, resolution=0.01, sigma=0.02)
        self.register(eq, "mould_friction_kn", "kN", "force", 1, hi=500, sigma_pct=3.0)
        for i in range(len(ZONES)):
            self.register(eq, f"spray_flow_lmin_z{i+1}", "L/min", "flow", 2, has_sp=True)
            self.register(eq, f"spray_valve_pct_z{i+1}", "%", "position", 2, resolution=0.1)
            self.register(eq, f"spray_pressure_bar_z{i+1}", "bar", "pressure", 2)
        for i in range(2, len(ZONES)):
            self.register(eq, f"strand_surface_temp_c_z{i+1}", "degC", "pyrometer", 2)
        self.register(eq, "strand_surface_temp_c_unbending", "degC", "pyrometer", 2)
        self.register(eq, "shell_thickness_mm_exit", "mm", "exact", 5, resolution=0.1)
        self.register(eq, "metallurgical_length_m", "m", "exact", 5, resolution=0.01)
        for n in range(1, 5):
            self.register(eq, f"withdrawal_torque_knm_{n}", "kNm", "electrical", 2)
        self.register(eq, "cast_length_m", "m", "counter", 5)

    # ---------------------------------------------------------------------------------
    @property
    def casting(self) -> bool:
        return self.state in ("starting", "casting")

    def ladle_remaining_t(self) -> float:
        return self.ladle.heat.mass_t if (self.ladle and self.ladle.heat) else 0.0

    def throughput_tpm(self, v_mpm: float | None = None) -> float:
        v = self.speed.value if v_mpm is None else v_mpm
        return WIDTH * THICK * v * STEEL_DENSITY_T_M3

    def warm_start(self, ladle: Ladle, tundish_t: float = 28.0) -> None:
        """Begin mid-sequence: tundish full, strand at steady state."""
        self.ladle = ladle
        ladle.location = "casting"
        self.set_grade(ladle.heat.grade)
        self.heat_grades[ladle.heat.heat_id] = ladle.heat.grade
        self.tundish_t = tundish_t
        self.tundish_T = ladle.heat.temp_c - 20.0
        v = self.cond["casting_speed_sp_mpm"]
        self.speed.value = v
        self.stopper.pos = 55.0
        self.stopper_pid.reset(55.0)
        self.gate_pid.reset(50.0)
        self.state, self.state_t = "casting", self.ctx.now()
        # fill strand with slices, then relax the thermal field
        self.z = np.arange(0.0, TORCH_M, SLICE_DX)[::-1].copy()
        self.H = np.full((len(self.z), N_NODES), float(self.enth.H(self.enth.Tl + max(self.tundish_T - self.liquidus, -5.0))))
        self.tags = [ladle.heat.heat_id] * len(self.z)
        self._last_slice_z = 0.0
        t_res = self.z / (v / 60.0)
        for _ in range(int(TORCH_M / (v / 60.0) / 2.0) + 10):
            self._strand_update(2.0, v, advect=False, t_res=t_res)
        self.material_ids["strand1"] = {"heat_id": ladle.heat.heat_id, "ladle_id": ladle.ladle_id}

    # ---------------------------------------------------------------------------------
    def _spray_targets(self, v: float) -> np.ndarray:
        trims = np.array([self.cond[f"spray_zone{i+1}.flow_trim"] for i in range(len(ZONES))])
        return SPRAY_BASE_LMIN * max(v, 0.3) ** 0.9 * self.cond["spray_intensity"] * trims

    def _boundary_flux(self, z: np.ndarray, Ts: np.ndarray, v: float, t_res: np.ndarray | None,
                       spray_flow: np.ndarray) -> np.ndarray:
        q = np.zeros_like(Ts)
        in_mould = z < MOULD_LEN
        if t_res is None:
            t_res = z / max(v / 60.0, 1e-3)
        qm = (2.68 - 0.335 * np.sqrt(np.maximum(t_res, 0.0))) * 1e6 * self.cond["mould_flux_factor"]
        q[in_mould] = -np.maximum(qm[in_mould], 0.5e6)
        rad = 0.8 * SIGMA * ((Ts + K0) ** 4 - (40.0 + K0) ** 4)
        q[~in_mould] = -rad[~in_mould] - 15.0 * (Ts[~in_mould] - 40.0)
        for i, (z0, z1) in enumerate(ZONES):
            m = (z >= z0) & (z < z1)
            if not m.any():
                continue
            W = spray_flow[i] / 60.0 / (2 * WIDTH * (z1 - z0))     # L/m²s per broad face
            h = 70.0 + 200.0 * W ** 0.6
            q[m] = -h * (Ts[m] - 30.0) - rad[m]
        return q

    def _strand_update(self, h: float, v: float, advect: bool = True, t_res: np.ndarray | None = None,
                       spray_flow: np.ndarray | None = None) -> None:
        if len(self.z) == 0:
            return
        if spray_flow is None:
            spray_flow = self._spray_targets(v)
        T = self.enth.T(self.H)
        fl = self.enth.liquid_fraction(self.H)
        k = 30.0 + 60.0 * fl                                   # enhanced conductivity in liquid core
        q = self._boundary_flux(self.z, T[:, -1], v, t_res, spray_flow)
        dx = HALF / (N_NODES - 1)
        n_sub = max(1, int(math.ceil(h / 1.0)))
        hh = h / n_sub
        for _ in range(n_sub):
            T = self.enth.T(self.H)
            kf = 0.5 * (k[:, 1:] + k[:, :-1])
            flux = kf * (T[:, 1:] - T[:, :-1]) / dx              # W/m² from node i+1 into node i
            dH = np.zeros_like(self.H)
            dH[:, :-1] += flux
            dH[:, 1:] -= flux
            vol = np.full(N_NODES, dx)
            vol[0] = vol[-1] = dx / 2
            dH[:, -1] += q
            rho = np.where(fl > 0.5, 7200.0, RHO)
            self.H = self.H + hh * dH / (rho * vol)
        if advect:
            self.z = self.z + v / 60.0 * h

    def _shell_mm(self, Hrow: np.ndarray) -> float:
        """Distance from the surface to where the liquid fraction reaches 0.3 (linear interpolation)."""
        fl = self.enth.liquid_fraction(Hrow)[::-1]          # surface first
        dx = HALF / (N_NODES - 1)
        for i in range(len(fl)):
            if fl[i] >= 0.3:
                if i == 0:
                    return 0.0
                frac = (0.3 - fl[i - 1]) / max(fl[i] - fl[i - 1], 1e-9)
                return (i - 1 + frac) * dx * 1000.0
        return HALF * 1000.0

    # ---------------------------------------------------------------------------------
    def step(self, dt: float) -> None:
        t = self.ctx.now()
        tr = self.true
        amb = self.ctx.ambient
        v_sp = self.cond["casting_speed_sp_mpm"]

        # ---- sequence ----------------------------------------------------------------------
        inflow_tps = 0.0
        if self.state == "waiting":
            self.speed.update(0.0, dt)
            if self.ladle is None and t >= self.turret_until:
                lad = self.next_ladle()
                if lad is not None:
                    self._open_ladle(lad)
            if self.ladle is not None:
                inflow_tps = self._ladle_flow(dt, fill=True)
                if self.tundish_t >= 18.0:
                    self.state, self.state_t = "starting", t
                    self.cast_t = 0.0
                    self.stopper.pos = 45.0
                    self.stopper_pid.reset(45.0)
                    self.level = -15.0
                    self.event("strand1", "cast_start", {"grade": self.grade_name, "tundish_weight_t": self.tundish_t})
        elif self.casting:
            # operator practice: slow down if the tundish runs low or no next ladle is coming
            v_target = v_sp
            if self.next_ladle_coming is not None and self.ladle is not None:
                remaining_min = self.ladle_remaining_t() / max(self.throughput_tpm(v_sp), 0.5)
                if remaining_min < 10.0 and not self.next_ladle_coming():
                    v_target = max(0.6, 0.75 * v_sp)          # stretch the sequence until the next heat arrives
            if self.tundish_t < 15.0:
                v_target = max(0.55, v_sp * (self.tundish_t / 15.0))
            if self.state == "starting":
                v_target = min(v_target, 0.35 + (t - self.state_t) / 240.0 * v_sp)
                if t - self.state_t > 240.0:
                    self.state = "casting"
            self.speed.update(v_target, dt)
            if self.ladle is not None:
                inflow_tps = self._ladle_flow(dt)
                if self.ladle.heat.mass_t <= 0.3:
                    self._close_ladle()
            elif t >= self.turret_until:
                lad = self.next_ladle()
                if lad is not None:
                    self._open_ladle(lad)
            if self.tundish_t < 5.0:
                self._end_cast()
        elif self.state == "tail_out":
            self.speed.update(0.8, dt)
            if len(self.z) == 0:
                self.state, self.state_t = "waiting", t
                self.speed.value = 0.0

        v = self.speed.value
        outflow_tps = self.throughput_tpm(v) / 60.0 if self.casting else 0.0

        # ---- tundish -----------------------------------------------------------------------
        prev = self.tundish_t
        self.tundish_t = max(0.0, self.tundish_t + (inflow_tps - outflow_tps) * dt)
        if self.tundish_t > 0.5:
            T_in = self.ladle.heat.temp_c if (self.ladle and self.ladle.heat) else self.tundish_T
            mix = inflow_tps * dt / max(self.tundish_t, 1.0)
            loss = 0.35e6 * dt / (max(self.tundish_t, 1.0) * 1000.0 * CP_LIQ)
            self.tundish_T += mix * (T_in - self.tundish_T) - loss
            self.liquidus += mix * (grade(self.grade_name)["liquidus"] - self.liquidus)
        self.cast_t += dt if self.casting else 0.0

        # ---- mould level ----------------------------------------------------------------------
        if self.casting:
            head = math.sqrt(max(self.tundish_t, 1.0) / 28.0)
            q_max = 0.0078 * (1.0 - 0.65 * self.cond["sen_clogging"])
            stopper_cmd = self.stopper_pid.update(self.cond["mould_level_sp_mm"], self.level, dt)
            pos = self.stopper.update(stopper_cmd, dt)
            q_in = q_max * head * pos / 100.0
            q_out = WIDTH * THICK * v / 60.0
            self.level += (q_in - q_out) / (WIDTH * THICK) * 1000.0 * dt
            self.level = min(max(self.level, -60.0), 40.0)
        else:
            self.stopper.update(0.0, dt)
            self.stopper_pid.reset(0.0)
        level_meas_true = self.level + (self.level_noise.step(dt) if self.casting else 0.0)

        # ---- spray system -----------------------------------------------------------------------
        targets = self._spray_targets(v) if (self.casting or self.state == "tail_out") else np.zeros(len(ZONES))
        flows = np.zeros(len(ZONES))
        pressures = np.zeros(len(ZONES))
        for i in range(len(ZONES)):
            cap = self.cond[f"spray_zone{i+1}.nozzle_capacity"]
            cur = SPRAY_MAX_LMIN[i] * cap * self.spray_valve[i].flow_fraction()
            cmd = self.spray_pid[i].update(targets[i], cur, dt)
            self.spray_valve[i].update(cmd, dt)
            flows[i] = SPRAY_MAX_LMIN[i] * cap * self.spray_valve[i].flow_fraction()
            pressures[i] = 1.0 + 9.0 * (flows[i] / (SPRAY_MAX_LMIN[i] * max(cap, 0.05))) ** 2 * (1.0 / max(cap, 0.05)) ** 0.5
        self._spray_flows = flows

        # ---- strand thermal (sub-sampled at 1 s) -------------------------------------------------
        self._strand_acc += dt
        if self._strand_acc >= 1.0 - 1e-9:
            h = self._strand_acc
            self._strand_acc = 0.0
            moving = self.casting or self.state == "tail_out"
            if moving:
                self._strand_update(h, v, advect=True, spray_flow=flows)
                if self.casting:
                    self._last_slice_z += v / 60.0 * h
                    if self._last_slice_z >= SLICE_DX or len(self.z) == 0:
                        self._last_slice_z = 0.0
                        H0 = float(self.enth.H(self.enth.Tl + max(self.tundish_T - self.liquidus, -5.0)))
                        self.z = np.append(self.z, 0.0)
                        self.H = np.vstack([self.H, np.full((1, N_NODES), H0)]) if len(self.H) else np.full((1, N_NODES), H0)
                        self.tags.append(self.ladle.heat.heat_id if (self.ladle and self.ladle.heat) else (self.tags[-1] if self.tags else "?"))
                self.cast_len_since_cut += v / 60.0 * h
                if self.cast_len_since_cut >= self.slab_len and len(self.z):
                    self._cut()
                keep = self.z <= TORCH_M + SLICE_DX
                if not keep.all():
                    self.z = self.z[keep]
                    self.H = self.H[keep]
                    self.tags = [tg for tg, k_ in zip(self.tags, keep) if k_]
            self._update_strand_outputs(v)

        # ---- mould heat removal & thermocouples ----------------------------------------------------
        t_in = amb["cw_supply_c"] + 3.0
        flux_mean = (2.68 - 0.335 * math.sqrt(MOULD_LEN / max(v / 60.0, 1e-3)) * 0.67) * 1e6 if self.casting else 0.0
        flux_mean = max(flux_mean, 0.0) * self.cond["mould_flux_factor"] * (1.0 + self.flux_noise.step(dt))
        self.q_mould_w = flux_mean * 2 * (WIDTH + THICK) * MOULD_LEN
        for f in FACES:
            flow = FACE_FLOW_M3H[f] * self.cond[f"mould_water.{f}.flow_factor"]
            span = WIDTH if f in ("fixed", "loose") else THICK * 1.1
            Q = flux_mean * span * MOULD_LEN
            dT_w = Q / (flow / 3600.0 * 1000.0 * 4180.0) if flow > 0 else 0.0
            tr[f"mould_water_flow_m3h_{f}"] = flow
            tr[f"mould_water_dt_c_{f}"] = dT_w
            tw = t_in + 0.5 * dT_w
            for r, row_mm in enumerate(TC_ROWS_MM):
                t_m = max(row_mm - 100.0, 5.0) / 1000.0 / max(v / 60.0, 1e-3)
                q_loc = (2.68 - 0.335 * math.sqrt(t_m)) * 1e6 * self.cond["mould_flux_factor"] if self.casting else 0.0
                if r == 0:
                    q_loc *= 1.0 + 0.02 * level_meas_true
                for c in range(TC_COLS[f]):
                    tr[f"mould_tc_{f}_{r+1}_{c+1}_c"] = tw + R_TC * q_loc * self.tc_pattern[f][r, c] * (1.0 + self.flux_noise.x)
        tr["mould_water_in_c"] = t_in

        # ---- telemetry values -----------------------------------------------------------------------
        tr["tundish_weight_t"] = self.tundish_t
        self.sp["tundish_weight_t"] = self.cond["tundish_weight_sp_t"]
        tr["tundish_temp_c"] = self.tundish_T if self.tundish_t > 0.5 else None
        tr["superheat_c"] = (self.tundish_T - self.liquidus) if self.tundish_t > 0.5 else None
        tr["ladle_gate_pct"] = self.gate_pid.out if self.ladle is not None else 0.0
        tr["ladle_weight_t"] = self.ladle_remaining_t() if self.ladle is not None else 0.0   # steel in ladle (load cells, tare removed)
        tr["stopper_position_pct"] = self.stopper.pos
        tr["stopper_argon_nlmin"] = 8.0 if self.casting else 0.0
        tr["mould_level_mm"] = level_meas_true if self.casting else None
        self.sp["mould_level_mm"] = self.cond["mould_level_sp_mm"]
        tr["casting_speed_mpm"] = v
        self.sp["casting_speed_mpm"] = v_sp
        tr["osc_freq_hz"] = (40.0 + 110.0 * v) / 60.0 if v > 0.05 else 0.0
        tr["osc_stroke_mm"] = 6.0 if v > 0.05 else 0.0
        tr["mould_friction_kn"] = ((8.0 + 6.0 * v) / max(self.cond["mould_lubrication"], 0.2)) if v > 0.05 else 0.0
        for i in range(len(ZONES)):
            tr[f"spray_flow_lmin_z{i+1}"] = flows[i]
            self.sp[f"spray_flow_lmin_z{i+1}"] = targets[i]
            tr[f"spray_valve_pct_z{i+1}"] = self.spray_valve[i].pos
            tr[f"spray_pressure_bar_z{i+1}"] = pressures[i] if flows[i] > 1 else 0.3
        tr["cast_length_m"] = self.cast_len_since_cut

    def _update_strand_outputs(self, v: float) -> None:
        tr = self.true
        if len(self.z) < 2:
            for i in range(2, len(ZONES)):
                tr[f"strand_surface_temp_c_z{i+1}"] = 400.0
            tr["strand_surface_temp_c_unbending"] = 400.0
            tr["shell_thickness_mm_exit"] = None
            tr["metallurgical_length_m"] = None
            for n in range(1, 5):
                tr[f"withdrawal_torque_knm_{n}"] = 3.0
            return
        order = np.argsort(self.z)
        z = self.z[order]
        T = self.enth.T(self.H[order])
        surf = T[:, -1]
        for i in range(2, len(ZONES)):
            zc = 0.5 * (ZONES[i][0] + ZONES[i][1])
            tr[f"strand_surface_temp_c_z{i+1}"] = float(np.interp(zc, z, surf)) if z[-1] >= zc else 400.0
        tr["strand_surface_temp_c_unbending"] = float(np.interp(26.0, z, surf)) if z[-1] >= 26.0 else 400.0
        j = int(np.argmin(np.abs(z - MOULD_LEN)))
        tr["shell_thickness_mm_exit"] = self._shell_mm(self.H[order][j]) if self.casting and abs(z[j] - MOULD_LEN) < SLICE_DX else None
        fl_c = self.enth.liquid_fraction(self.H[order][:, 0])
        liquid = np.where(fl_c > 0.01)[0]
        met = float(z[liquid[-1]]) if len(liquid) else 0.0
        self._met_len = met
        tr["metallurgical_length_m"] = met if self.casting else None
        for n in range(1, 5):
            z0, z1 = (n - 1) * 7.0, n * 7.0
            seg = (z >= z0) & (z < z1)
            liq = float(np.mean(self.enth.liquid_fraction(self.H[order][seg]))) if seg.any() else 0.0
            tr[f"withdrawal_torque_knm_{n}"] = 18.0 + 14.0 * v + 60.0 * liq

    # ---- sequence helpers ------------------------------------------------------------------------
    def _ladle_flow(self, dt: float, fill: bool = False) -> float:
        lad = self.ladle
        if lad is None or lad.heat is None:
            return 0.0
        sp = 24.0 if fill else self.cond["tundish_weight_sp_t"]
        out = self.gate_pid.update(sp, self.tundish_t, dt)
        if fill:
            out = 100.0 if self.tundish_t < sp else 0.0
        flow_tps = 0.13 * out / 100.0 * (0.6 + 0.4 * math.sqrt(max(lad.heat.mass_t, 1.0) / 100.0))
        flow_tps = min(flow_tps, lad.heat.mass_t / dt)
        lad.heat.mass_t -= flow_tps * dt
        return flow_tps

    def _open_ladle(self, lad: Ladle) -> None:
        self.ladle = lad
        lad.location = "casting"
        self.set_grade(lad.heat.grade)          # grade change in sequence: liquidus follows as the heats mix
        self.heat_grades[lad.heat.heat_id] = lad.heat.grade
        self.material_ids["strand1"] = {"heat_id": lad.heat.heat_id, "ladle_id": lad.ladle_id}
        self.event("strand1", "ladle_open", {"ladle_id": lad.ladle_id, "heat_id": lad.heat.heat_id,
                                             "steel_t": lad.heat.mass_t, "grade": lad.heat.grade})

    def _close_ladle(self) -> None:
        lad = self.ladle
        self.event("strand1", "ladle_close", {"ladle_id": lad.ladle_id, "heat_id": lad.heat.heat_id})
        self.ladle = None
        self.gate_pid.reset(0.0)
        self.turret_until = self.ctx.now() + self.cond["turret_time_s"]
        lad.heat = None
        self.on_ladle_empty(lad)

    def _end_cast(self) -> None:
        self.event("strand1", "cast_end", {"cast_minutes": self.cast_t / 60.0})
        if self.ladle is not None:
            self._close_ladle()
        self.state, self.state_t = "tail_out", self.ctx.now()
        self.tundish_t = 0.0

    def _cut(self) -> None:
        self.cast_len_since_cut -= self.slab_len
        order = np.argsort(self.z)
        j = order[-1]
        T = self.enth.T(self.H[j])
        prof = np.interp(np.linspace(0, 1, SLAB_NODES), np.linspace(0, 1, N_NODES), T)
        heat_id = self.tags[j]
        self.slab_count += 1
        g = self.heat_grades.get(heat_id, self.grade_name)
        s = Slab(f"{heat_id}-{self.slab_count:03d}", heat_id, g, self.slab_len, WIDTH, THICK,
                 profile=prof, created_at=self.ctx.now())
        self.event("strand1", "slab_cut", {"slab_id": s.slab_id, "length_m": s.length_m, "weight_t": s.mass_t,
                                           "surface_temp_c": s.surface_c, "grade": s.grade},
                   {"heat_id": heat_id, "slab_id": s.slab_id})
        self.on_slab(s)

    # ---------------------------------------------------------------------------------
    def heat_to_cooling_water_mw(self) -> float:
        return self.q_mould_w / 1e6 + 0.4

    def electrical_load_mw(self) -> float:
        return 0.6 + 0.6 * self.speed.value

    def maintenance(self, target: str) -> str:
        if target in ("sen", "nozzle", "sen.change"):
            self.cond["sen_clogging"] = 0.0
            return "submerged entry nozzle changed"
        if target.startswith("spray_zone"):
            z = target.split(".")[0]
            self.cond[f"{z}.nozzle_capacity"] = 1.0
            return f"{z} switched to clean header"
        if target.startswith("mould_water."):
            f = target.split(".")[1]
            self.cond[f"mould_water.{f}.flow_factor"] = 1.0
            return f"mould water {f} circuit restored"
        return super().maintenance(target)
