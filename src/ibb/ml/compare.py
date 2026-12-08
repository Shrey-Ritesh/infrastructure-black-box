"""Train the classifier, then compare rules, ML and both together on runs neither was built on."""

from __future__ import annotations

import datetime as dt
import json
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Callable

from ..agent.coordinator import investigate
from ..config import Config
from ..detection.baseline import Baseline
from ..evaluation.faults import RunData
from ..investigation_tools.knowledge import FAULT_KB
from ..memory.db import Memory
from ..pipeline import PlantPipeline, load_baseline, register_run
from ..schema import UNITS, asset_id, unit_of
from .classifier import ALARM, HOUR, MIN_MINUTES, load, save, summarise, train
from .dataset import MLSpec, generate, specs
from .dataset import load as load_run

GROUPS = {"standard": "One clear fault", "mild": "Mild fault", "lookalike": "Faulty gauge that imitates a fault",
          "unseen": "Same, with gauges not in training", "double": "Two faults on one unit"}


def _by_unit(run: RunData) -> dict[str, list]:
    out = defaultdict(list)
    for minute in run.minutes:
        for w in minute:
            out[unit_of(w.asset_id)].append(w)
    return out


def _samples(spec: MLSpec, folder: Path) -> list[tuple[str, dict, set[str]]]:
    """Every 15 minutes. The first half hour of a fault is skipped: it has hardly begun to show."""
    run = load_run(spec, folder)
    onset = run.truth["onset_ts"]
    out = []
    for u, wins in _by_unit(run).items():
        for i in range(MIN_MINUTES, len(wins) + 1, 15):
            t = wins[i - 1].end
            faulty = u == run.truth["unit"] and t > onset
            if faulty and t < onset + 1800:
                continue
            out.append((u, summarise(wins[max(0, i - HOUR):i]), set(run.truth["causes"]) if faulty else set()))
    return out


def train_model(cfg: Config, folder: Path, model_path: Path, workers: int, size: float, log: Callable[[str], None] = print) -> None:
    todo = specs("train", size)
    log(f"preparing {len(todo)} training runs ...")
    generate(todo, folder, workers, log)
    data = {u: ([], []) for u in UNITS}
    with ProcessPoolExecutor(workers) as ex:
        for rows in ex.map(_samples, todo, [folder] * len(todo), chunksize=4):
            for u, row, causes in rows:
                data[u][0].append(row)
                data[u][1].append(causes)
    log("training ...")
    save(train(data), model_path)
    log(f"saved {model_path} ({model_path.stat().st_size / 1e6:.1f} MB)")


def _rules(cfg: Config, run: RunData, baselines: dict[str, Baseline]) -> dict[str, dict]:
    """unit -> {"top": cause, "found": causes whose main sign was seen, "scores": confidence per cause}"""
    mem, eid = Memory(":memory:"), run.spec.experiment_id
    register_run(mem, cfg.plant_id, eid, "simulator")
    for u, b in baselines.items():
        mem.save_baseline(asset_id(cfg.plant_id, u), b.to_dict(), b.n_windows, b.source)
    pipe = PlantPipeline(cfg, mem, eid)
    for wins in run.minutes:
        pipe.on_windows(wins)
    out: dict[str, dict] = {}
    for inc in pipe.finish():
        u = unit_of(inc.asset_id)
        hyps = investigate(cfg, mem, inc.incident_id, load_baseline(mem, inc.asset_id), "current_incident",
                           write_markdown=False)["report"]["hypotheses"]
        seen = {e.event_type for e in mem.events_by_ids(inc.event_ids)}
        found = {h["cause"] for h in hyps
                 if any(t in seen and w == max(FAULT_KB[h["cause"]]["expected"].values()) for t, w in FAULT_KB[h["cause"]]["expected"].items())}
        if u in out:
            out[u]["found"] |= found
        else:
            out[u] = {"top": hyps[0]["cause"], "found": found, "scores": {h["cause"]: h["confidence"] for h in hyps}}
    mem.close()
    return out


def _ml(run: RunData, models: dict) -> dict[str, dict]:
    """Checked every 10 minutes; a cause counts once it is over the limit three times in a row."""
    out: dict[str, dict] = {}
    for u, wins in _by_unit(run).items():
        rows = [summarise(wins[max(0, i - HOUR):i]) for i in range(MIN_MINUTES, len(wins) + 1, 10)]
        p = models[u].predict(rows)
        first = {c: next(i for i in range(len(p) - 2) if min(x[c] for x in p[i:i + 3]) >= ALARM) for c in models[u].causes
                 if any(min(x[c] for x in p[i:i + 3]) >= ALARM for i in range(len(p) - 2))}
        if first:
            after = p[min(first.values()):]
            scores = {c: sum(x[c] for x in after) / len(after) for c in models[u].causes}
            out[u] = {"top": max(first, key=scores.get), "found": set(first), "scores": scores}
    return out


def _both(a: dict[str, dict], b: dict[str, dict]) -> dict[str, dict]:
    out = {}
    for u in {*a, *b}:
        if u in a and u in b:
            scores = {c: (a[u]["scores"].get(c, 0.0) + b[u]["scores"].get(c, 0.0)) / 2 for c in {*a[u]["scores"], *b[u]["scores"]}}
            out[u] = {"top": max(scores, key=scores.get), "found": a[u]["found"] | b[u]["found"], "scores": scores}
        else:
            out[u] = a.get(u) or b[u]
    return out


