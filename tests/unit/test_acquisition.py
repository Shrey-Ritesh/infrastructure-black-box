import json

from ibb.acquisition.packet import PacketParser, parse_packet_line
from ibb.acquisition.simulator import SCENARIOS, ScenarioSpec, simulate_run
from ibb.acquisition.sources import csv_replay, write_csv
from ibb.schema import Q_SEQ_GAP, Q_SENSOR_ERROR, Q_TIME_JUMP


def _line(seq, t_ms, **kw):
    d = {"asset": "motor-01", "seq": seq, "t_ms": t_ms, "vib_rms": 0.2, "vib_peak": 0.3, "current_a": 0.8,
         "temp_c": 35.0, "rpm": 3000, "flow_lpm": None, "flags": 0}
    d.update(kw)
    return json.dumps(d)


def test_parse_ignores_debug_lines():
    assert parse_packet_line("# booting") is None
    assert parse_packet_line("{bad json") is None
    assert parse_packet_line(_line(1, 100))["seq"] == 1


def test_parser_anchors_time_and_flags_gaps_and_reboots():
    clock = iter([1000.0, 2000.0]).__next__
    p = PacketParser("motor-01", clock=clock)
    a = p.parse(_line(0, 5000))
    b = p.parse(_line(1, 5100))
    c = p.parse(_line(5, 5500))
    assert a.ts == 1000.0 and abs(b.ts - 1000.1) < 1e-9
    assert c.flags & Q_SEQ_GAP and p.dropped_packets == 3
    d = p.parse(_line(0, 10))  # ESP32 rebooted: millis() restarted
    assert d.flags & Q_TIME_JUMP and d.ts == 2000.0


def test_parser_error_flag():
    s = PacketParser("motor-01").parse(_line(0, 0, temp_c=None, err=1))
    assert s.values["temp_c"] is None and s.flags & Q_SENSOR_ERROR


def test_simulator_reproducible_and_labelled():
    for lab in SCENARIOS:
        s1, t1 = simulate_run(ScenarioSpec(lab, seed=3, duration_s=120, onset_s=30, ramp_s=30))
        s2, _ = simulate_run(ScenarioSpec(lab, seed=3, duration_s=120, onset_s=30, ramp_s=30))
        assert len(s1) == 1200 and t1["label"] == lab
        assert s1[500].values == s2[500].values


def test_sensor_fault_variants():
    s, t = simulate_run(ScenarioSpec("sensor_fault", variant="frozen_temp", seed=1, duration_s=120, onset_s=30))
    temps = {x.values["temp_c"] for x in s[400:]}
    assert len(temps) == 1
    s, t = simulate_run(ScenarioSpec("sensor_fault", variant="current_dropout", seed=1, duration_s=120, onset_s=30))
    assert any(x.values["current_a"] is None for x in s[400:])


def test_csv_roundtrip(tmp_path):
    s, _ = simulate_run(ScenarioSpec("normal", seed=1, duration_s=10))
    write_csv(s, tmp_path / "r.csv")
    back = list(csv_replay(tmp_path / "r.csv"))
    assert len(back) == len(s) and abs(back[5].values["rpm"] - s[5].values["rpm"]) < 1e-6


def test_raw_log_replay_keeps_host_time():
    from ibb.acquisition.sources import _with_host_ts

    logged = _with_host_ts(_line(0, 5000))
    obj = json.loads(logged)
    assert obj["host_ts"] > 1e9
    p = PacketParser("motor-01", clock=lambda: 0.0)
    s0 = p.parse(json.dumps({**obj}))
    s1 = p.parse(_line(1, 5100))
    assert s0.ts == obj["host_ts"] and abs(s1.ts - obj["host_ts"] - 0.1) < 1e-6
