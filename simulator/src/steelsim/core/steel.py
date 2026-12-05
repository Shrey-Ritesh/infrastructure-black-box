"""Steel properties, grades and shared heat-transfer helpers (docs/PHYSICS.md)."""

from __future__ import annotations

import numpy as np

SIGMA = 5.67e-8          # Stefan–Boltzmann [W/m²K⁴]
RHO = 7800.0             # steel density [kg/m³]
RHO_LIQ = 7000.0
K_SOLID = 30.0           # conductivity [W/mK] (average over hot-working range)
CP_SOLID = 650.0         # [J/kgK] (average incl. transformation heat)
CP_LIQ = 820.0
LATENT = 270e3           # [J/kg]
K0 = 273.15

GRADES: dict[str, dict[str, float]] = {
    # chemistry targets [%], liquidus/solidus [°C], flow-stress factor for rolling
    "SAE1008": {"C": 0.06, "Mn": 0.35, "Si": 0.02, "S": 0.010, "Al": 0.040, "liquidus": 1532.0, "solidus": 1505.0, "flow_k": 1.00},
    "SAE1020": {"C": 0.20, "Mn": 0.45, "Si": 0.20, "S": 0.012, "Al": 0.030, "liquidus": 1518.0, "solidus": 1478.0, "flow_k": 1.08},
    "SAE1045": {"C": 0.45, "Mn": 0.75, "Si": 0.25, "S": 0.015, "Al": 0.025, "liquidus": 1495.0, "solidus": 1425.0, "flow_k": 1.20},
}


def grade(name: str) -> dict[str, float]:
    if name not in GRADES:
        raise KeyError(f"unknown grade {name!r}; known: {sorted(GRADES)}")
    return GRADES[name]


class Enthalpy:
    """Piecewise-linear H(T) with a mushy zone between solidus and liquidus (per kg)."""

    def __init__(self, solidus: float, liquidus: float):
        self.Ts, self.Tl = solidus, liquidus
        self.Hs = CP_SOLID * solidus
        self.Hl = CP_SOLID * liquidus + LATENT
        hi = 2000.0
        self._T = np.array([0.0, solidus, liquidus, hi])
        self._H = np.array([0.0, self.Hs, self.Hl, self.Hl + CP_LIQ * (hi - liquidus)])

    def H(self, T):
        return np.interp(T, self._T, self._H, left=None, right=None) if np.ndim(T) else float(np.interp(T, self._T, self._H))

    def T(self, H):
        return np.interp(H, self._H, self._T)

    def liquid_fraction(self, H):
        return np.clip((H - self.Hs) / (self.Hl - self.Hs), 0.0, 1.0)


def radiation_flux(t_hot_c, t_cold_c, emissivity: float):
    """Net radiative flux [W/m²] from a hot surrounding to a surface."""
    return emissivity * SIGMA * ((np.asarray(t_hot_c) + K0) ** 4 - (np.asarray(t_cold_c) + K0) ** 4)


def conduct_slabs(T: np.ndarray, q_surface: np.ndarray, dt: float, half_thickness: float) -> np.ndarray:
    """One explicit step of 1D conduction through a symmetric slab half-thickness.

    T: (n_slabs, N) temperatures, node 0 = centre, node N-1 = surface.
    q_surface: (n_slabs,) heat flux INTO the surface [W/m²] (negative = cooling).
    Sub-steps internally to stay stable.
    """
    n_nodes = T.shape[1]
    dx = half_thickness / (n_nodes - 1)
    alpha = K_SOLID / (RHO * CP_SOLID)
    dt_max = 0.2 * dx * dx / alpha
    n_sub = max(1, int(np.ceil(dt / dt_max)))
    h = dt / n_sub
    T = T.copy()
    c = alpha * h / (dx * dx)
    for _ in range(n_sub):
        Tn = T.copy()
        # interior
        Tn[:, 1:-1] = T[:, 1:-1] + c * (T[:, 2:] - 2 * T[:, 1:-1] + T[:, :-2])
        # centre (symmetry): half cell
        Tn[:, 0] = T[:, 0] + 2 * c * (T[:, 1] - T[:, 0])
        # surface half cell: conduction from inside + surface flux
        Tn[:, -1] = T[:, -1] + 2 * c * (T[:, -2] - T[:, -1]) + 2 * h * q_surface / (RHO * CP_SOLID * dx)
        T = Tn
    return T


def mean_temp(T: np.ndarray) -> np.ndarray:
    """Volume-weighted mean of a half-thickness profile (trapezoidal weights)."""
    w = np.ones(T.shape[-1])
    w[0] = w[-1] = 0.5
    return (T * w).sum(axis=-1) / w.sum()
