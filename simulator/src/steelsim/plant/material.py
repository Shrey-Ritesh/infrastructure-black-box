"""Material that moves between units: heats, ladles, slabs, coils."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from ..core.steel import CP_LIQ, CP_SOLID, K0, SIGMA, conduct_slabs, mean_temp

SLAB_NODES = 6


@dataclass
class Heat:
    heat_id: str
    grade: str
    mass_t: float
    temp_c: float
    chem: dict[str, float]
    tapped_at: float = 0.0


@dataclass
class Ladle:
    ladle_id: str
    lining_heats: int = 0          # heats since relining
    lining_temp_c: float = 900.0   # hot-face lumped temperature
    heat: Heat | None = None
    location: str = "preheat"      # preheat | eaf | transfer | lf | turret | casting | slag_dump | reline
    plug_permeability: float = 1.0
    available_at: float = 0.0      # e.g. after relining

    @property
    def steel_t(self) -> float:
        return self.heat.mass_t if self.heat else 0.0


@dataclass
class Slab:
    slab_id: str
    heat_id: str
    grade: str
    length_m: float
    width_m: float
    thickness_m: float
    profile: np.ndarray = field(default_factory=lambda: np.full(SLAB_NODES, 25.0))
    created_at: float = 0.0
    charged_at: float | None = None
    hot_charge: bool = False

    @property
    def mass_t(self) -> float:
        return self.length_m * self.width_m * self.thickness_m * 7.8

    @property
    def surface_c(self) -> float:
        return float(self.profile[-1])

    @property
    def core_c(self) -> float:
        return float(self.profile[0])

    @property
    def mean_c(self) -> float:
        return float(mean_temp(self.profile))


@dataclass
class Coil:
    coil_id: str
    slab_id: str
    heat_id: str
    grade: str
    thickness_mm: float
    width_mm: float
    weight_t: float


class SlabYard:
    """Slabs waiting for the reheating furnace. Hot slabs cool in air (lumped per slab, cheap)."""

    def __init__(self, ambient_c: float = 30.0):
        self.hot_queue: list[Slab] = []
        self.stock: list[Slab] = []   # cold yard, FIFO
        self._acc = 0.0
        self.ambient_c = ambient_c

    def __len__(self) -> int:
        return len(self.hot_queue) + len(self.stock)

    def step(self, dt: float, ambient_c: float) -> None:
        self.ambient_c = ambient_c
        self._acc += dt
        if self._acc < 30.0:
            return
        h = self._acc
        self._acc = 0.0
        for group, eps in ((self.hot_queue, 0.8), (self.stock, 0.6)):  # stacked yard slabs cool slower
            if not group:
                continue
            T = np.stack([s.profile for s in group])
            surf = T[:, -1]
            q = -(eps * SIGMA * ((surf + K0) ** 4 - (ambient_c + K0) ** 4) + 10.0 * (surf - ambient_c))
            T = conduct_slabs(T, q, h, group[0].thickness_m / 2)
            for s, prof in zip(group, T):
                s.profile = prof

    def take(self, prefer_hot: bool = True) -> Slab | None:
        if prefer_hot and self.hot_queue:
            return self.hot_queue.pop(0)
        if self.stock:
            return self.stock.pop(0)
        if self.hot_queue:
            return self.hot_queue.pop(0)
        return None

    def age_hot_queue(self, max_wait_s: float, now: float) -> None:
        """Hot slabs that wait too long are moved to the cold yard stack."""
        keep = []
        for s in self.hot_queue:
            (keep if now - s.created_at <= max_wait_s else self.stock).append(s)
        self.hot_queue = keep


def cold_slab(slab_id: str, grade: str, ambient_c: float, now: float, width=1.25, thick=0.20, length=10.0) -> Slab:
    return Slab(slab_id, heat_id=f"Y-{slab_id}", grade=grade, length_m=length, width_m=width,
                thickness_m=thick, profile=np.full(SLAB_NODES, float(ambient_c)), created_at=now)