def _judge(cfg: Config, spec: MLSpec, folder: Path, baselines: dict, model_path: Path) -> dict:
    run = load_run(spec, folder)
    rules, ml = _rules(cfg, run, baselines), _ml(run, load(model_path))
    unit, causes = run.truth["unit"], set(run.truth["causes"])
    row = {"run": spec.experiment_id, "group": spec.group, "truth": sorted(causes), "unit": unit}
    for name, res in (("rules", rules), ("ml", ml), ("both", _both(rules, ml))):
        mine = res.get(unit)
        row[name] = {"detected": bool(mine), "top": mine and mine["top"], "correct": bool(mine) and mine["top"] in causes,
                     "all_found": bool(mine) and causes <= mine["found"], "other_units": sorted(set(res) - {unit})}
    return row


def compare(cfg: Config, folder: Path, model_path: Path, out_dir: Path, workers: int, size: float,
            log: Callable[[str], None] = print) -> dict:
    todo = specs("test", size)
    log(f"preparing {len(todo)} test runs ...")
    generate(todo, folder, workers, log)
    steady = [s for s in specs("train", size) if s.group == "normal" and s.names == ("steady",)]
    wins = defaultdict(list)
    for s in steady:
        for u, w in _by_unit(load_run(s, folder)).items():
            wins[u] += w
    baselines = {u: Baseline.fit(w, "ml-train-normal") for u, w in wins.items()}
    log("comparing ...")
    n = len(todo)
    with ProcessPoolExecutor(workers) as ex:
        rows = list(ex.map(_judge, [cfg] * n, todo, [folder] * n, [baselines] * n, [model_path] * n, chunksize=2))
    res = {"generated_at": dt.datetime.now().isoformat(timespec="seconds"), "groups": {}}
    for g in GROUPS:
        sel = [r for r in rows if r["group"] == g]
        res["groups"][g] = {"runs": len(sel), **{m: {k: sum(r[m][k] for r in sel) for k in ("detected", "correct", "all_found")}
                                                 for m in ("rules", "ml", "both")}}
    normal, faulty = [r for r in rows if r["group"] == "normal"], [r for r in rows if r["group"] != "normal"]
    res["normal_runs"] = len(normal)
    res["false_alarms"] = {m: sum(bool(r[m]["other_units"]) for r in normal) for m in ("rules", "ml", "both")}
    res["alarms_on_healthy_units"] = {m: sum(bool(r[m]["other_units"]) for r in faulty) for m in ("rules", "ml", "both")}
    two = [r for r in faulty if r["rules"]["detected"] and r["ml"]["detected"]]
    for name, sel in (("agree", [r for r in two if r["rules"]["top"] == r["ml"]["top"]]),
                      ("disagree", [r for r in two if r["rules"]["top"] != r["ml"]["top"]])):
        res[name] = {"runs": len(sel), "rules_correct": sum(r["rules"]["correct"] for r in sel), "ml_correct": sum(r["ml"]["correct"] for r in sel)}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "ml_comparison.json").write_text(json.dumps({**res, "rows": rows}, indent=1))
    (out_dir / "ml_comparison.md").write_text(markdown(res))
    return {**res, "rows": rows}


def markdown(res: dict) -> str:
    L = ["# Rules, ML and both together", "", f"Generated {res['generated_at']}. Simulated data; whole test runs kept out of training.", "",
         "Right cause named (a missed fault counts as wrong):", "", "| Test | Runs | Rules | ML | Both |", "|---|---:|---:|---:|---:|"]
    for g, title in GROUPS.items():
        x = res["groups"][g]
        L.append(f"| {title} | {x['runs']} | {x['rules']['correct']} | {x['ml']['correct']} | {x['both']['correct']} |")
    tot = {m: sum(x[m]["correct"] for x in res["groups"].values()) for m in ("rules", "ml", "both")}
    L.append(f"| **All faults** | {sum(x['runs'] for x in res['groups'].values())} | {tot['rules']} | {tot['ml']} | {tot['both']} |")
    d, f, o = res["groups"]["double"], res["false_alarms"], res["alarms_on_healthy_units"]
    L += [f"| Two faults: both named | {d['runs']} | {d['rules']['all_found']} | {d['ml']['all_found']} | {d['both']['all_found']} |",
          f"| False alarms on normal runs (lower is better) | {res['normal_runs']} | {f['rules']} | {f['ml']} | {f['both']} |",
          f"| Faulty runs with an extra alarm on a healthy unit (lower is better) | {sum(x['runs'] for x in res['groups'].values())} | {o['rules']} | {o['ml']} | {o['both']} |", "",
          f"When rules and ML name the same cause ({res['agree']['runs']} runs), it is right {res['agree']['rules_correct']} times. "
          f"When they differ ({res['disagree']['runs']} runs), the rules are right {res['disagree']['rules_correct']} times and ML {res['disagree']['ml_correct']} times.", ""]
    return "\n".join(L)
