"""Per-sample validation. Invalid values are set to None and flagged (never silently 'fixed')."""

from __future__ import annotations

import math

from ..config import Config
from ..schema import Q_MISSING, Q_OUT_OF_RANGE, Q_SENSOR_ERROR, Sample


class Validator:
    def __init__(self, cfg: Config):
        self.limits = {
            ch: (spec.get("valid_min", -math.inf), spec.get("valid_max", math.inf))
            for ch, spec in cfg.channels.items()
        }
        self.optional = {ch for ch, spec in cfg.channels.items() if spec.get("optional")}
        self.stats = {"samples": 0, "invalid_values": 0}

    def validate(self, s: Sample) -> Sample:
        self.stats["samples"] += 1
        flags: dict[str, int] = {}
        for ch, (lo, hi) in self.limits.items():
            v = s.values.get(ch)
            if v is None or (isinstance(v, float) and math.isnan(v)):
                s.values[ch] = None
                if ch not in self.optional:
                    flags[ch] = Q_MISSING | (s.flags & Q_SENSOR_ERROR)
                    self.stats["invalid_values"] += 1
                continue
            if not (lo <= v <= hi):
                s.values[ch] = None
                flags[ch] = Q_OUT_OF_RANGE
                self.stats["invalid_values"] += 1
        s.channel_flags = flags
        return s
