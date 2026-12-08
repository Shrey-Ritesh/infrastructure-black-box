"""M11 — Offline validation of a recorded run (developer tool).

Checks the *simulator* against typical plant values (docs/PHYSICS.md §10), mass balance and instrument
ranges, and optionally draws plots. This is never part of the telemetry stream and makes no statement
about plant condition; it answers "does the simulator produce plausible numbers?".
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

# (label, lo, hi)
TARGETS = {
    "eaf.tap_to_tap_min": ("EAF tap-to-tap [min]", 45.0, 60.0),
    "eaf.tap_temp_c": ("EAF tap temperature [°C]", 1620.0, 1650.0),
    "eaf.kwh_per_t": ("EAF electrical energy [kWh/t]", 350.0, 450.0),
    "eaf.tapped_t": ("EAF heat size [t]", 80.0, 150.0),
    "lf.treatment_min": ("LF treatment time [min]", 25.0, 70.0),
    "caster.speed": ("Casting speed while casting [m/min]", 0.85, 1.8),
    "caster.superheat_p50": ("Tundish superheat, median [°C]", 15.0, 35.0),
    "caster.superheat_p5": ("Tundish superheat, 5th percentile [°C]", 10.0, 35.0),
    "caster.level_std": ("Mould level std at steady speed [mm]", 0.0, 3.0),
    "caster.mould_dt": ("Mould water ΔT broad face [°C]", 5.0, 10.0),
    "caster.shell": ("Shell thickness at mould exit [mm]", 10.0, 25.0),
    "caster.met_len": ("Metallurgical length [m]", 10.0, 25.0),
    "reheat.discharge": ("Slab discharge surface temperature [°C]", 1200.0, 1250.0),
    "reheat.residence_cold": ("Residence time, cold charge [min]", 120.0, 200.0),
    "reheat.gj_per_t": ("Reheat fuel use [GJ/t]", 0.9, 1.7),
    "mill.finish": ("Finishing exit temperature [°C]", 850.0, 900.0),
    "mill.coil": ("Coiling temperature [°C]", 550.0, 650.0),
}


@dataclass
class Report:
    rows: list[tuple[str, Any, str, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(r[3] != "FAIL" for r in self.rows)

    def add(self, key: str, value: float | None) -> None:
        label, lo, hi = TARGETS[key]
        if value is None or (isinstance(value, float) and np.isnan(value)):
            self.rows.append((label, "n/a", f"{lo:g}–{hi:g}", "SKIP"))
            return
        tol = 0.05 * (hi - lo) if hi > lo else 0.0
        status = "PASS" if lo <= value <= hi else ("WARN" if lo - tol <= value <= hi + tol else "FAIL")
        self.rows.append((label, round(float(value), 2), f"{lo:g}–{hi:g}", status))

    def render(self) -> str:
        w = max(len(r[0]) for r in self.rows) if self.rows else 20
        lines = [f"{'check':{w}s}  {'value':>10s}  {'typical':>12s}  status", "-" * (w + 36)]
        for label, v, tgt, st in self.rows:
            lines.append(f"{label:{w}s}  {str(v):>10s}  {tgt:>12s}  {st}")
        if self.notes:
            lines.append("")
            lines.extend(self.notes)
        return "\n".join(lines)


def _ts(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def validate_file(path: str | Path, plots_dir: str | Path | None = None) -> Report:
    series: dict[tuple[str, str], list[tuple[float, float]]] = defaultdict(list)
    keep = {("caster", "superheat_c"), ("caster", "mould_level_mm"), ("caster", "casting_speed_mpm"),
            ("caster", "mould_water_dt_c_fixed"), ("caster", "shell_thickness_mm_exit"), ("caster", "metallurgical_length_m"),
            ("caster", "tundish_weight_t"), ("caster", "strand_surface_temp_c_z5"),
            ("mill", "finish_temp_c"), ("mill", "coil_temp_c"), ("mill", "roll_force_mn_f1"), ("mill", "motor_current_a_f6"),
            ("eaf", "active_power_mw"), ("eaf", "offgas_co_pct"), ("eaf", "panel_1_water_out_c"), ("eaf", "furnace_pressure_pa"),
            ("lf", "lf_arc_power_mw"), ("lf", "argon_flow_nlmin"), ("reheat", "zone_temp_c_heating_top"),
            ("reheat", "zone_temp_c_soak_top"), ("reheat", "flue_o2_pct"), ("reheat", "furnace_pressure_pa"),
            ("utilities", "cw_supply_temp_c"), ("utilities", "ambient_temp_c"), ("utilities", "plant_power_mw")}
    fuel_nm3 = 0.0
    events: dict[str, list[dict[str, Any]]] = defaultdict(list)
    stats: dict[str, dict[str, float]] = defaultdict(lambda: {"n": 0, "null": 0, "bad": 0})
    n_msgs = 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            m = json.loads(line)
            n_msgs += 1
            sch = m.get("schema", "")
            if sch.endswith("event/1"):
                events[f"{m['unit']}.{m['event']}"].append(m["data"])
                continue
            if not sch.endswith("telemetry/1"):
                continue
            t = _ts(m["ts"])
            u = m["unit"]
            for name, sv in m["signals"].items():
                st = stats[f"{u}.{name}"]
                st["n"] += 1
                if sv["v"] is None:
                    st["null"] += 1
                if sv["q"] == "bad":
                    st["bad"] += 1
                if (u, name) in keep and sv["v"] is not None and sv["q"] == "good":
                    series[(u, name)].append((t, sv["v"]))
            if u == "reheat":
                for z in ("preheat", "heating", "soak"):
                    sv = m["signals"].get(f"fuel_flow_nm3h_{z}")
                    if sv and sv["v"] is not None:
                        fuel_nm3 += sv["v"] / 3600.0   # 1 s sample period

    rep = Report()
    taps = events.get("eaf.tap_end", [])

    def mean(xs):
        xs = [x for x in xs if x is not None]
        return float(np.mean(xs)) if xs else None

    rep.add("eaf.tap_to_tap_min", mean([t.get("tap_to_tap_min") for t in taps[1:]]))
    rep.add("eaf.tap_temp_c", mean([t.get("tap_temp_c") for t in taps]))
    rep.add("eaf.kwh_per_t", mean([t.get("kwh_per_t") for t in taps]))
    rep.add("eaf.tapped_t", mean([t.get("tapped_t") for t in taps]))
    rep.add("lf.treatment_min", mean([e.get("treatment_min") for e in events.get("lf.ladle_to_caster", [])]))

    def vals(u, s):
        return np.array([v for _, v in series.get((u, s), [])])

    spd = vals("caster", "casting_speed_mpm")
    rep.add("caster.speed", float(np.median(spd[spd > 0.5])) if (spd > 0.5).any() else None)
    sh = vals("caster", "superheat_c")
    rep.add("caster.superheat_p50", float(np.median(sh)) if len(sh) else None)
    rep.add("caster.superheat_p5", float(np.percentile(sh, 5)) if len(sh) else None)
    lvl = vals("caster", "mould_level_mm")
    rep.add("caster.level_std", float(np.std(lvl)) if len(lvl) else None)
    dtw = vals("caster", "mould_water_dt_c_fixed")
    rep.add("caster.mould_dt", float(np.median(dtw[dtw > 0.5])) if (dtw > 0.5).any() else None)
    shl = vals("caster", "shell_thickness_mm_exit")
    rep.add("caster.shell", float(np.median(shl)) if len(shl) else None)
    ml = vals("caster", "metallurgical_length_m")
    rep.add("caster.met_len", float(np.median(ml[ml > 0])) if (ml > 0).any() else None)

    dis = events.get("reheat.slab_discharged", [])
    rep.add("reheat.discharge", mean([d.get("surface_temp_c") for d in dis]))
    charged = {e["slab_id"]: e for e in events.get("reheat.slab_charged", [])}
    cold_res = [d["residence_min"] for d in dis if d.get("residence_min") and d["slab_id"] in charged
                and not charged[d["slab_id"]].get("hot_charge")]
    rep.add("reheat.residence_cold", mean(cold_res))
    dis_t = sum(d.get("weight_t", 0.0) for d in dis)
    rep.add("reheat.gj_per_t", fuel_nm3 * 35.8e-3 / dis_t if dis_t > 0 else None)
    fin = vals("mill", "finish_temp_c")
    rep.add("mill.finish", float(np.median(fin)) if len(fin) else None)
    coil = vals("mill", "coil_temp_c")
    rep.add("mill.coil", float(np.median(coil)) if len(coil) else None)

    tapped = sum(t.get("tapped_t", 0.0) for t in taps)
    cast = sum(e.get("weight_t", 0.0) for e in events.get("caster.slab_cut", []))
    rolled = sum(e.get("weight_t", 0.0) for e in events.get("mill.coil_complete", [])) / 0.985
    rep.notes.append(f"messages: {n_msgs}, heats tapped: {len(taps)}, slabs cut: {len(events.get('caster.slab_cut', []))}, "
                     f"coils: {len(events.get('mill.coil_complete', []))}")
    rep.notes.append(f"mass balance [t]: tapped {tapped:.0f}, cast {cast:.0f}, rolled {rolled:.0f} "
                     f"(differences = ladle, strand, yard and furnace inventory changes)")
    empty = [k for k, s in stats.items() if s["n"] and s["null"] == s["n"]]
    if empty:
        rep.notes.append(f"signals with no values at all: {', '.join(sorted(empty)[:10])}{' …' if len(empty) > 10 else ''}")
    if plots_dir:
        _plots(series, Path(plots_dir), rep)
    return rep


def _plots(series, out: Path, rep: Report) -> None:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        rep.notes.append("plots skipped: matplotlib not installed")
        return
    out.mkdir(parents=True, exist_ok=True)
    by_unit: dict[str, list[tuple[str, list]]] = defaultdict(list)
    for (u, s), pts in sorted(series.items()):
        if pts:
            by_unit[u].append((s, pts))
    for u, items in by_unit.items():
        fig, axes = plt.subplots(len(items), 1, figsize=(11, 2.0 * len(items)), sharex=True)
        axes = np.atleast_1d(axes)
        t0 = items[0][1][0][0]
        for ax, (s, pts) in zip(axes, items):
            arr = np.array(pts)
            ax.plot((arr[:, 0] - t0) / 3600.0, arr[:, 1], lw=0.6, color="#2a6f97")
            ax.set_ylabel(s, fontsize=7, rotation=0, ha="right")
            ax.tick_params(labelsize=7)
            ax.grid(alpha=0.3)
        axes[-1].set_xlabel("hours from start")
        fig.suptitle(f"{u}", fontsize=10)
        fig.tight_layout()
        fig.savefig(out / f"{u}.png", dpi=110)
        plt.close(fig)
    rep.notes.append(f"plots written to {out}")
