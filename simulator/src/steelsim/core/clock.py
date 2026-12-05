"""Simulated clock.

Physics advances in fixed steps of ``dt`` simulated seconds. ``speed`` couples simulated time to
wall-clock time (1 = real time, 60 = one simulated minute per real second, 0 = as fast as possible).
"""

from __future__ import annotations

import time
from datetime import datetime, timezone


def parse_duration(text: str | float | int) -> float:
    """'90', '90s', '15m', '8h', '2d', '1h30m' -> seconds."""
    if isinstance(text, (int, float)):
        return float(text)
    s = str(text).strip().lower()
    if not s:
        raise ValueError("empty duration")
    total, num = 0.0, ""
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    for ch in s:
        if ch.isdigit() or ch == ".":
            num += ch
        elif ch in units:
            if not num:
                raise ValueError(f"bad duration: {text!r}")
            total += float(num) * units[ch]
            num = ""
        elif ch in " _":
            continue
        else:
            raise ValueError(f"bad duration: {text!r}")
    if num:
        total += float(num)
    return total


def parse_clock_time(text: str | float | int) -> float:
    """Scenario time 'HH:MM' or 'HH:MM:SS' (from scenario start) or a duration -> seconds."""
    if isinstance(text, (int, float)):
        return float(text)
    s = str(text).strip()
    if ":" in s:
        parts = [float(p) for p in s.split(":")]
        while len(parts) < 3:
            parts.append(0.0)
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    return parse_duration(s)


def parse_start(text: str | None) -> float:
    if text is None:
        return datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc).timestamp()
    s = str(text).replace("Z", "+00:00")
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def iso(ts: float) -> str:
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


class SimClock:
    def __init__(self, dt: float = 0.5, start_ts: float | None = None, speed: float = 0.0):
        if dt <= 0:
            raise ValueError("dt must be positive")
        self.dt = float(dt)
        self.start_ts = parse_start(None) if start_ts is None else float(start_ts)
        self.speed = float(speed)
        self.t = 0.0          # simulated seconds since start
        self.steps = 0
        self._wall0: float | None = None

    @property
    def ts(self) -> float:
        """Absolute simulated epoch timestamp."""
        return self.start_ts + self.t

    def advance(self) -> None:
        self.steps += 1
        self.t = self.steps * self.dt  # no float accumulation drift
        if self.speed > 0:
            if self._wall0 is None:
                self._wall0 = time.monotonic() - self.t / self.speed
            target = self._wall0 + self.t / self.speed
            delay = target - time.monotonic()
            if delay > 0:
                time.sleep(delay)

    def hour_of_day(self) -> float:
        return (self.ts % 86400) / 3600.0
