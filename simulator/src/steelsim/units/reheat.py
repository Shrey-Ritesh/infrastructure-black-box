"""M2 — Walking-beam reheating furnace.

Model (docs/PHYSICS.md §1–3, §6):
  * 3 zones (preheat, heating, soak). Each zone is a lumped gas+refractory temperature.
  * Counter-flow gas cascade: soak gases flow through heating and preheat zones and leave at the
    preheat-zone temperature. Zone heat input = own combustion (LHV + preheated-air credit)
    + sensible heat of gas arriving − sensible heat of gas leaving.
  * Slabs sit in discrete beam positions. Each slab has a 1D half-thickness temperature profile,
    heated by radiation from its zone (bottom side partly shaded by skids).
  * Zone temperature PID → fuel valve; air follows fuel by air/fuel-ratio control.
  * Recuperator preheats combustion air from flue gas; damper PID holds furnace pressure.
"""

from __future__ import annotations

from typing import Any, Callable

import numpy as np

from ..core.steel import CP_SOLID, RHO, conduct_slabs, mean_temp, radiation_flux
from ..core.unit import PlantContext, Unit
from ..instrumentation.control import PID, FirstOrder, Valve
from ..plant.material import Slab

LHV = 35.8e6           # natural gas [J/Nm³]
AIR_STOICH = 9.52      # Nm³ air per Nm³ gas
FLUE_PER_FUEL = 10.52  # Nm³ products per Nm³ gas at λ=1 (plus excess air)
CP_FLUE = 1.55e3       # [J/Nm³K] hot flue gas
CP_AIR = 1.36e3        # [J/Nm³K] hot air

ZONES = ("preheat", "heating", "soak")


