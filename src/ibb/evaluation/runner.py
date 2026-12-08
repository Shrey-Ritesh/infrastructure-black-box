"""Evaluation on simulated runs, split by whole run.

  1. Normal runs                 -> what normal looks like on every unit.
  2. Training runs (labelled)    -> detect, investigate, then a simulated engineer confirms the true cause.
  3. Held-out test runs          -> other seeds, components, severities and climates; investigated by every mode with
                                    history limited to training runs. Fault-free variants measure false alarms.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Iterator

from ..agent.coordinator import investigate
from ..config import Config
from ..memory.db import Memory
from ..pipeline import PlantPipeline, build_baselines, load_baseline, register_run
from ..schema import Incident, asset_id, unit_of
from .faults import CLIMATES, FAULTS, NORMAL_VARIANTS, RunData, RunSpec, simulate
from .metrics import classification_metrics, prf, retrieval_metrics

ALL_MODES = ["threshold", "anomaly_profile", "current_incident", "full"]
EPOCH = 1_767_200_000.0


@dataclass
class EvalConfig:
    n_train: int = 2
    n_test: int = 3
    n_normal: int = 2               # test runs per fault-free variant
    baseline_hours: float = 12.0    # per climate
    seed: int = 7
    workers: int = 6


def baseline_specs(seed: int, hours: float, start: float = EPOCH) -> list[RunSpec]:
    return [RunSpec(f"baseline-{c}", "normal", "baseline", seed + i, start + i * 86400, hours, climate=c)
            for i, c in enumerate(CLIMATES)]


def eval_specs(ec: EvalConfig) -> list[RunSpec]:
    specs = baseline_specs(ec.seed * 10_000, ec.baseline_hours)
    seed, t = ec.seed * 10_000 + 100, EPOCH + 5 * 86400

    def add(name: str, label: str, split: str, variant: str = "steady") -> None:
        nonlocal seed, t
        seed += 1
        t += 7 * 3600.0             # so runs also cover different times of day
        specs.append(RunSpec(name, label, split, seed, t, variant=variant))

    for split, n in (("train", ec.n_train), ("test", ec.n_test)):
        for i in range(n):
            for f in FAULTS:
                add(f"{split}-{f}-{i}", f, split)
    for i in range(ec.n_normal):
        for v in NORMAL_VARIANTS:
            add(f"test-normal-{v}-{i}", "normal", "test", v)
    return specs


def simulate_all(specs: list[RunSpec], workers: int) -> Iterator[RunData]:
    """Runs in parallel, yielded in order."""
    if workers <= 1:
        yield from map(simulate, specs)
        return
    with ProcessPoolExecutor(workers) as ex:
        yield from ex.map(simulate, specs)


def ingest(cfg: Config, mem: Memory, run: RunData, detect: bool = True) -> list[Incident]:
    s = run.spec
    register_run(mem, cfg.plant_id, s.experiment_id, "simulator", s.label, run.truth, s.split)
    pipe = PlantPipeline(cfg, mem, s.experiment_id, label=s.label, detect=detect)
    pipe.add_process_events(run.process_events)
    for wins in run.minutes:
        pipe.on_windows(wins)
    return pipe.finish()


def confirm_truth(cfg: Config, mem: Memory, run: RunData, incidents: Iterable[Incident],
                  history: set[str] | None = None) -> None:
    """Simulated engineer: confirms the true cause on the faulty unit, marks anything else inconclusive."""
    for inc in incidents:
        res = investigate(cfg, mem, inc.incident_id, load_baseline(mem, inc.asset_id), "full", history, write_markdown=False)
        if unit_of(inc.asset_id) == run.truth["unit"]:
            truth = run.truth["label"]
            ok = res["report"]["hypotheses"][0]["cause"] == truth
            mem.add_review(inc.incident_id, "confirm" if ok else "correct", truth, "simulated-engineer",
                           "Simulated inspection outcome", res["investigation_id"])
            mem.add_maintenance(inc.asset_id, f"Inspection confirmed {truth.replace('_', ' ')}", ", ".join(run.truth["fix"]),
                                "resolved", inc.incident_id, "simulated-engineer", ts=inc.end_time)
        else:
            mem.add_review(inc.incident_id, "inconclusive", None, "simulated-engineer", "No fault found on this unit.",
                           res["investigation_id"])
    mem.commit()


def run_evaluation(cfg: Config, ec: EvalConfig, db_path: Path | str, out_dir: Path, modes: list[str] | None = None,
                   log: Callable[[str], None] = print, specs: list[RunSpec] | None = None) -> dict:
    modes = modes or ALL_MODES
    specs = specs or eval_specs(ec)
    if db_path != ":memory:" and Path(db_path).exists():
        raise FileExistsError(db_path)
    mem = Memory(db_path)
    log(f"simulating {len(specs)} runs ({sum(s.hours for s in specs):.0f} plant hours) ...")

    base_ids: list[str] = []
    train_ids: set[str] = set()
    tp = fn = fp = tn = 0
    other_unit_alarms = 0
    delays: list[float] = []
    per_mode: dict[str, list[dict]] = {m: [] for m in modes}
    retrieval, rows, fix_ok = [], [], 0
    fitted = False
    for run in simulate_all(specs, ec.workers):
        s = run.spec
        if s.split == "baseline":
            ingest(cfg, mem, run, detect=False)
            base_ids.append(s.experiment_id)
            continue
        if not fitted:
            build_baselines(mem, cfg.plant_id, base_ids)
            fitted = True
        incidents = ingest(cfg, mem, run)
        if s.split == "train":
            confirm_truth(cfg, mem, run, incidents, set(train_ids))
            train_ids.add(s.experiment_id)
            continue

        row = {"experiment_id": s.experiment_id, "truth": s.label, "climate": run.truth["climate"],
               "condition": json.dumps(run.truth.get("condition", s.variant)),
               "incidents": "; ".join(f"{unit_of(i.asset_id)}: {i.trigger}" for i in incidents)}
        rows.append(row)
        if s.label == "normal":
            fp, tn = (fp + 1, tn) if incidents else (fp, tn + 1)
            continue
        # events that began before the fault was introduced cannot be detections of it
        mine = [i for i in incidents if unit_of(i.asset_id) == run.truth["unit"]
                and (i.end_time or 0) > run.truth["onset_ts"]]
        other_unit_alarms += len(incidents) - len(mine)
        if not mine:
            fn += 1
            continue
        tp += 1
        inc = min(mine, key=lambda i: i.start_time)
        evs = mem.events_by_ids(inc.event_ids)
        delays.append((min(e.start_time for e in evs) - run.truth["onset_ts"]) / 60)
        row["delay_min"] = round(delays[-1], 1)
        for mode in modes:
            res = investigate(cfg, mem, inc.incident_id, load_baseline(mem, asset_id(cfg.plant_id, run.truth["unit"])),
                              mode, train_ids, write_markdown=False)
            rep = res["report"]
            hyps = sorted(rep["hypotheses"], key=lambda h: h["rank"])
            cited = [e for h in hyps for e in h["supporting_event_ids"] + h["contradicting_event_ids"]]
            per_mode[mode].append({"truth": s.label, "ranked": [h["cause"] for h in hyps], "verdict": rep["verdict"],
                                   "cited_ok": sum(e in inc.event_ids for e in cited), "cited_total": len(cited),
                                   "duration_s": res["duration_s"]})
            row[f"{mode}_pred"] = hyps[0]["cause"]
            if mode == "full":
                retrieval.append({"truth": s.label, "retrieved": [x["confirmed_cause"] for x in rep["similar_incidents"]]})
                row["proposed_fix"] = ", ".join(c["target"] for c in rep["proposed_fix"]["commands"])
                good = set(run.truth["fix"]) <= {c["target"] for c in rep["proposed_fix"]["commands"]}
                row["fix_correct"] = good
                fix_ok += good
        mem.commit()

    res = {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "n_runs": {sp: sum(s.split == sp for s in specs) for sp in ("baseline", "train", "test")},
        "detection": {**prf(tp, fp, fn), "tn": tn, "alarms_on_wrong_unit": other_unit_alarms,
                      "median_delay_min": round(sorted(delays)[len(delays) // 2], 1) if delays else None},
        "classification": {m: classification_metrics(r, list(FAULTS)) for m, r in per_mode.items()},
        "retrieval": retrieval_metrics(retrieval, k=3),
        "fix_correct": f"{fix_ok}/{tp}" if "full" in modes else None,
    }
    mem.close()
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "metrics.json").write_text(json.dumps(res, indent=2))
    keys = list(dict.fromkeys(k for r in rows for k in r))
    with open(out_dir / "per_run.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    (out_dir / "summary.md").write_text(summary_markdown(res))
    return {**res, "rows": rows}


def summary_markdown(res: dict) -> str:
    d = res["detection"]
    L = ["# Evaluation summary", "", f"Generated {res['generated_at']}. Runs: {res['n_runs']}", "",
         "> **Simulated data.** Faults, sensors and process all come from steelsim, and the indicators use the same "
         "kind of simplified physics. Real plants will be harder; these are not plant results.", "",
         "## Detection (per test run)", "",
         f"- Faults detected: {d['tp']} of {d['tp'] + d['fn']}",
         f"- Fault-free runs with a false alarm: {d['fp']} of {d['fp'] + d['tn']}",
         f"- Extra alarms on a unit other than the faulty one: {d['alarms_on_wrong_unit']}",
         f"- Median time from fault start to first sign: {d['median_delay_min']} min",
         f"- Proposed fix matches the true fix (full mode): {res['fix_correct']}", "",
         "## Diagnosis of detected faults, by method", "",
         "| Method | Top-1 | Top-3 | Inconclusive | Accuracy when diagnosed | Confident misdiagnoses |",
         "|---|---:|---:|---:|---:|---:|"]
    for m, c in res["classification"].items():
        if c.get("n"):
            L.append(f"| {m} | {c['top1_accuracy']} | {c['top3_accuracy']} | {c['inconclusive_rate']} | "
                     f"{c['accuracy_when_diagnosed']} | {c['confident_misdiagnoses']} |")
    L += ["", f"Similar-case retrieval: {res['retrieval']}", ""]
    return "\n".join(L)
