"""M7 — Plant integration.

Connects the units through material flow:

    EAF ──tap──▶ ladle ──transfer──▶ LF ──transfer──▶ caster turret ──▶ strand ──slab──▶ yard (hot / cold)
                                                                                          │
    coils ◀── mill ◀── reheating furnace ◀────────────────────────────────────────────────┘
    empty ladles ──▶ slag dump ──▶ preheater ──▶ EAF (or relining at end of campaign)

Continuous physics is stepped by a SimPy process at a fixed dt; transfers (crane / transfer car moves)
are SimPy processes with travel times. Everything shares one clock and one seeded RNG factory.
"""

from __future__ import annotations

import fnmatch
from typing import Any, Callable

import numpy as np
import simpy

from ..core.clock import SimClock, parse_duration, parse_start
from ..core.envelope import SCENARIO_SCHEMA
from ..core.rng import RngFactory
from ..core.steel import grade
from ..core.unit import PlantContext, Unit
from ..units.caster import Caster
from ..units.eaf import ElectricArcFurnace
from ..units.lf import LadleFurnace
from ..units.mill import HotStripMill
from ..units.reheat import ReheatFurnace
from ..units.utilities import Utilities
from .ladles import LadleFleet
from .material import Coil, Heat, Ladle, Slab, SlabYard, cold_slab

TRANSFER_EAF_LF_S = 8 * 60.0
TRANSFER_LF_CASTER_S = 6 * 60.0
TRANSFER_SLAB_HOT_S = 12 * 60.0