class ReheatFurnace(Unit):
    name = "reheat"

    def __init__(self, ctx: PlantContext, cfg: dict[str, Any] | None = None,
                 supplier: Callable[[], Slab | None] | None = None,
                 can_discharge: Callable[[], bool] | None = None,
                 on_discharge: Callable[[Slab], None] | None = None):
        super().__init__(ctx, cfg)
        c = self.cfg
        self.n_pos = int(c.get("positions", 18))
        self.zone_of = np.array([0] * int(c.get("preheat_positions", 6)) + [1] * int(c.get("heating_positions", 6))
                                + [2] * (self.n_pos - int(c.get("preheat_positions", 6)) - int(c.get("heating_positions", 6))))
        self.fuel_max = np.array(c.get("fuel_max_nm3h", [2600.0, 2800.0, 1300.0]))
        self.C_zone = float(c.get("zone_heat_capacity_j_k", 5e7))
        self.UA_wall = float(c.get("wall_ua_w_k", 1500.0))
        self.UA_skid = float(c.get("skid_ua_w_k", 420.0))
        self.emiss = float(c.get("emissivity", 0.55))
        self.bottom_view = float(c.get("bottom_view_factor", 0.85))
        self.recup_eff0 = float(c.get("recuperator_effectiveness", 0.47))
        self.slab_dt = 5.0
        self.burners_per_zone = 8

        self.supplier = supplier
        self.can_discharge = can_discharge or (lambda: True)
        self.on_discharge = on_discharge or (lambda s: None)

        self.slots: list[Slab | None] = [None] * self.n_pos
        self.Tz = np.array([1120.0, 1270.0, 1240.0])
        self.fuel_pid = [PID(kp=12.0, ki=0.06, out_min=0, out_max=100, out0=50, rate_limit=2.0) for _ in ZONES]
        self.fuel_valve = [Valve(stroke_time=20, deadband=0.3, pos=50) for _ in ZONES]
        self.air_lag = [FirstOrder(tau=3.0, value=0.0) for _ in ZONES]
        self.damper_pid = PID(kp=1.5, ki=0.3, out_min=5, out_max=100, out0=45, direct=False)
        self.pressure = FirstOrder(tau=2.0, value=8.0)
        self.T_air = 480.0
        self.T_flue = 1100.0
        self.last_move_t = 0.0
        self._slab_acc = 0.0
        self.fuel_total_nm3 = 0.0
        self.discharged_t = 0.0
        self.cond.update({
            "pace_tph": float(c.get("pace_tph", 115.0)),
            "air_fuel_ratio_sp": 1.06,
            "zone_sp_offset_c": 0.0,
            "recuperator_fouling": 0.0,
            "damper_sp_pa": 8.0,
            "wall_insulation_factor": 1.0,
            "skid_insulation_factor": 1.0,
        })
        for i, z in enumerate(ZONES):
            self.cond[f"{z}.burners_out"] = 0.0
            self.cond[f"{z}.temp_sp_override"] = 0.0       # 0 = automatic recipe
            self.cond[f"{z}.air_meter_error_pct"] = 0.0     # actual air differs from metered air
        self._register()

    # ---------------------------------------------------------------------------------
    def _register(self) -> None:
        eq = "furnace1"
        for z in ZONES:
            for side in ("top", "bottom"):
                self.register(eq, f"zone_temp_c_{z}_{side}", "degC", "tc_furnace", 2, has_sp=True)
            self.register(eq, f"fuel_flow_nm3h_{z}", "Nm3/h", "flow", 1)
            self.register(eq, f"air_flow_nm3h_{z}", "Nm3/h", "flow", 1)
            self.register(eq, f"air_fuel_ratio_{z}", "-", "exact", 2, resolution=0.001)
            self.register(eq, f"fuel_valve_pct_{z}", "%", "position", 1, resolution=0.1)
        self.register(eq, "flue_o2_pct", "%", "gas", 2)
        self.register(eq, "flue_co_ppm", "ppm", "gas_ppm", 2)
        self.register(eq, "flue_temp_c", "degC", "tc_furnace", 2)
        self.register(eq, "stack_temp_c", "degC", "tc_furnace", 5)
        self.register(eq, "furnace_pressure_pa", "Pa", "draft", 1, has_sp=True)
        self.register(eq, "damper_position_pct", "%", "position", 1, resolution=0.1)
        self.register(eq, "recuperator_air_out_c", "degC", "tc_furnace", 5)
        self.register(eq, "recuperator_flue_in_c", "degC", "tc_furnace", 5)
        self.register(eq, "walking_beam_water_in_c", "degC", "tc_water", 5)
        self.register(eq, "walking_beam_water_out_c", "degC", "tc_water", 5)
        self.register(eq, "walking_beam_water_flow_m3h", "m3/h", "flow", 5)
        self.register(eq, "furnace_fill_count", "-", "exact", 10, resolution=1)
        self.register(eq, "pace_tph", "t/h", "exact", 10, has_sp=True, resolution=0.1)

    # ---------------------------------------------------------------------------------
    def zone_setpoints(self) -> np.ndarray:
        pace = self.cond["pace_tph"]
        # recipe: faster pace needs hotter heating zones; hot charge lowers preheat demand
        hot_share = np.mean([s.hot_charge for s in self.slots if s is not None]) if any(self.slots) else 0.0
        sp = np.array([
            1110.0 + 1.2 * (pace - 115.0) - 40.0 * hot_share,
            1275.0 + 0.9 * (pace - 115.0) - 15.0 * hot_share,
            1245.0 + 0.2 * (pace - 115.0),
        ])
        sp = np.clip(sp + self.cond["zone_sp_offset_c"], 950.0, 1320.0)
        for i, z in enumerate(ZONES):
            ov = self.cond[f"{z}.temp_sp_override"]
            if ov > 0:
                sp[i] = ov
        return sp

    def fill_count(self) -> int:
        return sum(1 for s in self.slots if s is not None)

    def preload(self, make_slab: Callable[[int], Slab]) -> None:
        """Start already full and near steady state (warm start)."""
        for i in range(self.n_pos):
            s = make_slab(i)
            frac = (i + 1) / self.n_pos
            T_surf = 30 + (1250 - 30) * frac ** 0.6
            T_core = 30 + (1225 - 30) * frac ** 0.9
            s.profile = np.linspace(T_core, T_surf, len(s.profile))
            s.charged_at = self.ctx.now() - (i + 1) * 610
            self.slots[i] = s

    # ---------------------------------------------------------------------------------
    def step(self, dt: float) -> None:
        t = self.ctx.now()
        amb = self.ctx.ambient["temp_c"]
        cw = self.ctx.ambient["cw_supply_c"]
        sp = self.zone_setpoints()

        # --- slabs: heat transfer (sub-sampled) -------------------------------------
        self._slab_acc += dt
        q_slab_zone = getattr(self, "_q_slab_zone", np.zeros(3))
        if self._slab_acc >= self.slab_dt:
            h = self._slab_acc
            self._slab_acc = 0.0
            idx = [i for i, s in enumerate(self.slots) if s is not None]
            q_slab_zone = np.zeros(3)
            if idx:
                T = np.stack([self.slots[i].profile for i in idx])
                zones = self.zone_of[idx]
                Tz_slab = self.Tz[zones]
                surf = T[:, -1]
                q_top = radiation_flux(Tz_slab + 10.0, surf, self.emiss)
                q_bot = self.bottom_view * radiation_flux(Tz_slab - 15.0, surf, self.emiss)
                q = 0.5 * (q_top + q_bot)
                T = conduct_slabs(T, q, h, self.slots[idx[0]].thickness_m / 2)
                for k, i in enumerate(idx):
                    s = self.slots[i]
                    s.profile = T[k]
                    area = 2 * s.length_m * s.width_m
                    q_slab_zone[zones[k]] += q[k] * area
            self._q_slab_zone = q_slab_zone

        # --- combustion and zone energy -----------------------------------------------
        lam_sp = self.cond["air_fuel_ratio_sp"]
        fuel = np.zeros(3)
        air_meter = np.zeros(3)
        air_true = np.zeros(3)
        for i, z in enumerate(ZONES):
            pid_out = self.fuel_pid[i].update(sp[i], self.Tz[i], dt)
            pos = self.fuel_valve[i].update(pid_out, dt)
            cap = self.fuel_max[i] * max(0.0, 1.0 - self.cond[f"{z}.burners_out"] / self.burners_per_zone)
            fuel[i] = cap * pos / 100.0
            air_meter[i] = self.air_lag[i].update(fuel[i] * AIR_STOICH * lam_sp, dt)
            air_true[i] = air_meter[i] * (1.0 + self.cond[f"{z}.air_meter_error_pct"] / 100.0)
        lam = np.where(fuel > 1e-6, air_true / np.maximum(fuel * AIR_STOICH, 1e-9), 3.0)

        # gas volumes [Nm³/s]
        fuel_s = fuel / 3600.0
        flue_s = fuel_s * FLUE_PER_FUEL + (air_true / 3600.0 - fuel_s * AIR_STOICH)  # products + excess air
        air_credit = (air_true / 3600.0) * CP_AIR * (self.T_air - 25.0)
        incomplete = np.clip(1.02 - lam, 0.0, 0.2) * 2.0   # unburnt fraction when air-starved
        Q_comb = fuel_s * LHV * (1.0 - incomplete) + air_credit
        # cascade soak -> heating -> preheat
        gas_in = np.zeros(3)
        T_in = np.zeros(3)
        gas_in[2] = 0.0
        gas_in[1] = flue_s[2]; T_in[1] = self.Tz[2]
        gas_in[0] = flue_s[2] + flue_s[1]; T_in[0] = self.Tz[1]
        gas_out = gas_in + flue_s
        Q_gas = gas_in * CP_FLUE * (T_in - 25.0) - gas_out * CP_FLUE * (self.Tz - 25.0)
        Q_wall = self.UA_wall * self.cond["wall_insulation_factor"] * (self.Tz - amb)
        Q_skid = self.UA_skid * self.cond["skid_insulation_factor"] * (self.Tz - cw)
        dT = (Q_comb + Q_gas - q_slab_zone - Q_wall - Q_skid) / self.C_zone
        self.Tz = self.Tz + dT * dt
        self.fuel_total_nm3 += fuel.sum() * dt / 3600.0

        # --- flue, recuperator, pressure ---------------------------------------------
        self.T_flue = float(self.Tz[0]) - 30.0
        flue_total = float(gas_out[0])
        eff = self.recup_eff0 * (1.0 - 0.5 * self.cond["recuperator_fouling"])
        air_total = air_true.sum() / 3600.0
        T_air_target = 25.0 + eff * (self.T_flue - 25.0)
        self.T_air += (T_air_target - self.T_air) * min(1.0, dt / 120.0)
        q_recup = air_total * CP_AIR * (self.T_air - 25.0)
        T_stack = self.T_flue - (q_recup / (flue_total * CP_FLUE) if flue_total > 1e-6 else 0.0)
        damper = self.damper_pid.update(self.cond["damper_sp_pa"], self.pressure.value, dt)
        p_target = 40.0 * flue_total / 15.0 - 0.6 * damper + 10.0
        self.pressure.update(p_target, dt)
        o2 = 21.0 * (lam - 1.0) / np.maximum(lam + 0.1, 1e-6)
        fuel_w = fuel / max(fuel.sum(), 1e-9)
        o2_flue = float(np.clip((o2 * fuel_w).sum(), 0.0, 21.0)) + 0.4  # +air ingress
        co_ppm = 40.0 + 25000.0 * float((incomplete * fuel_w).sum())

        # --- beam movement / discharge -----------------------------------------------
        slab_t = next((s.mass_t for s in self.slots if s is not None), 19.5)
        interval = slab_t / max(self.cond["pace_tph"], 1.0) * 3600.0
        if t - self.last_move_t >= interval:
            last = self.slots[-1]
            if last is None:
                self._advance()
                self.last_move_t = t - interval * 0.85   # walk on quickly to close the gap
            elif self.can_discharge():
                self._discharge(last)
                self._advance()
                self.last_move_t = t

        # --- telemetry values ---------------------------------------------------------
        tr, s_ = self.true, self.sp
        for i, z in enumerate(ZONES):
            tr[f"zone_temp_c_{z}_top"] = self.Tz[i] + 8.0
            tr[f"zone_temp_c_{z}_bottom"] = self.Tz[i] - 12.0
            s_[f"zone_temp_c_{z}_top"] = sp[i]
            s_[f"zone_temp_c_{z}_bottom"] = sp[i]
            tr[f"fuel_flow_nm3h_{z}"] = fuel[i]
            tr[f"air_flow_nm3h_{z}"] = air_meter[i]
            tr[f"air_fuel_ratio_{z}"] = air_meter[i] / (fuel[i] * AIR_STOICH) if fuel[i] > 1 else None
            tr[f"fuel_valve_pct_{z}"] = self.fuel_valve[i].pos
        tr["flue_o2_pct"] = o2_flue
        tr["flue_co_ppm"] = co_ppm
        tr["flue_temp_c"] = self.T_flue
        tr["stack_temp_c"] = T_stack
        tr["furnace_pressure_pa"] = self.pressure.value
        s_["furnace_pressure_pa"] = self.cond["damper_sp_pa"]
        tr["damper_position_pct"] = damper
        tr["recuperator_air_out_c"] = self.T_air
        tr["recuperator_flue_in_c"] = self.T_flue - 15.0
        flow = 320.0
        q_skid_total = float(Q_skid.sum())
        tr["walking_beam_water_in_c"] = cw
        tr["walking_beam_water_out_c"] = cw + q_skid_total / (flow / 3600.0 * 1000.0 * 4186.0)
        tr["walking_beam_water_flow_m3h"] = flow
        tr["furnace_fill_count"] = float(self.fill_count())
        tr["pace_tph"] = self.cond["pace_tph"]
        s_["pace_tph"] = self.cond["pace_tph"]
        self._q_skid = q_skid_total
        hot = [s for s in self.slots if s is not None]
        self.material_ids["furnace1"] = {"slab_id": self.slots[-1].slab_id if self.slots[-1] else None}

    def _advance(self) -> None:
        self.slots = [None] + self.slots[:-1]
        if self.slots[0] is None and self.supplier is not None:
            s = self.supplier()
            if s is not None:
                s.charged_at = self.ctx.now()
                self.slots[0] = s
                self.event("furnace1", "slab_charged", {
                    "slab_id": s.slab_id, "entry_surface_c": s.surface_c, "entry_core_c": s.core_c,
                    "hot_charge": s.hot_charge, "weight_t": s.mass_t}, {"heat_id": s.heat_id, "slab_id": s.slab_id})

    def _discharge(self, s: Slab) -> None:
        residence = (self.ctx.now() - s.charged_at) / 60.0 if s.charged_at is not None else None
        surf_meas = self.spot("discharge_pyrometer", s.surface_c, "pyrometer", lo=600, hi=1400)
        self.event("furnace1", "slab_discharged", {
            "slab_id": s.slab_id, "surface_temp_c": surf_meas,
            "est_core_temp_c": s.core_c + float(self.rng.normal(0, 5)),   # level-2 model estimate
            "residence_min": residence, "weight_t": s.mass_t}, {"heat_id": s.heat_id, "slab_id": s.slab_id})
        self.discharged_t += s.mass_t
        self.slots[-1] = None
        self.on_discharge(s)

    # ---------------------------------------------------------------------------------
    def heat_to_cooling_water_mw(self) -> float:
        return getattr(self, "_q_skid", 0.0) / 1e6

    def electrical_load_mw(self) -> float:
        return 1.4

    def maintenance(self, target: str) -> str:
        if target == "recuperator":
            self.cond["recuperator_fouling"] = 0.0
            return "recuperator cleaned"
        for z in ZONES:
            if target in (f"{z}.burners", f"{z}.burner"):
                self.cond[f"{z}.burners_out"] = 0.0
                return f"{z} burners restored"
            if target == f"{z}.air_meter":
                self.cond[f"{z}.air_meter_error_pct"] = 0.0
                return f"{z} air flow meter recalibrated"
        return super().maintenance(target)
