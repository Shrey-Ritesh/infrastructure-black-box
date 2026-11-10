"""Incident signatures and similarity for historical case retrieval.

Signature = (a) ordered sequence of the first occurrence of each event type, and
            (b) a cross-sensor deviation profile (peak |z| or trend per key feature during the incident).
Similarity = 0.5 * sequence similarity (normalised longest common subsequence)
           + 0.5 * profile similarity (cosine of clipped, signed deviation vectors).
"""

from __future__ import annotations

import math

import numpy as np

from ..detection.baseline import Baseline
from ..schema import Event, FeatureWindow

PROFILE_FEATURES = ("vib_rms_mean", "vib_crest", "current_a_mean", "temp_c_slope", "rpm_mean", "rpm_cv", "flow_lpm_mean")
DQ_TYPES = ("sensor_frozen", "sensor_dropout")
SUSTAIN_WINDOWS = 3


def event_sequence(events: list[Event]) -> list[str]:
    seen, seq = set(), []
    for e in sorted(events, key=lambda e: (e.start_time, e.event_id or 0)):
        key = e.event_type if not e.is_data_quality else f"{e.event_type}:{e.sensor_name}"
        if e.event_type == "multivariate_anomaly" or key in seen:
            continue
        seen.add(key)
        seq.append(key)
    return seq


def deviation_profile(windows: list[FeatureWindow], baseline: Baseline, events: list[Event]) -> dict[str, float]:
    prof: dict[str, float] = {}
    for f in PROFILE_FEATURES:
        zs = [baseline.z(f, w.features.get(f)) for w in windows]
        zs = sorted((z for z in zs if z is not None and math.isfinite(z)), key=abs, reverse=True)
        if zs:
            # 'sustained peak': 3rd-largest |z|, so a single-window transient (bench knock) cannot dominate
            prof[f] = float(zs[min(SUSTAIN_WINDOWS - 1, len(zs) - 1)])
    for t in DQ_TYPES:
        prof[t] = float(sum(1 for e in events if e.event_type == t))
    return prof


def build_signature(events: list[Event], windows: list[FeatureWindow], baseline: Baseline) -> dict:
    return {"sequence": event_sequence(events), "profile": deviation_profile(windows, baseline, events)}


def _lcs(a: list[str], b: list[str]) -> int:
    dp = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i, x in enumerate(a):
        for j, y in enumerate(b):
            dp[i + 1][j + 1] = dp[i][j] + 1 if x == y else max(dp[i][j + 1], dp[i + 1][j])
    return dp[-1][-1]


def sequence_similarity(a: list[str], b: list[str]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return 2.0 * _lcs(a, b) / (len(a) + len(b))


def profile_similarity(p: dict[str, float], q: dict[str, float]) -> float:
    keys = sorted(set(p) | set(q))
    if not keys:
        return 0.0
    # signed log compression so one huge z does not dominate
    def comp(v: float) -> float:
        return math.copysign(math.log1p(abs(v)), v)

    a = np.array([comp(p.get(k, 0.0)) for k in keys])
    b = np.array([comp(q.get(k, 0.0)) for k in keys])
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    if na == 0 or nb == 0:
        return 0.0
    return float(max(0.0, a @ b / (na * nb)))


def signature_similarity(s1: dict, s2: dict) -> float:
    return 0.5 * sequence_similarity(s1.get("sequence", []), s2.get("sequence", [])) + \
        0.5 * profile_similarity(s1.get("profile", {}), s2.get("profile", {}))
