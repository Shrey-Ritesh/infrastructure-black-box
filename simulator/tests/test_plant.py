"""Integrated plant, scenarios, commands, determinism and the simulation-only boundary."""

import json
from collections import Counter

import pytest

from steelsim.core.config import list_scenarios, load_plant_config
from steelsim.io.commands import CommandProcessor
from steelsim.io.publishers import JsonlPublisher, MemoryPublisher
from steelsim.plant.plant import Plant
from steelsim.runner import run
from steelsim.scenarios.engine import Scenario, ScenarioRunner
from steelsim.validate import validate_file


@pytest.fixture(scope="module")
def plant_run():
    msgs = []
    p = Plant(load_plant_config(), seed=3, emit=msgs.append, warmup_s=1800)
    p.warmup()
    p.run(3 * 3600)
    return p, msgs


def test_material_flows_through_all_units(plant_run):
    p, msgs = plant_run
    ev = Counter(m["event"] for m in msgs if m["schema"] == "steelsim.event/1")
    for name in ("tap_end", "ladle_arrived", "ladle_to_caster", "ladle_open", "slab_cut", "slab_charged",
                 "slab_discharged", "coil_complete", "lab_result", "alloy_added"):
        assert ev[name] > 0, name
    s = p.summary()
    assert s["heats_tapped"] >= 3
    assert s["coils"] >= 15
    # caster keeps casting (no sequence break) over the run
    assert ev["cast_end"] == 0


def test_coils_trace_back_to_heats(plant_run):
    _, msgs = plant_run
    cut = {m["data"]["slab_id"]: m["material"]["heat_id"] for m in msgs if m.get("event") == "slab_cut"}
    coils = [m for m in msgs if m.get("event") == "coil_complete"]
    traced = [c for c in coils if c["material"]["slab_id"] in cut]
    for c in traced:
        assert c["material"]["heat_id"] == cut[c["material"]["slab_id"]]


def test_every_unit_publishes_and_messages_are_well_formed(plant_run):
    _, msgs = plant_run
    units = {m["unit"] for m in msgs if m["schema"] == "steelsim.telemetry/1"}
    assert units == {"eaf", "lf", "caster", "reheat", "mill", "utilities"}
    for m in msgs[:5000]:
        json.dumps(m)
        if m["schema"] == "steelsim.telemetry/1":
            assert m["seq"] >= 1
            for sv in m["signals"].values():
                assert sv["q"] in ("good", "bad", "missing", "stale")


def test_simulation_only_no_judgement_in_stream(plant_run):
    """The simulator must not detect, label or alarm. No such fields or event names anywhere."""
    _, msgs = plant_run
    banned = ("alarm", "anomal", "fault", "label", "diagnos", "warning", "ground_truth")
    for m in msgs:
        text = json.dumps(m).lower()
        for b in banned:
            assert b not in text, (b, m)


def test_same_seed_is_byte_identical(tmp_path):
    def once(path):
        pub = JsonlPublisher(path)
        p = Plant(load_plant_config(), seed=9, emit=pub.publish, warmup_s=300)
        p.warmup()
        p.run(900)
        pub.close()
        return path.read_bytes()

    a = once(tmp_path / "a.jsonl")
    b = once(tmp_path / "b.jsonl")
    assert a == b and len(a) > 10000


def test_scenario_set_ramp_maintenance_and_separate_log():
    sc = Scenario.from_dict({
        "scenario": "t", "duration": "1h",
        "conditions": [
            {"at": "00:01", "set": "caster.casting_speed_sp_mpm", "value": 0.8},
            {"at": "00:02", "ramp": "caster.spray_zone3.nozzle_capacity", "to": 0.5, "over": "10m"},
            {"at": "00:20", "maintenance": "caster.spray_zone3"},
            {"every": "15m", "start": "00:00", "set": "plant.hot_charge_ratio", "value": [0.2, 0.8]},
        ]})
    tele, log = [], []
    p = Plant(load_plant_config(), seed=1, emit=tele.append, scenario_emit=log.append, warmup_s=0)
    ScenarioRunner(p, sc)
    p.run(600)
    assert p.caster.cond["casting_speed_sp_mpm"] == 0.8
    assert 0.5 < p.caster.cond["spray_zone3.nozzle_capacity"] < 1.0
    p.run(900)
    assert p.caster.cond["spray_zone3.nozzle_capacity"] == 1.0          # restored by maintenance
    actions = [e["action"] for e in log]
    assert actions[0] == "scenario_start"
    assert {"set", "ramp", "ramp_complete", "maintenance"} <= set(actions)
    assert all(m["schema"] != "steelsim.scenario/1" for m in tele)     # never on the telemetry stream


def test_all_scenario_files_parse_and_targets_exist():
    names = list_scenarios()
    assert len(names) >= 10
    p = Plant(load_plant_config(), seed=0)
    for n in names:
        sc = Scenario.load(n)
        cfg = sc.merged_config(load_plant_config())
        for a in sc.actions:
            if a.kind == "maintenance":
                continue
            p.get_param(a.target)     # raises if the target does not exist


def test_commands_validated_applied_and_acknowledged():
    tele = []
    p = Plant(load_plant_config(), seed=2, emit=tele.append, warmup_s=0)
    p.publishing = True
    cp = CommandProcessor(p)
    cp.submit({"cmd_id": "ok", "target": "caster.casting_speed_sp_mpm", "value": 0.8})
    cp.submit({"cmd_id": "lim", "target": "caster.casting_speed_sp_mpm", "value": 3.0})
    cp.submit({"cmd_id": "nope", "target": "eaf.panel1.leak_fraction", "value": 0.5})
    cp.submit({"cmd_id": "mnt", "action": "maintenance", "target": "caster.sen", "duration_s": 30})
    cp.submit({"cmd_id": "bool", "target": "utilities.cw_pump3", "value": True})
    p.run(120)
    acks = {}
    for m in tele:
        if m["schema"] == "steelsim.command_ack/1":
            acks.setdefault(m["cmd_id"], []).append(m["status"])
    assert acks["ok"] == ["accepted", "applied"]
    assert acks["lim"] == ["rejected"]
    assert acks["nope"] == ["rejected"]
    assert acks["mnt"] == ["accepted", "applied"]
    assert acks["bool"] == ["accepted", "applied"]
    assert p.caster.cond["casting_speed_sp_mpm"] == 0.8
    assert p.utilities.cond["cw_pump3"] is True
    p.run(300)
    sp = [m["signals"]["casting_speed_mpm"] for m in tele[-3000:]
          if m["schema"] == "steelsim.telemetry/1" and "casting_speed_mpm" in m["signals"]]
    assert sp[-1]["sp"] == 0.8 and sp[-1]["v"] < 0.9


def test_runner_and_validate(tmp_path):
    out = tmp_path / "q.jsonl"
    res = run("quick_check", duration="20m", outputs=[f"jsonl://{out}"], scenario_log_path=str(tmp_path / "q.scen.jsonl"),
              warmup="20m", progress=False)
    assert res.summary["sim_hours"] == pytest.approx(40 / 60, abs=0.01)
    rep = validate_file(out)
    assert rep.rows and "messages" in rep.notes[0]
