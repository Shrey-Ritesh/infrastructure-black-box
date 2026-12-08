"""Incident signatures and similarity for retrieving past cases.

Signature = ordered first occurrence of each event type + how far each one went past its limit.
Similarity = half longest-common-subsequence of the order, half cosine of the (log-compressed) strengths.
"""

from __future__ import annotations

import math

from ..schema import Event


def build_signature(events: list[Event]) -> dict:
    seq: list[str] = []
    profile: dict[str, float] = {}
    for e in sorted(events, key=lambda e: (e.start_time, e.event_id or 0)):
        if e.event_type not in profile:
            seq.append(e.event_type)
        profile[e.event_type] = max(profile.get(e.event_type, 0.0), round(float(e.score), 3))
    return {"sequence": seq, "profile": profile}


def _lcs(a: list[str], b: list[str]) -> int:
    dp = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i, x in enumerate(a):
        for j, y in enumerate(b):
            dp[i + 1][j + 1] = dp[i][j] + 1 if x == y else max(dp[i][j + 1], dp[i + 1][j])
    return dp[-1][-1]


def signature_similarity(s1: dict, s2: dict) -> float:
    a, b = s1["sequence"], s2["sequence"]
    if not a or not b:
        return 0.0
    p = {k: math.log1p(v) for k, v in s1["profile"].items()}
    q = {k: math.log1p(v) for k, v in s2["profile"].items()}
    norm = math.sqrt(sum(v * v for v in p.values()) * sum(v * v for v in q.values()))
    cos = sum(v * q.get(k, 0.0) for k, v in p.items()) / norm if norm else 0.0
    return 0.5 * 2.0 * _lcs(a, b) / (len(a) + len(b)) + 0.5 * cos
