import pytest

from ibb.detection.baseline import Baseline
from ibb.detection.events import EventDetector, check_rule
from ibb.features.indicators import Aggregator
from ibb.investigation_tools.knowledge import CAUSES, FAULT_KB, causes_for, propose_fix
from ibb.schema import UNITS, Event, FeatureWindow


def test_check_rule_score_is_one_at_the_limit():
    assert check_rule({"direction": "low", "ratio": 0.85}, 85.0, 100.0)[1] == pytest.approx(1.0)
    assert check_rule({"direction": "high", "ratio": 1.4}, 1.2, 1.0)[1] == pytest.approx(0.5)
    assert check_rule({"direction": "low", "delta": 0.25}, 0.1, 0.35)[1] == pytest.approx(1.0)
    assert check_rule({"direction": "low", "abs": 9}, 8.0, None)[1] > 1 > check_rule({"direction": "low", "abs": 9}, 20.0, None)[1]
    assert check_rule({"direction": "high", "ratio": 1.4}, 1.2, None) is None


def _win(i, features=None, frozen=()):
    return FeatureWindow(i, "x", "steel01/lf", i * 60.0, (i + 1) * 60.0, {}, features or {}, {"frozen": list(frozen), "missing": {}})


def test_persistence_gaps_and_clearing(cfg):
    det = EventDetector(cfg.thresholds, Baseline(normal={"argon_resistance": 6.0}), "x", "steel01/lf")
    high, ok, off = {"argon_resistance": 12.0}, {"argon_resistance": 6.0}, {}
    seq = [high, high, off, high, high]                 # argon off in the middle neither counts nor clears
    assert not any(det.process(_win(i, f)) for i, f in enumerate(seq))
    (ev, new), = det.process(_win(5, high))
    assert new and ev.event_type == "argon_resistance_high" and ev.start_time == 0.0
    for i in range(6, 11):
        det.process(_win(i, ok))
    assert ev.end_time == 360.0 and not det.active_events()


def test_frozen_signal_needs_to_be_unusual_and_isolated(cfg):
    det = EventDetector(cfg.thresholds, Baseline(steady=["a", "b", "c", "d"]), "x", "steel01/lf")
    for i in range(10):
        det.process(_win(i, frozen=["a", "normally_flat"]))
    assert [e.component for e in det.active_events()] == ["a"]
    det = EventDetector(cfg.thresholds, Baseline(steady=["a", "b", "c", "d"]), "x", "steel01/lf")
    for i in range(10):
        det.process(_win(i, frozen=["a", "b", "c", "d"]))       # whole unit stopped
    assert not det.active_events()


def test_aggregator_windows_quality_and_lost_messages():
    agg, out = Aggregator("x"), []
    for i in range(0, 122, 2):
        if i == 10:
            continue
        out += agg.push({"schema": "steelsim.telemetry/1", "ts": f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}.000Z", "seq": i // 2,
                         "plant": "steel01", "unit": "eaf", "equipment": "eaf1", "material": {}, "signals": {
                             "panel_1_flow_in_m3h": {"v": 90.0 + i % 4, "q": "good"},
                             "panel_1_flow_out_m3h": {"v": 80.0, "q": "good"},
                             "offgas_h2_pct": {"v": None, "q": "missing"}}})
    assert len(out) == 2 and agg.lost_messages == 1
    w = out[1]
    assert w.asset_id == "steel01/eaf" and w.features["panel_water_loss.p1"] == pytest.approx(11.0)
    assert w.quality == {"frozen": ["panel_1_flow_out_m3h"], "missing": {"offgas_h2_pct": 1.0}}


def test_knowledge_base_matches_rules_and_simulator_accepts_every_fix(cfg):
    from steelsim.core.config import load_plant_config
    from steelsim.io.commands import CommandProcessor
    from steelsim.plant.plant import Plant

    plant = Plant(load_plant_config(), seed=0)
    cp = CommandProcessor(plant)
    comp = {"panel_water_leak": "p7", "spray_nozzle_blockage": "z3", "mould_water_restriction": "left", "burner_outage": "soak",
            "mill_bearing_wear": "f2", "cooling_pump_wear": "pump1", "sensor_fault": "tundish_temp_c"}
    assert all(causes_for(u) for u in UNITS)
    for cause in CAUSES:
        kb = FAULT_KB[cause]
        unit = "caster" if cause == "sensor_fault" else kb["units"][0]
        known = set().union(*(cfg.thresholds["rules"][u] for u in kb["units"])) | {"sensor_frozen", "sensor_dropout"}
        assert set(kb["expected"]) <= known, cause
        lead = max(kb["expected"], key=kb["expected"].get)
        ev = Event(1, f"steel01/{unit}", "x", 0, None, lead, comp.get(cause, ""), "", 0, 0, 0, "", 1.0, "warning")
        fix = propose_fix(cause, unit, [ev])
        assert fix["commands"], cause
        for c in fix["commands"]:
            assert cp.validate(c) is None, c
            if c.get("action") == "maintenance":
                plant.maintenance(c["target"])
