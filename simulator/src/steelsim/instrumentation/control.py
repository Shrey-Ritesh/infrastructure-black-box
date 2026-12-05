"""Controllers and actuators."""

from __future__ import annotations

import math


class PID:
    """Parallel-form PID.

    * derivative on measurement (no kick on setpoint change)
    * anti-windup by conditional integration (integral frozen while saturated in the same direction)
    * output clamp and optional output rate limit
    * manual mode with bumpless transfer back to auto
    ``direct=False`` means a reverse-acting loop (output rises when PV is above SP, e.g. cooling).
    """

    def __init__(self, kp: float, ki: float = 0.0, kd: float = 0.0, out_min: float = 0.0,
                 out_max: float = 100.0, rate_limit: float | None = None, direct: bool = True,
                 out0: float | None = None):
        self.kp, self.ki, self.kd = kp, ki, kd
        self.out_min, self.out_max = out_min, out_max
        self.rate_limit = rate_limit
        self.sign = 1.0 if direct else -1.0
        self.out = out0 if out0 is not None else out_min
        self.integral = self.out
        self._last_pv: float | None = None
        self.auto = True

    def set_manual(self, value: float) -> None:
        self.auto = False
        self.out = min(max(value, self.out_min), self.out_max)

    def set_auto(self) -> None:
        self.auto = True
        self.integral = self.out  # bumpless
        self._last_pv = None

    def reset(self, out: float) -> None:
        self.out = min(max(out, self.out_min), self.out_max)
        self.integral = self.out
        self._last_pv = None

    def update(self, sp: float, pv: float, dt: float) -> float:
        if not self.auto:
            self._last_pv = pv
            return self.out
        err = self.sign * (sp - pv)
        d = 0.0
        if self._last_pv is not None and dt > 0 and self.kd:
            d = -self.sign * self.kd * (pv - self._last_pv) / dt
        self._last_pv = pv
        new_int = self.integral + self.ki * err * dt
        raw = self.kp * err + new_int + d
        if (raw > self.out_max and err > 0) or (raw < self.out_min and err < 0):
            raw = self.kp * err + self.integral + d  # freeze integral
        else:
            self.integral = new_int
        out = min(max(raw, self.out_min), self.out_max)
        if self.rate_limit is not None and dt > 0:
            max_step = self.rate_limit * dt
            limited = min(max(out, self.out - max_step), self.out + max_step)
            if limited != out:  # back-calculate so the integral does not wind up while rate-limited
                self.integral = limited - self.kp * err - d
            out = limited
        self.out = out
        return out


class Valve:
    """Position follows the command with a finite stroke time and a deadband."""

    def __init__(self, stroke_time: float = 10.0, deadband: float = 0.5, pos: float = 0.0,
                 characteristic: str = "linear", rangeability: float = 30.0):
        self.stroke_time = max(stroke_time, 1e-3)
        self.deadband = deadband
        self.pos = pos
        self.characteristic = characteristic
        self.R = rangeability

    def update(self, cmd: float, dt: float) -> float:
        cmd = min(max(cmd, 0.0), 100.0)
        err = cmd - self.pos
        if abs(err) > self.deadband:
            step = 100.0 / self.stroke_time * dt
            self.pos += max(-step, min(step, err))
        return self.pos

    def flow_fraction(self) -> float:
        x = self.pos / 100.0
        if self.characteristic == "equal_percentage":
            return 0.0 if x <= 0 else self.R ** (x - 1.0)
        return x


class RampLimiter:
    def __init__(self, rate: float, value: float = 0.0):
        self.rate = rate
        self.value = value

    def update(self, target: float, dt: float) -> float:
        step = self.rate * dt
        self.value += max(-step, min(step, target - self.value))
        return self.value


class FirstOrder:
    def __init__(self, tau: float, value: float = 0.0):
        self.tau = tau
        self.value = value

    def update(self, target: float, dt: float) -> float:
        if self.tau <= 0:
            self.value = target
        else:
            self.value += (1.0 - math.exp(-dt / self.tau)) * (target - self.value)
        return self.value