class Plant:
    def __init__(self, cfg: dict[str, Any], seed: int = 0, emit: Callable[[dict], None] | None = None,
                 scenario_emit: Callable[[dict], None] | None = None, speed: float = 0.0, warmup_s: float = 0.0):
        self.cfg = cfg
        self.plant_id = cfg.get("plant_id", "steel01")
        # the clock starts `warmup_s` before the configured start, so published data begins at `start`
        self.clock = SimClock(dt=float(cfg.get("dt_s", 0.5)), start_ts=parse_start(cfg.get("start")) - warmup_s, speed=0.0)
        self.warmup_s = warmup_s
        self._speed = speed
        self.rng = RngFactory(seed)
        self._emit_out = emit or (lambda m: None)
        self._scenario_out = scenario_emit or (lambda m: None)
        self.publishing = False
        self.ctx = PlantContext(self.plant_id, self.rng, cfg, self._emit, lambda: self.clock.t, lambda: self.clock.ts)
        self.env = simpy.Environment()
        self.step_hooks: list[Callable[[float], None]] = []
        self.active_ramps: list = []      # gradual changes in progress, managed by ScenarioRunner
        prod = cfg.get("production", {})
        self.prod = {
            "grades": list(prod.get("grades", ["SAE1008"])),
            "hot_charge_ratio": float(prod.get("hot_charge_ratio", 0.5)),
            "target_tph": float(cfg.get("reheat", {}).get("pace_tph", 112.0)),
        }
        self._grade_i = 0
        self._prng = self.rng.get("plant.logistics")

        # material handling
        self.fleet = LadleFleet(int(cfg.get("ladles", {}).get("count", 6)), self.rng.get("plant.ladles"))
        self.yard = SlabYard()
        self.turret: list[Ladle] = []
        self._to_turret = 0
        self.coils: list[Coil] = []
        self.cast_t = 0.0

        # units
        self.utilities = Utilities(self.ctx, cfg.get("utilities"), climate=cfg.get("ambient", {}).get("climate", "india_mild"))
        self.mill = HotStripMill(self.ctx, {**cfg.get("mill", {}), "products_mm": prod.get("products_mm", cfg.get("mill", {}).get("products_mm", [3.0]))},
                                 on_coil=self.coils.append)
        self.reheat = ReheatFurnace(self.ctx, cfg.get("reheat"), supplier=self._supply_slab,
                                    can_discharge=self.mill.ready, on_discharge=self.mill.receive)
        self.caster = Caster(self.ctx, cfg.get("caster"), next_ladle=self._turret_pop,
                             on_ladle_empty=self._ladle_empty, on_slab=self._slab_cut)
        self.lf = LadleFurnace(self.ctx, self.fleet, cfg.get("lf"), dispatch_ok=self._caster_wants_ladle,
                               on_dispatch=self._lf_dispatch)
        self.caster.next_ladle_coming = lambda: bool(self.turret or self._to_turret or (self.lf.state == "holding"))
        first = int(cfg.get("eaf", {}).get("first_heat_no", 101))
        self.eaf = ElectricArcFurnace(self.ctx, {**cfg.get("eaf", {}), "first_heat_no": first},
                                      get_ladle=self._ladle_for_tap, on_tap=self._tapped, next_grade=self._next_grade)
        self.units: list[Unit] = [self.utilities, self.eaf, self.lf, self.caster, self.reheat, self.mill]
        self.utilities.units = [u for u in self.units if u is not self.utilities]
        self.by_name = {u.name: u for u in self.units}
        self._yard_seq = 0
        self._warm_start(first)

    # ---- emit ---------------------------------------------------------------------------
    def _emit(self, msg: dict[str, Any]) -> None:
        if self.publishing:
            self._emit_out(msg)

    def scenario_log(self, entry: dict[str, Any]) -> None:
        from ..core.clock import iso
        self._scenario_out({"schema": SCENARIO_SCHEMA, "ts": iso(self.clock.ts), "plant": self.plant_id, **entry})

    # ---- material flow callbacks ------------------------------------------------------------
    def _next_grade(self) -> str:
        g = self.prod["grades"][self._grade_i % len(self.prod["grades"])]
        self._grade_i += 1
        return g

    def _ladle_for_tap(self) -> Ladle | None:
        return self.fleet.ready_for_tap(self.clock.t)

    def _tapped(self, lad: Ladle) -> None:
        self.env.process(self._move(lad, TRANSFER_EAF_LF_S * self._prng.uniform(0.85, 1.2), self.lf.arrive))

    def _lf_dispatch(self, lad: Ladle) -> None:
        self._to_turret += 1

        def to_turret(l: Ladle) -> None:
            self._to_turret -= 1
            l.location = "turret"
            self.turret.append(l)
        self.env.process(self._move(lad, TRANSFER_LF_CASTER_S * self._prng.uniform(0.85, 1.2), to_turret))

    def _caster_wants_ladle(self) -> bool:
        if self.turret or self._to_turret:
            return False
        c = self.caster
        if not c.casting:
            return True
        remaining_min = c.ladle_remaining_t() / max(c.throughput_tpm(), 0.5)
        return remaining_min < 12.0

    def _turret_pop(self) -> Ladle | None:
        return self.turret.pop(0) if self.turret else None

    def _ladle_empty(self, lad: Ladle) -> None:
        self.fleet.on_emptied(lad, self.clock.t)

    def _slab_cut(self, s: Slab) -> None:
        self.cast_t += s.mass_t
        if self._prng.random() < self.prod["hot_charge_ratio"]:
            s.hot_charge = True
            def arrive(slab: Slab) -> None:
                self.yard.hot_queue.append(slab)
            self.env.process(self._move(s, TRANSFER_SLAB_HOT_S, arrive))
        else:
            self.yard.stock.append(s)

    def _supply_slab(self) -> Slab | None:
        s = self.yard.take(prefer_hot=True)
        if s is not None:
            s.hot_charge = s.surface_c > 300.0
        return s

    def _move(self, item: Any, delay: float, then: Callable[[Any], None]):
        yield self.env.timeout(delay)
        then(item)

    # ---- warm start -----------------------------------------------------------------------
    def _warm_start(self, first_heat: int) -> None:
        amb = self.ctx.ambient["temp_c"]
        grades = self.prod["grades"]
        n_stock = int(self.cfg.get("production", {}).get("yard_stock_slabs", 240))
        for i in range(n_stock):
            self._yard_seq += 1
            self.yard.stock.append(cold_slab(f"Y{self._yard_seq:05d}", grades[i % len(grades)], amb, -86400.0))
        self.reheat.preload(lambda i: self.yard.stock.pop(0))
        # caster mid-sequence
        lad_c = self.fleet.ladles[0]
        g0 = grades[-1]
        lad_c.heat = Heat(f"H26-{first_heat - 2:04d}", g0, 55.0, grade(g0)["liquidus"] + 38.0,
                          dict(grade(g0)), tapped_at=-3600.0)
        lad_c.lining_temp_c = 1250.0
        self.caster.warm_start(lad_c)
        # LF treating the next heat
        lad_l = self.fleet.ladles[1]
        g1 = grades[0]
        lad_l.heat = Heat(f"H26-{first_heat - 1:04d}", g1, 102.0, 1590.0,
                          {"C": 0.06, "Mn": 0.08, "Si": 0.01, "S": 0.024, "Al": 0.0}, tapped_at=-900.0)
        lad_l.lining_temp_c = 1150.0
        lad_l.lining_heats += 1
        self.lf.arrive(lad_l)
        self.eaf.warm_start()

    # ---- parameters (scenario + commands) ---------------------------------------------------
    def set_param(self, path: str, value: Any) -> None:
        head, _, rest = path.partition(".")
        if head == "plant":
            if rest == "target_tph":
                self.prod["target_tph"] = float(value)
                self.reheat.cond["pace_tph"] = float(value)
                return
            if rest == "grades":
                self.prod["grades"] = list(value)
                self._grade_i = 0
                return
            if rest == "products_mm":
                self.mill.products = [float(x) for x in value]
                return
            if rest in self.prod:
                self.prod[rest] = float(value)
                return
            raise KeyError(f"unknown plant parameter {rest!r}")
        if head == "fleet":
            if rest == "wear_factor":
                self.fleet.wear_factor = float(value)
                return
            raise KeyError(f"unknown fleet parameter {rest!r}")
        if head == "ambient":
            head, rest = "utilities", rest
        if head not in self.by_name:
            raise KeyError(f"unknown unit {head!r}; units: {sorted(self.by_name)} (+ plant, fleet)")
        self.by_name[head].set_param(rest, value)

    def get_param(self, path: str) -> Any:
        head, _, rest = path.partition(".")
        if head == "plant":
            if rest == "products_mm":
                return list(self.mill.products)
            return self.prod[rest]
        if head == "fleet":
            return self.fleet.wear_factor
        return self.by_name[head].get_param(rest)

    def maintenance(self, target: str) -> str:
        head, _, rest = target.partition(".")
        if head not in self.by_name:
            raise KeyError(f"unknown unit {head!r}")
        before = [(a, self.get_param(a.target)) for a in self.active_ramps]
        result = self.by_name[head].maintenance(rest)
        # a repaired or replaced part starts fresh: stop any scenario ramp that was wearing it out
        self.active_ramps = [a for a, v in before if self.get_param(a.target) == v]
        return result

    def signal_catalog(self) -> list[dict[str, Any]]:
        out = []
        for u in self.units:
            out.extend(u.signal_specs())
        return out

    # ---- running ------------------------------------------------------------------------------
    def _one_step(self) -> None:
        dt = self.clock.dt
        self.clock.advance()
        for h in self.step_hooks:
            h(dt)
        t = self.clock.t
        amb = self.ctx.ambient["temp_c"]
        self.fleet.step(dt, t, amb)
        self.yard.step(dt, amb)
        if int(t / dt) % 600 == 0:
            self.yard.age_hot_queue(2 * 3600.0, t)
        for u in self.units:
            u.step(dt)
        if self.publishing:
            for u in self.units:
                u.publish_due()

    def _ticker(self, n_steps: int):
        for _ in range(n_steps):
            self._one_step()
            yield self.env.timeout(self.clock.dt)

    def run(self, seconds: float, publish: bool = True) -> None:
        self.publishing = publish
        self.clock.speed = self._speed if publish else 0.0
        self.clock._wall0 = None
        n = int(round(seconds / self.clock.dt))
        self.env.process(self._ticker(n))
        self.env.run(until=self.env.now + n * self.clock.dt + 1e-6)

    def warmup(self) -> None:
        """Run silently for `warmup_s` so the plant settles before anything is published."""
        if self.warmup_s > 0:
            self.run(self.warmup_s, publish=False)

    def summary(self) -> dict[str, Any]:
        return {
            "sim_hours": round(self.clock.t / 3600.0, 2),
            "heats_tapped": self.eaf.taps,
            "tapped_t": round(self.eaf.tapped_t, 1),
            "cast_t": round(self.cast_t, 1),
            "slabs_cut": self.caster.slab_count,
            "rolled_t": round(self.mill.rolled_t, 1),
            "coils": self.mill.coils,
            "yard_slabs": len(self.yard),
            "furnace_slabs": self.reheat.fill_count(),
            "kwh_per_t_mean": round(float(np.mean(self.eaf.tap_kwh_t)), 1) if self.eaf.tap_kwh_t else None,
        }
