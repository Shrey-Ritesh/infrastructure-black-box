"""Each plant unit standalone, against typical operating values (docs/PHYSICS.md §10)."""

import numpy as np
import pytest

from steelsim.plant.ladles import LadleFleet
from steelsim.plant.material import Heat, Ladle, cold_slab
from steelsim.testing import Harness
from steelsim.units.caster import Caster
from steelsim.units.eaf import ElectricArcFurnace
from steelsim.units.lf import LadleFurnace
from steelsim.units.mill import HotStripMill, thickness_schedule
from steelsim.units.reheat import ReheatFurnace
from steelsim.units.utilities import wet_bulb


@pytest.fixture(scope="module")
def furnace_and_mill():
    h = Harness(seed=2)
    n = [0]

    def supply():
        n[0] += 1
        return cold_slab(f"S{n[0]}", "SAE1008", 30, h.clock.t)

    mill = HotStripMill(h.ctx, {})
    fur = ReheatFurnace(h.ctx, {}, supplier=supply, can_discharge=mill.ready, on_discharge=mill.receive)
    h.add(fur)
    h.add(mill)
    fur.preload(lambda i: cold_slab(f"P{i}", "SAE1008", 30, 0))
    h.run(4 * 3600)
    return h, fur, mill


def test_reheat_discharge_temperatures(furnace_and_mill):
    h, fur, _ = furnace_and_mill
    ev = h.events("slab_discharged")[6:]
    temps = [e["data"]["surface_temp_c"] for e in ev]
    assert len(ev) > 10
    assert 1195 <= np.mean(temps) <= 1255
    gj_t = fur.fuel_total_nm3 * 35.8e-3 / fur.discharged_t
    assert 0.9 <= gj_t <= 1.8
    p = np.array(h.series("furnace_pressure_pa")[-2000:])
    assert abs(p.mean() - 8.0) < 2.0


def test_mill_temperatures_and_mass(furnace_and_mill):
    h, fur, mill = furnace_and_mill
    assert mill.coils >= 20
    assert mill.rolled_t == pytest.approx(fur.discharged_t)
    fdt = [m["signals"]["finish_temp_c"]["v"] for m in h.messages
           if m.get("unit") == "mill" and "finish_temp_c" in m.get("signals", {}) and m["signals"]["finish_temp_c"]["q"] == "good"]
    ct = [m["signals"]["coil_temp_c"]["v"] for m in h.messages
          if m.get("unit") == "mill" and "coil_temp_c" in m.get("signals", {}) and m["signals"]["coil_temp_c"]["q"] == "good"]
    assert 850 <= np.median(fdt) <= 910
    assert 570 <= np.median(ct) <= 630


def test_thickness_schedule_reaches_target():
    h = thickness_schedule(35.0, 3.0)
    assert h[-1] == pytest.approx(3.0, rel=1e-3)
    assert all(np.diff(h) < 0)


def test_caster_level_shell_and_throughput():
    h = Harness(seed=3)
    last = [-1e9]
    n = [0]

    def nxt():
        if h.clock.t - last[0] < 3000:
            return None
        last[0] = h.clock.t
        n[0] += 1
        return Ladle(f"L{n[0]}", heat=Heat(f"H{n[0]}", "SAE1008", 100.0, 1575.0, {}))

    slabs = []
    c = h.add(Caster(h.ctx, {}, next_ladle=nxt, on_slab=slabs.append))
    c.warm_start(Ladle("L0", heat=Heat("H0", "SAE1008", 60.0, 1575.0, {})))
    h.run(2 * 3600)
    lvl = np.array(h.series("mould_level_mm")[1000:])
    assert lvl.std() < 3.0
    shell = np.median(h.series("shell_thickness_mm_exit"))
    assert 10 <= shell <= 25
    ml = np.median(h.series("metallurgical_length_m"))
    assert 10 <= ml <= 25
    dT = np.median(h.series("mould_water_dt_c_fixed"))
    assert 4.5 <= dT <= 10
    # throughput = width * thickness * speed * density
    t_cast = sum(s.mass_t for s in slabs)
    assert t_cast == pytest.approx(len(slabs) * 10 * 1.25 * 0.2 * 7.8)
    assert len(slabs) >= 9


def test_superheat_is_continuous_through_grade_change():
    h = Harness(seed=3)
    heats = [Heat("H1", "SAE1008", 100.0, 1575.0, {})]
    c = h.add(Caster(h.ctx, {}, next_ladle=lambda: Ladle("L1", heat=heats.pop()) if heats else None))
    c.warm_start(Ladle("L0", heat=Heat("H0", "SAE1045", 10.0, 1538.0, {})))
    assert c.liquidus == 1495.0
    h.run(50 * 60)
    assert c.grade_name == "SAE1008"
    sh = np.array([x for x in h.series("superheat_c") if x is not None])
    assert np.abs(np.diff(sh)).max() < 1.0      # no step when the new ladle opens (was -37 °C)
    assert sh.min() > 0.0
    assert c.liquidus == pytest.approx(1532.0, abs=4.0)


