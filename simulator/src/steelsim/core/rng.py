"""Deterministic random streams.

One master seed; every unit, sensor and process gets its own child generator keyed by name.
Adding a new sensor therefore does not shift the random numbers of any other signal.
"""

from __future__ import annotations

import zlib

import numpy as np


class RngFactory:
    def __init__(self, seed: int = 0):
        self.seed = int(seed)
        self._cache: dict[str, np.random.Generator] = {}

    def get(self, name: str) -> np.random.Generator:
        g = self._cache.get(name)
        if g is None:
            key = zlib.crc32(name.encode("utf-8"))
            g = np.random.default_rng(np.random.SeedSequence(entropy=self.seed, spawn_key=(key,)))
            self._cache[name] = g
        return g


class OUNoise:
    """Ornstein–Uhlenbeck (mean-reverting, correlated) noise. Used for slow wandering disturbances."""

    def __init__(self, rng: np.random.Generator, sigma: float, tau: float, x0: float = 0.0):
        self.rng = rng
        self.sigma = float(sigma)
        self.tau = max(float(tau), 1e-6)
        self.x = float(x0)

    def step(self, dt: float) -> float:
        a = np.exp(-dt / self.tau)
        self.x = a * self.x + self.sigma * np.sqrt(1 - a * a) * self.rng.standard_normal()
        return self.x
