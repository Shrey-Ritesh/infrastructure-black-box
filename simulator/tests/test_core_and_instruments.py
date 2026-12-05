import math

import numpy as np
import pytest

from steelsim.core.clock import SimClock, iso, parse_clock_time, parse_duration
from steelsim.core.envelope import event, telemetry, topic_for
from steelsim.core.rng import RngFactory
from steelsim.instrumentation.control import PID, Valve
from steelsim.instrumentation.sensor import Sensor, make_spec


def test_parse_duration_and_clock_time():
    assert parse_duration("90") == 90
    assert parse_duration("15m") == 900
    assert parse_duration("1h30m") == 5400
    assert parse_duration("2d") == 172800
    assert parse_clock_time("02:30") == 9000
    assert parse_clock_time("00:00:30") == 30
    with pytest.raises(ValueError):
        parse_duration("abc")


def test_clock_advances_without_drift():
    c = SimClock(dt=0.1)
    for _ in range(10000):
        c.advance()
    assert c.t == pytest.approx(1000.0, abs=1e-9)
    assert iso(0.0) == "1970-01-01T00:00:00.000Z"


def test_rng_streams_are_independent_and_reproducible():
    a1 = RngFactory(5).get("x").random(3)
    a2 = RngFactory(5).get("x").random(3)
    f = RngFactory(5)
    f.get("new-sensor").random(100)          # creating another stream does not shift "x"
    a3 = f.get("x").random(3)
    assert np.allclose(a1, a2) and np.allclose(a1, a3)
    assert not np.allclose(a1, RngFactory(6).get("x").random(3))


def test_topics():
    t = telemetry(0, 1, "p", "caster", "strand1", {}, {})
    e = event(0, "p", "eaf", "eaf1", "tap_end")
    assert topic_for(t) == "plant/p/caster/strand1/telemetry"
    assert topic_for(e) == "plant/p/eaf/eaf1/events"


def _sensor(**kw):
    return Sensor("s", "u", make_spec("exact", **kw), np.random.default_rng(0))


def test_sensor_lag_reaches_63_percent_at_tau():
    s = _sensor(tau=10.0)
    s.read(0.0, 0.0)
    v, _ = s.read(100.0, 10.0)
    assert v == pytest.approx(100 * (1 - math.exp(-1)), rel=1e-6)


def test_sensor_range_quantisation_and_quality():
    s = _sensor(lo=0, hi=50, resolution=0.5)
    assert s.read(12.3, 0) == (12.5, "good")
    assert s.read(80.0, 1) == (50.0, "bad")
    assert s.read(None, 2) == (None, "missing")


def test_sensor_conditions_stuck_dropout_offset_and_recalibrate():
    s = _sensor()
    s.read(10.0, 0)
    s.set_condition("stuck", 1)
    assert s.read(99.0, 1)[0] == 10.0
    s.set_condition("stuck", 0)
    s.set_condition("offset", 2.0)
    assert s.read(10.0, 2)[0] == pytest.approx(12.0)
    s.set_condition("dropout", 1.0)
    assert s.read(10.0, 3) == (None, "missing")
    s.recalibrate()
    assert s.read(10.0, 4)[0] == pytest.approx(10.0)
    with pytest.raises(KeyError):
        s.set_condition("nonsense", 1)


def test_sensor_noise_statistics():
    s = Sensor("s", "u", make_spec("exact", sigma=2.0), np.random.default_rng(1))
    vals = np.array([s.read(100.0, i)[0] for i in range(4000)])
    assert vals.mean() == pytest.approx(100.0, abs=0.2)
    assert vals.std() == pytest.approx(2.0, rel=0.08)


def test_pid_settles_first_order_plant_without_windup():
    pid = PID(kp=2.0, ki=0.5, out_min=0, out_max=100)
    y, dt = 0.0, 0.1
    for _ in range(3000):
        u = pid.update(50.0, y, dt)
        y += (u - y) / 5.0 * dt          # tau 5 s, gain 1
    assert y == pytest.approx(50.0, abs=0.5)
    # saturate for a long time, then the loop must recover quickly (no wind-up)
    for _ in range(2000):
        pid.update(500.0, y, dt)
        y += (pid.out - y) / 5.0 * dt
    for _ in range(600):
        u = pid.update(50.0, y, dt)
        y += (u - y) / 5.0 * dt
    assert y == pytest.approx(50.0, abs=2.0)


def test_valve_respects_stroke_time():
    v = Valve(stroke_time=10.0, deadband=0.0, pos=0.0)
    v.update(100.0, 1.0)
    assert v.pos == pytest.approx(10.0)
    for _ in range(20):
        v.update(100.0, 1.0)
    assert v.pos == pytest.approx(100.0)