def test_ladle_temperature_drop_while_pouring():
    fleet = LadleFleet(1, np.random.default_rng(0))
    lad = fleet.ladles[0]
    lad.lining_temp_c, lad.location = 1110.0, "casting"
    lad.heat = Heat("H1", "SAE1008", 103.0, 1585.0, {})
    n = 55 * 12                                     # 55 min pour in 5 s steps
    temps = []
    for i in range(n):
        lad.heat.mass_t = 103.0 * (1 - i / n)
        fleet.step(5.0, i * 5.0, 25.0)
        temps.append(lad.heat.temp_c)
    assert 15 <= 1585.0 - temps[-1] <= 30           # the LF aim allows 22 °C for this
    assert temps[-61] - temps[-1] < 4.0             # the last 5 min do not over-cool


def test_spray_restriction_raises_valve_and_pressure():
    h = Harness(seed=4)
    c = h.add(Caster(h.ctx, {}))
    c.warm_start(Ladle("L0", heat=Heat("H0", "SAE1008", 100.0, 1575.0, {})))
    h.run(600)
    v0, p0 = c.spray_valve[2].pos, c.true["spray_pressure_bar_z3"]
    c.set_param("spray_zone3.nozzle_capacity", 0.6)
    h.run(600)
    assert c.spray_valve[2].pos > v0 + 10
    assert c.true["spray_pressure_bar_z3"] > p0


def test_lf_heats_to_target_and_reports_lab_results():
    h = Harness(seed=5)
    fleet = LadleFleet(4, h.ctx.rng.get("fleet"))
    out = []
    lf = h.add(LadleFurnace(h.ctx, fleet, {}, on_dispatch=out.append))
    h.hooks.append(lambda dt: fleet.step(dt, h.clock.t, 30))
    lad = fleet.ready_for_tap(0)
    lad.heat = Heat("H1", "SAE1020", 100.0, 1560.0, {"C": 0.05, "Mn": 0.08, "Si": 0.01, "S": 0.025, "Al": 0.0})
    lf.arrive(lad)
    h.run(3600)
    assert out and out[0] is lad
    dips = [e["data"]["steel_temp_c"] for e in h.events("temp_dip")]
    assert abs(dips[-1] - lf.target_temp(lad)) < 10          # departure dip near the aim
    assert lad.heat.chem["Mn"] == pytest.approx(0.45, abs=0.04)
    assert lad.heat.chem["S"] < 0.015
    assert len(h.events("lab_result")) >= 2
    assert {e["data"]["material"] for e in h.events("alloy_added")} >= {"FeMn_HC", "FeSi75", "Al_wire"}


def test_eaf_heat_cycle_kpis():
    h = Harness(seed=6)
    n = [0]

    def ladle():
        n[0] += 1
        return Ladle(f"L{n[0]}")

    e = h.add(ElectricArcFurnace(h.ctx, {}, get_ladle=ladle))
    e.warm_start()
    h.run(4 * 3600)
    taps = [x["data"] for x in h.events("tap_end")]
    assert len(taps) >= 4
    ttt = [t["tap_to_tap_min"] for t in taps[1:]]
    assert 45 <= np.mean(ttt) <= 62
    assert 1615 <= np.mean([t["tap_temp_c"] for t in taps]) <= 1660
    assert 350 <= np.mean([t["kwh_per_t"] for t in taps]) <= 460
    phases = [x["data"]["to"] for x in h.events("phase_change")]
    for ph in ("charging", "bore_in", "melting", "refining", "tapping", "turnaround"):
        assert ph in phases


def test_eaf_scrap_mix_changes_energy():
    def run(mix):
        h = Harness(seed=7)
        e = h.add(ElectricArcFurnace(h.ctx, {}, get_ladle=lambda: Ladle("L")))
        e.cond["scrap_mix"] = mix
        e.warm_start()
        h.run(3 * 3600)
        return np.mean([x["data"]["kwh_per_t"] for x in h.events("tap_end")])

    base = run({"heavy": 0.5, "shredded": 0.5, "pig_iron": 0.0, "dri": 0.0})
    dri = run({"heavy": 0.3, "shredded": 0.2, "pig_iron": 0.0, "dri": 0.5})
    assert dri > base + 15


def test_wet_bulb():
    assert wet_bulb(20.0, 50.0) == pytest.approx(13.7, abs=0.3)
    assert wet_bulb(35.0, 40.0) < 35.0


def test_eaf_panel_water_shows_in_flows_and_offgas():
    h = Harness(seed=8)
    e = h.add(ElectricArcFurnace(h.ctx, {}, get_ladle=lambda: Ladle("L")))
    e.warm_start()
    h.run(1800)
    h2_before = np.mean(h.series("offgas_h2_pct")[-600:])
    e.set_param("panel7.leak_fraction", 0.08)
    h.run(1800)
    assert np.mean(h.series("offgas_h2_pct")[-600:]) > 3 * h2_before
    assert np.mean(h.series("panel_7_flow_out_m3h")[-200:]) < 0.95 * np.mean(h.series("panel_7_flow_in_m3h")[-200:])
