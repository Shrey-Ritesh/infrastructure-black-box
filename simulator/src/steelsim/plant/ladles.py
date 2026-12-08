"""Ladle fleet thermal state (docs/PHYSICS.md §1).

Each ladle is two lumps: liquid steel (when full) and the refractory hot face. Steel loses heat to the
lining and through the slag-covered surface; the lining loses heat through the shell. Empty ladles cool
unless they are on the preheater. Lining wear raises the shell temperature over a campaign; at the end of
its life a ladle is relined (out of service, then back cold and preheated).
"""

from __future__ import annotations

import numpy as np

from .material import Ladle

C_LINING = 1.4e7        # J/K, hot-face layer
UA_LINING = 1500.0      # W/K steel -> lining (full ladle)
UA_SHELL = 380.0        # W/K lining -> outside (new lining)
UA_OPEN = 1800.0        # W/K empty ladle, lid off
SURFACE_LOSS_W = 0.18e6
POUR_LOSS_FACTOR = 0.7  # ladle on the caster: lid on, lining already soaked
LINING_LIFE = 80


class LadleFleet:
    def __init__(self, n: int, rng: np.random.Generator, now: float = 0.0):
        self.rng = rng
        self.ladles: list[Ladle] = []
        for i in range(n):
            lad = Ladle(f"L{i+1:02d}", lining_heats=int(rng.integers(0, LINING_LIFE - 25)),
                        lining_temp_c=float(rng.uniform(950, 1100)))
            self.ladles.append(lad)
        self.stirring: dict[str, float] = {}       # ladle_id -> extra surface loss [W] (argon stirring)
        self.heating: dict[str, float] = {}        # ladle_id -> heat into steel [W] (LF arcs)
        self._acc = 0.0
        self.life = {l.ladle_id: LINING_LIFE + int(rng.integers(-6, 7)) for l in self.ladles}
        self.wear_factor = 1.0                      # scenario hook: faster refractory wear

    def get(self, ladle_id: str) -> Ladle:
        return next(l for l in self.ladles if l.ladle_id == ladle_id)

    def ready_for_tap(self, now: float) -> Ladle | None:
        cands = [l for l in self.ladles if l.location == "preheat" and l.heat is None and l.available_at <= now
                 and l.lining_temp_c >= 750.0]
        if not cands:
            return None
        return max(cands, key=lambda l: l.lining_temp_c)

    def shell_temp(self, lad: Ladle, ambient_c: float) -> tuple[float, float]:
        """(mean, max) outer shell temperature as a thermal scanner would see it."""
        wear = min(lad.lining_heats / LINING_LIFE, 1.3) * self.wear_factor
        mean = ambient_c + (lad.lining_temp_c - ambient_c) * (0.22 + 0.20 * wear)
        hot = mean + 15.0 + 70.0 * wear ** 2
        return mean, hot

    def on_emptied(self, lad: Ladle, now: float) -> None:
        lad.heat = None
        if lad.lining_heats * self.wear_factor >= self.life[lad.ladle_id]:
            lad.location = "reline"
            lad.available_at = now + 10 * 3600.0
        else:
            lad.location = "slag_dump"
            lad.available_at = now + 20 * 60.0

    def step(self, dt: float, now: float, ambient_c: float) -> None:
        self._acc += dt
        if self._acc < 5.0:
            return
        h = self._acc
        self._acc = 0.0
        for lad in self.ladles:
            if lad.location == "reline":
                if now >= lad.available_at:
                    lad.lining_heats = 0
                    lad.lining_temp_c = 30.0
                    lad.location = "preheat"
                    lad.available_at = now
                    self.life[lad.ladle_id] = LINING_LIFE + int(self.rng.integers(-6, 7))
                continue
            if lad.location == "slag_dump" and now >= lad.available_at:
                lad.location = "preheat"
            wear = min(lad.lining_heats / LINING_LIFE, 1.3) * self.wear_factor
            ua_shell = UA_SHELL * (1.0 + 0.8 * wear)
            q_shell = ua_shell * (lad.lining_temp_c - ambient_c)
            if lad.heat is not None:
                heat = lad.heat
                C_s = max(heat.mass_t, 1.0) * 1000.0 * 820.0
                fill = min(heat.mass_t / 100.0, 1.2)
                if lad.location == "casting":
                    # losses shrink with the steel left, so the last tonnes do not over-cool as one small lump
                    f_lin = f_surf = POUR_LOSS_FACTOR * fill
                else:
                    f_lin, f_surf = 0.15 + 0.85 * fill, 0.3 + 0.7 * fill
                q_lin = UA_LINING * f_lin * (heat.temp_c - lad.lining_temp_c)
                q_surf = SURFACE_LOSS_W * f_surf + self.stirring.get(lad.ladle_id, 0.0)
                q_in = self.heating.get(lad.ladle_id, 0.0)
                heat.temp_c += (q_in - q_lin - q_surf) / C_s * h
                lad.lining_temp_c += (q_lin - q_shell) / C_LINING * h
            else:
                q_pre = 2.5e6 * min(1.0, max(0.0, (1150.0 - lad.lining_temp_c) / 150.0)) if lad.location == "preheat" else 0.0
                q_open = UA_OPEN * (lad.lining_temp_c - ambient_c) * (0.35 if lad.location == "preheat" else 1.0)
                lad.lining_temp_c += (q_pre - q_open - q_shell) / C_LINING * h
