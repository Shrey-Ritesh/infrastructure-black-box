"""Run every scenario end to end and check that each one produces the conditions it describes.

    python tools/scenario_matrix.py --workers 2 --report docs/SCENARIO_RESULTS.md
    python tools/scenario_matrix.py --only caster_spray_restriction reheat_burner_outage

For every scenario it checks:
  * the run completes, every unit publishes, material flows (heats tapped, coils rolled)
  * the generic plausibility checks of `steelsim validate` (reported, not all required for abnormal cases)
  * scenario-specific effects: the telemetry before/after each applied condition moves the way the physics says

These are developer checks of the simulator, not part of the telemetry.
"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from steelsim.core.config import list_scenarios  # noqa: E402
from steelsim.io.publishers import Publisher  # noqa: E402
from steelsim.runner import build, run  # noqa: E402
from steelsim.scenarios.engine import Scenario  # noqa: E402

H = 3600.0

# signals tracked for every scenario (unit, signal)
BASE = [("caster", "casting_speed_mpm"), ("caster", "superheat_c"), ("caster", "tundish_weight_t"),
        ("reheat", "flue_o2_pct"), ("utilities", "ambient_temp_c"), ("utilities", "ambient_rh_pct"),
        ("utilities", "cw_supply_temp_c"), ("mill", "exit_thickness_mm"), ("mill", "finish_temp_c")]

SPECIFIC = {
    "caster_spray_restriction": [("caster", "spray_valve_pct_z3"), ("caster", "spray_pressure_bar_z3"),
                                 ("caster", "spray_flow_lmin_z3"), ("caster", "strand_surface_temp_c_z3")],
    "reheat_burner_outage": [("reheat", "fuel_valve_pct_heating"), ("reheat", "zone_temp_c_heating_top"),
                             ("reheat", "fuel_flow_nm3h_heating")],
    "eaf_panel_water": [("eaf", "panel_7_flow_in_m3h"), ("eaf", "panel_7_flow_out_m3h"), ("eaf", "offgas_h2_pct")],
    "lf_porous_plug_wear": [("lf", "argon_pressure_bar"), ("lf", "argon_flow_nlmin")],
    "reheat_air_meter_error": [("reheat", "flue_co_ppm"), ("reheat", "air_flow_nm3h_soak"), ("reheat", "fuel_flow_nm3h_soak")],
    "instrument_conditions": [("caster", "tundish_temp_c"), ("eaf", "panel_4_water_out_c"), ("caster", "mould_level_mm")],
    "utilities_constrained": [("utilities", "cooling_tower_fans_running"), ("utilities", "cw_pump_2_pressure_bar"),
                              ("utilities", "cw_pump_2_current_a")],
    "equipment_wear_week": [("reheat", "recuperator_air_out_c"), ("reheat", "stack_temp_c"),
                            ("mill", "bearing_temp_c_f3"), ("mill", "stand_vibration_mms_f3"),
                            ("eaf", "shell_tc_3_c"), ("caster", "stopper_position_pct"), ("lf", "ladle_shell_temp_c_max")],
    "summer_high_output": [("reheat", "pace_tph")],
    "low_output_night": [("reheat", "pace_tph")],
}


class Collector(Publisher):
    """Streams the run and keeps only what the checks need (events + tracked signals + null counts)."""

    def __init__(self, tracked: list[tuple[str, str]]):
        self.tracked = set(tracked)
        self.series: dict[tuple[str, str], list[tuple[float, float | None]]] = defaultdict(list)
        self.events: list[dict] = []
        self.acks: list[dict] = []
        self.units: Counter = Counter()
        self.t0: float | None = None
        self.n = 0

    def publish(self, m: dict) -> None:
        self.n += 1
        ts = datetime.fromisoformat(m["ts"].replace("Z", "+00:00")).timestamp()
        if self.t0 is None:
            self.t0 = ts
        t = ts - self.t0
        sch = m["schema"]
        if sch.endswith("event/1"):
            self.events.append({"t": t, "unit": m["unit"], "event": m["event"], "data": m["data"], "material": m["material"]})
        elif sch.endswith("command_ack/1"):
            self.acks.append(m)
        elif sch.endswith("telemetry/1"):
            self.units[m["unit"]] += 1
            u = m["unit"]
            for name, sv in m["signals"].items():
                if (u, name) in self.tracked:
                    # values outside the instrument range (e.g. strip pyrometers with no strip) are kept as gaps
                    self.series[(u, name)].append((t, sv["v"] if sv["q"] != "bad" else None))

    # helpers -----------------------------------------------------------------
    def window(self, unit: str, sig: str, t0_h: float, t1_h: float, include_null=False) -> np.ndarray:
        pts = self.series.get((unit, sig), [])
        vals = [v for t, v in pts if t0_h * H <= t < t1_h * H and (include_null or v is not None)]
        return np.array(vals, dtype=object if include_null else float)

    def mean(self, unit, sig, a, b, nonzero=False) -> float:
        x = self.window(unit, sig, a, b)
        if nonzero:
            x = x[x > 0.5]
        return float(np.mean(x)) if len(x) else float("nan")

    def ev(self, name: str, unit: str | None = None) -> list[dict]:
        return [e for e in self.events if e["event"] == name and (unit is None or e["unit"] == unit)]


# ---------------------------------------------------------------------------------------------
def check(c: Collector, cond: bool, label: str, value: str = "") -> tuple[bool, str, str]:
    return (bool(cond), label, value)


def generic_checks(name: str, c: Collector, summary: dict, hours: float) -> list:
    out = []
    out.append(check(c, set(c.units) == {"eaf", "lf", "caster", "reheat", "mill", "utilities"},
                     "all 6 units publish", ",".join(sorted(c.units))))
    taps = c.ev("tap_end")
    exp_heats = max(0, int(hours) - 1)
    out.append(check(c, len(taps) >= exp_heats * 0.7, "heats tapped ≈ 1 per hour", f"{len(taps)} in {hours:g} h"))
    coils = c.ev("coil_complete")
    out.append(check(c, len(coils) >= hours * 4, "coils rolled ≥ 4 per hour", f"{len(coils)}"))
    breaks = len(c.ev("cast_end"))
    out.append(check(c, breaks <= max(1, hours / 24), "caster sequence breaks ≤ 1 per day", f"{breaks}"))
    banned = ("alarm", "anomal", "fault", "diagnos", "ground_truth")
    bad = [e["event"] for e in c.events if any(b in json.dumps(e).lower() for b in banned)]
    out.append(check(c, not bad, "no judgement words in the stream", f"{len(bad)} found"))
    return out


def specific_checks(name: str, c: Collector, ref: dict) -> list:
    k = []
    m = c.mean
    if name == "caster_spray_restriction":
        v0, v1, v2 = m("caster", "spray_valve_pct_z3", 0.5, 1.5), m("caster", "spray_valve_pct_z3", 4.0, 6.3), m("caster", "spray_valve_pct_z3", 7.0, 8.0)
        p0, p1 = m("caster", "spray_pressure_bar_z3", 0.5, 1.5), m("caster", "spray_pressure_bar_z3", 4.0, 6.3)
        f0, f1 = m("caster", "spray_flow_lmin_z3", 0.5, 1.5), m("caster", "spray_flow_lmin_z3", 5.0, 6.3)
        s1 = m("caster", "strand_surface_temp_c_z3", 5.0, 6.3)
        k += [check(c, v1 > v0 + 10, "zone-3 spray valve opens further as nozzles restrict", f"{v0:.0f}% → {v1:.0f}%"),
              check(c, p1 > p0 * 1.2, "zone-3 header pressure rises", f"{p0:.2f} → {p1:.2f} bar"),
              check(c, f1 < f0 * 0.97, "zone-3 flow falls once the valve saturates", f"{f0:.0f} → {f1:.0f} L/min"),
              check(c, s1 > ref["z3_surface_c"] + 4, "strand surface in zone 3 runs hotter than in the same run without the restriction",
                    f"{s1:.1f} vs {ref['z3_surface_c']:.1f} °C"),
              check(c, abs(v2 - v0) < 6, "valve back to normal after header cleaned", f"{v2:.0f}%")]
    elif name == "reheat_burner_outage":
        v0, v1, v2 = m("reheat", "fuel_valve_pct_heating", 0.5, 1.9), m("reheat", "fuel_valve_pct_heating", 2.5, 4.9), m("reheat", "fuel_valve_pct_heating", 6.5, 8.0)
        z0, z1 = m("reheat", "zone_temp_c_heating_top", 0.5, 1.9), m("reheat", "zone_temp_c_heating_top", 3.0, 4.9)
        f0, f1 = m("reheat", "fuel_flow_nm3h_heating", 0.5, 1.9), m("reheat", "fuel_flow_nm3h_heating", 3.0, 4.9)
        k += [check(c, v1 > v0 + 10, "heating-zone fuel valve opens further", f"{v0:.0f}% → {v1:.0f}%"),
              check(c, z1 < z0 - 5 or f1 < f0 * 0.95, "zone temperature or fuel delivered drops", f"{z0:.0f}→{z1:.0f} °C, {f0:.0f}→{f1:.0f} Nm³/h"),
              check(c, abs(v2 - v0) < 10, "valve back to normal after burners restored", f"{v2:.0f}%")]
    elif name == "eaf_panel_water":
        fi = m("eaf", "panel_7_flow_in_m3h", 3.4, 4.4)
        fo0, fo1 = m("eaf", "panel_7_flow_out_m3h", 1.0, 2.9), m("eaf", "panel_7_flow_out_m3h", 3.4, 4.4)
        fo2 = m("eaf", "panel_7_flow_out_m3h", 5.0, 6.0)
        h0, h1 = m("eaf", "offgas_h2_pct", 1.0, 2.9), m("eaf", "offgas_h2_pct", 3.4, 4.4)
        k += [check(c, fo1 < fi * 0.95 and fo0 > fi * 0.98, "panel 7 return flow below supply flow", f"in {fi:.1f}, out {fo0:.1f} → {fo1:.1f} m³/h"),
              check(c, h1 > h0 * 2, "off-gas H₂ rises", f"{h0:.2f} → {h1:.2f} %"),
              check(c, fo2 > fi * 0.98, "flows match again after repair", f"{fo2:.1f} m³/h")]
    elif name == "lf_porous_plug_wear":
        a = c.window("lf", "argon_pressure_bar", 0.0, 1.0); b = c.window("lf", "argon_pressure_bar", 8.0, 10.9)
        fa = c.window("lf", "argon_flow_nlmin", 0.0, 1.0); fb = c.window("lf", "argon_flow_nlmin", 8.0, 10.9)
        pa = float(np.mean(a[fa > 50] / fa[fa > 50])) if (fa > 50).any() else float("nan")
        pb = float(np.mean(b[fb > 50] / fb[fb > 50])) if (fb > 50).any() else float("nan")
        k += [check(c, pb > pa * 1.5, "argon back-pressure per unit flow rises", f"{pa*100:.2f} → {pb*100:.2f} bar per 100 NL/min")]
    elif name == "reheat_air_meter_error":
        o0, o1, o2 = m("reheat", "flue_o2_pct", 0.5, 1.9), m("reheat", "flue_o2_pct", 4.2, 6.9), m("reheat", "flue_o2_pct", 7.3, 8.0)
        co0, co1 = m("reheat", "flue_co_ppm", 0.5, 1.9), m("reheat", "flue_co_ppm", 4.2, 6.9)
        k += [check(c, o1 < o0 - 0.3, "flue O₂ falls though metered air/fuel ratio is unchanged", f"{o0:.2f} → {o1:.2f} %"),
              check(c, co1 > co0 * 2, "flue CO rises (air-starved soak zone)", f"{co0:.0f} → {co1:.0f} ppm"),
              check(c, abs(o2 - o0) < 0.3, "O₂ back after meter recalibration", f"{o2:.2f} %")]
    elif name == "instrument_conditions":
        tt = c.window("caster", "tundish_temp_c", 0.0, 8.0)
        sh = c.window("caster", "superheat_c", 0.0, 8.0)
        n = min(len(tt), len(sh))
        # tundish thermocouple vs the (unaffected) model superheat: offset grows ~4 °C/h from 01:00 to 07:00
        tser = c.series[("caster", "tundish_temp_c")]
        sser = c.series[("caster", "superheat_c")]
        from steelsim.core.steel import GRADES
        opens = sorted((e["t"], e["data"]["grade"]) for e in c.ev("ladle_open", "caster"))
        def liquidus_at(t):
            g = None
            for ot, og in opens:
                if ot <= t:
                    g = og
            return GRADES[g]["liquidus"] if g else None
        diffs = {}
        for (t, v), (_, s) in zip(tser, sser):
            liq = liquidus_at(t)
            # skip the tundish mixing period after a grade change (time constant ~15 min)
            if v is not None and s is not None and liq is not None and all(liquidus_at(t - b * 60.0) == liq for b in (15, 30, 45)):
                diffs.setdefault(int(t // H), []).append(v - s - liq)
        # a healthy thermocouple has ~0 offset, so no early baseline is needed (the first grade is not in the stream)
        d6, d7 = np.mean(diffs.get(6, [np.nan])), np.mean(diffs.get(7, [np.nan]))
        o2 = [v for t, v in c.series[("reheat", "flue_o2_pct")] if t > 3.1 * H and v is not None]
        o2_before = [v for t, v in c.series[("reheat", "flue_o2_pct")] if t < 2.9 * H and v is not None]
        p4_before = c.window("eaf", "panel_4_water_out_c", 1.0, 3.9, include_null=True)
        p4_after = c.window("eaf", "panel_4_water_out_c", 4.1, 8.0, include_null=True)
        miss_b = float(np.mean([v is None for v in p4_before])) if len(p4_before) else float("nan")
        miss_a = float(np.mean([v is None for v in p4_after])) if len(p4_after) else float("nan")
        l0, l1 = np.std(c.window("caster", "mould_level_mm", 2.0, 4.9)), np.std(c.window("caster", "mould_level_mm", 5.1, 8.0))
        k += [check(c, d6 > 15, "tundish thermocouple drifts (vs. unchanged process)", f"offset {d6:+.1f} °C in hour 6"),
              check(c, abs(d7) < 3, "drift gone after recalibration", f"offset {d7:+.1f} °C"),
              check(c, len(set(o2)) == 1 and len(set(o2_before)) > 10, "flue O₂ analyser frozen at one value", f"{len(set(o2))} distinct values after 03:00"),
              check(c, miss_a > 0.2 and miss_b < 0.02, "panel-4 thermocouple drops samples", f"missing {miss_b:.0%} → {miss_a:.0%}"),
              check(c, l1 > l0 * 1.25, "mould level signal noisier", f"σ {l0:.2f} → {l1:.2f} mm")]
    elif name == "utilities_constrained":
        fans = c.window("utilities", "cooling_tower_fans_running", 6.0, 12.0)
        cw0, cw1 = m("utilities", "cw_supply_temp_c", 0.0, 1.0), m("utilities", "cw_supply_temp_c", 8.0, 10.0)
        p0, p1 = m("utilities", "cw_pump_2_pressure_bar", 0.0, 2.9), m("utilities", "cw_pump_2_pressure_bar", 9.0, 12.0)
        k += [check(c, len(fans) and fans.max() == 2, "two cooling-tower fans out of service", f"{fans.max() if len(fans) else 'n/a'} running"),
              check(c, cw1 > cw0 + 2, "cooling-water supply temperature rises", f"{cw0:.1f} → {cw1:.1f} °C"),
              check(c, p1 < p0 - 0.3, "CW pump 2 discharge pressure falls with wear", f"{p0:.2f} → {p1:.2f} bar")]
    elif name == "equipment_wear_week":
        ra0, ra1 = m("reheat", "recuperator_air_out_c", 0, 12), m("reheat", "recuperator_air_out_c", 150, 168)
        st0, st1 = m("reheat", "stack_temp_c", 0, 12), m("reheat", "stack_temp_c", 150, 168)
        b0, b1 = m("mill", "bearing_temp_c_f3", 0, 12), m("mill", "bearing_temp_c_f3", 150, 168)
        vb0, vb1 = m("mill", "stand_vibration_mms_f3", 0, 12), m("mill", "stand_vibration_mms_f3", 150, 168)
        sh0, sh1 = m("eaf", "shell_tc_3_c", 0, 12), m("eaf", "shell_tc_3_c", 140, 168)
        stp_early = m("caster", "stopper_position_pct", 12.5, 14.0)
        stp_late = m("caster", "stopper_position_pct", 21.0, 23.4)
        stp_after = m("caster", "stopper_position_pct", 24.2, 25.5)
        k += [check(c, ra1 < ra0 - 20, "recuperator air preheat falls (fouling)", f"{ra0:.0f} → {ra1:.0f} °C"),
              check(c, st1 > st0 + 20, "stack temperature rises", f"{st0:.0f} → {st1:.0f} °C"),
              check(c, b1 > b0 + 3 and vb1 > vb0 * 1.3, "F3 bearing temperature and vibration rise", f"{b0:.1f}→{b1:.1f} °C, {vb0:.2f}→{vb1:.2f} mm/s"),
              check(c, sh1 > sh0 + 15, "EAF shell thermocouple 3 rises (hearth wear)", f"{sh0:.0f} → {sh1:.0f} °C"),
              check(c, stp_late > stp_early + 5 and stp_after < stp_late - 5, "stopper opens further as nozzle clogs, recovers after change",
                    f"{stp_early:.0f}% → {stp_late:.0f}% → {stp_after:.0f}%"),
              check(c, len(c.ev("electrode_addition")) > 0, "electrode additions happen over the week", f"{len(c.ev('electrode_addition'))}")]
    elif name == "high_dri_scrap":
        kwh = np.mean([e["data"]["kwh_per_t"] for e in c.ev("tap_end")])
        k += [check(c, kwh > ref.get("kwh_per_t", 440) + 15, "more electrical energy per tonne than with standard scrap", f"{kwh:.0f} vs {ref.get('kwh_per_t', 440):.0f} kWh/t")]
    elif name == "summer_high_output":
        k += [check(c, abs(m("caster", "casting_speed_mpm", 1, 12, nonzero=True) - 1.0) < 0.03, "casting at 1.0 m/min", f"{m('caster', 'casting_speed_mpm', 1, 12, nonzero=True):.2f}"),
              check(c, m("utilities", "ambient_temp_c", 0, 12) > 32, "hot ambient", f"{m('utilities', 'ambient_temp_c', 0, 12):.1f} °C"),
              check(c, m("reheat", "pace_tph", 0, 12) == 122, "furnace pace 122 t/h", f"{m('reheat', 'pace_tph', 0, 12):.0f}")]
    elif name == "low_output_night":
        th = c.window("mill", "exit_thickness_mm", 2, 12)
        k += [check(c, abs(m("caster", "casting_speed_mpm", 1, 12, nonzero=True) - 0.82) < 0.03, "casting at 0.82 m/min", f"{m('caster', 'casting_speed_mpm', 1, 12, nonzero=True):.2f}"),
              check(c, len(th) and np.median(th) > 4.5, "thicker products", f"median {np.median(th):.1f} mm")]
    elif name == "grade_change_day":
        g = defaultdict(set)
        for e in c.ev("heat_start"):
            g[int(e["t"] // (6 * H))].add(e["data"]["grade"])
        k += [check(c, g.get(1) == {"SAE1020"} and g.get(2) == {"SAE1045"}, "grade campaign follows the plan",
                    "; ".join(f"{i*6:02d}h:{','.join(sorted(v))}" for i, v in sorted(g.items())))]
    elif name == "cold_charge_day":
        ch = c.ev("slab_charged")
        hot = sum(1 for e in ch if e["data"]["hot_charge"])
        k += [check(c, hot == 0 and len(ch) > 50, "no hot-charged slabs", f"{hot}/{len(ch)} hot")]
    elif name == "hot_charge_day":
        ch = c.ev("slab_charged")[20:]
        hot = sum(1 for e in ch if e["data"]["hot_charge"])
        k += [check(c, hot / max(len(ch), 1) > 0.6, "most slabs hot-charged", f"{hot}/{len(ch)} hot")]
    elif name == "normal_monsoon":
        k += [check(c, m("utilities", "ambient_rh_pct", 0, 24) > 75, "humid", f"RH {m('utilities', 'ambient_rh_pct', 0, 24):.0f} %"),
              check(c, m("utilities", "cw_supply_temp_c", 0, 24) > ref.get("cw", 27) + 0.5, "warmer cooling water than a normal day",
                    f"{m('utilities', 'cw_supply_temp_c', 0, 24):.1f} vs {ref.get('cw', 27):.1f} °C")]
    elif name == "normal_winter":
        amb = c.window("utilities", "ambient_temp_c", 0, 24)
        k += [check(c, amb.max() - amb.min() > 10 and amb.mean() < 22, "cool with a large day/night swing", f"{amb.min():.1f}–{amb.max():.1f} °C")]
    return k


def run_one(name: str, duration: str | None = None) -> dict:
    tracked = BASE + SPECIFIC.get(name, [])
    col = Collector(tracked)
    t0 = time.time()
    try:
        res = run(name, duration=duration, outputs=[], extra_outputs=[col], progress=False)
        summary = res.summary
        err = None
    except Exception as e:  # report, do not hide
        import traceback
        summary, err = {}, traceback.format_exc()
    out = {"scenario": name, "wall_s": round(time.time() - t0, 1), "summary": summary, "error": err,
           "messages": col.n}
    if err:
        out["checks"] = [(False, "run completes", err.splitlines()[-1])]
        return out
    hours = summary["sim_hours"] - 1.0
    ref = {"kwh_per_t": 443.0, "cw": 27.5}
    if name == "caster_spray_restriction":
        # Steel temperature changes the surface by a few °C too, so compare with an identical run without the restriction.
        ctl = Collector([("caster", "strand_surface_temp_c_z3")])
        plant, _ = build(Scenario.load(name), outputs=[ctl])     # no ScenarioRunner, so no conditions are applied
        plant.warmup()
        plant.run(6.5 * H)
        ref["z3_surface_c"] = ctl.mean("caster", "strand_surface_temp_c_z3", 5.0, 6.3)
    out["checks"] = generic_checks(name, col, summary, hours) + specific_checks(name, col, ref)
    taps = col.ev("tap_end")
    out["kpis"] = {
        "tap_to_tap_min": round(float(np.mean([t["data"]["tap_to_tap_min"] for t in taps[1:] if t["data"]["tap_to_tap_min"]])), 1) if len(taps) > 1 else None,
        "kwh_per_t": round(float(np.mean([t["data"]["kwh_per_t"] for t in taps])), 0) if taps else None,
        "superheat_p50": round(float(np.median(col.window("caster", "superheat_c", 0, 1e6))), 1),
        "fdt_p50": round(float(np.median(col.window("mill", "finish_temp_c", 0, 1e6))), 0) if len(col.window("mill", "finish_temp_c", 0, 1e6)) else None,
    }
    return out


def render(results: list[dict]) -> str:
    lines = ["# Scenario test results", "",
             f"Generated by `tools/scenario_matrix.py` on {datetime.now().strftime('%Y-%m-%d %H:%M')}. Every scenario was run end to end "
             "at its full duration (after the 1 h silent warm-up) and checked against the conditions it describes.", ""]
    total = sum(len(r["checks"]) for r in results)
    passed = sum(1 for r in results for c in r["checks"] if c[0])
    lines += [f"**{passed}/{total} checks passed across {len(results)} scenarios.**", "",
              "| scenario | sim h | heats | coils | checks | wall |", "|---|---|---|---|---|---|"]
    for r in results:
        s = r["summary"]
        ok = sum(1 for c in r["checks"] if c[0])
        lines.append(f"| {r['scenario']} | {s.get('sim_hours', 0) - 1:g} | {s.get('heats_tapped', '–')} | {s.get('coils', '–')} | "
                     f"{ok}/{len(r['checks'])} | {r['wall_s']:.0f} s |")
    lines.append("")
    for r in results:
        lines += [f"## {r['scenario']}", ""]
        if r.get("kpis"):
            k = r["kpis"]
            lines.append(f"KPIs: tap-to-tap {k['tap_to_tap_min']} min, {k['kwh_per_t']} kWh/t, superheat median {k['superheat_p50']} °C.")
            lines.append("")
        for ok, label, val in r["checks"]:
            lines.append(f"- {'✅' if ok else '❌'} {label} — {val}")
        if r.get("error"):
            lines += ["", "```", r["error"], "```"]
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--duration", help="override all durations (quick look; specific checks assume full length)")
    ap.add_argument("--report", default="docs/SCENARIO_RESULTS.md")
    ap.add_argument("--json", default=None)
    a = ap.parse_args()
    names = a.only or list_scenarios()
    # longest first so the pool finishes evenly
    names.sort(key=lambda n: -Scenario.load(n).duration_s)
    with mp.get_context("fork").Pool(a.workers) as pool:
        results = []
        for r in pool.imap_unordered(lambda_run, [(n, a.duration) for n in names]):
            ok = sum(1 for c in r["checks"] if c[0])
            print(f"{r['scenario']:28s} {ok}/{len(r['checks'])} checks  ({r['wall_s']:.0f} s)", flush=True)
            for c in r["checks"]:
                if not c[0]:
                    print(f"    FAIL {c[1]}: {c[2]}", flush=True)
            results.append(r)
    order = {n: i for i, n in enumerate(sorted(names))}
    results.sort(key=lambda r: order[r["scenario"]])
    Path(a.report).write_text(render(results))
    if a.json:
        Path(a.json).write_text(json.dumps(results, indent=1, default=str))
    failed = sum(1 for r in results for c in r["checks"] if not c[0])
    print(f"report: {a.report}  failed checks: {failed}")
    return 1 if failed else 0


def lambda_run(args):
    return run_one(*args)


if __name__ == "__main__":
    sys.exit(main())
