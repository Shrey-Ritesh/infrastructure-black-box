"""Controlled evaluation with run-level train/test splits and baseline/ablation comparison.

Protocol (mirrors concept doc section 12):
  1. Normal reference runs (no detection) -> asset baseline + Isolation Forest.
  2. Training runs (labelled faults) -> detect, investigate, then a *simulated technician review*
     confirms the true cause. This builds the confirmed incident history.
  3. Held-out test runs (different seeds, never used for tuning) -> each incident is investigated by
     every mode with history restricted to training experiments only.
  4. Metrics per mode: detection P/R/F1, false alarms, detection delay, top-1/top-3, confusion matrix,
     inconclusive handling, evidence validity, timeline ordering, retrieval quality, timing.

Works with simulated runs now and with recorded bench runs later (see `load_recorded_runs`).
"""

from __future__ import annotations

import csv
import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..acquisition.simulator import ScenarioSpec, simulate_run
from ..acquisition.sources import csv_replay, jsonl_replay
from ..agent.coordinator import investigate
from ..config import Config
from ..memory.db import Memory
from ..pipeline import build_asset_baseline, ingest_run, load_detectors
from ..schema import Sample
from .metrics import EXPECTED_LEADING_SENSOR, classification_metrics, prf, retrieval_metrics

DEFAULT_FAULTS = ["mechanical_imbalance", "loose_mounting", "increased_load", "sensor_fault"]
ALL_MODES = ["threshold", "anomaly_profile", "current_incident", "full"]


@dataclass
class Run:
    experiment_id: str
    samples: list[Sample]
    truth: dict
    split: str  # baseline | train | test


@dataclass
class EvalConfig:
    n_baseline: int = 6
    n_train: int = 4
    n_test: int = 5
    n_test_normal: int = 5
    faults: list[str] = field(default_factory=lambda: list(DEFAULT_FAULTS))
    duration_s: float = 600.0
    seed: int = 7
    modes: list[str] = field(default_factory=lambda: list(ALL_MODES))


def simulated_runs(ec: EvalConfig, asset_id: str) -> list[Run]:
    runs: list[Run] = []
    day = 86400.0
    t = 1_790_000_000.0
    seed = ec.seed * 10_000

    def add(label: str, split: str, i: int):
        nonlocal t, seed
        seed += 1
        spec = ScenarioSpec(label, duration_s=ec.duration_s, onset_s=ec.duration_s * 0.33,
                            ramp_s=ec.duration_s * 0.25, seed=seed, start_ts=t, asset_id=asset_id,
                            pump=(label == "restricted_flow"))
        s, truth = simulate_run(spec)
        runs.append(Run(f"{split}-{label}-{i:02d}", s, truth, split))
        t += day / 4

    for i in range(ec.n_baseline):
        add("normal", "baseline", i)
    for i in range(ec.n_train):           # interleave labels so history accumulates over time
        for lab in ec.faults:
            add(lab, "train", i)
    for i in range(ec.n_test):
        for lab in ec.faults:
            add(lab, "test", i)
    for i in range(ec.n_test_normal):
        add("normal", "test", i)
    return runs


def load_recorded_runs(experiment_log: Path, raw_dir: Path, asset_id: str = "motor-01") -> list[Run]:
    """Recorded bench runs: data/experiment_log.csv rows -> data/raw/<experiment_id>.csv or .jsonl (raw serial log)."""
    runs = []
    with open(experiment_log, newline="") as f:
        for row in csv.DictReader(f):
            if not row.get("experiment_id") or row.get("include", "yes").lower() != "yes":
                continue
            csv_path, log_path = raw_dir / f"{row['experiment_id']}.csv", raw_dir / f"{row['experiment_id']}.jsonl"
            if csv_path.exists():
                samples = list(csv_replay(csv_path))
            elif log_path.exists():
                samples = list(jsonl_replay(log_path, asset_id))
            else:
                continue
            onset = float(row["fault_onset_ts"]) if row.get("fault_onset_ts") else None
            truth = {"label": row["label"], "fault_onset_ts": onset, "source": "bench", "notes": row.get("notes", "")}
            runs.append(Run(row["experiment_id"], samples, truth, row["split"]))
    return runs


def _primary_incident(mem: Memory, experiment_id: str) -> dict | None:
    incs = mem.incidents(experiment_ids=[experiment_id])
    if not incs:
        return None
    return max(incs, key=lambda i: (len(i["event_ids"]), -(i["start_time"] or 0)))


def run_evaluation(cfg: Config, runs: list[Run], db_path: Path, out_dir: Path, modes: list[str] | None = None,
                   log: Callable[[str], None] = print) -> dict:
    if db_path.exists():
        db_path.unlink()
    mem = Memory(db_path)
    asset_id = runs[0].samples[0].asset_id
    modes = modes or ALL_MODES

    # 1. baseline
    base_runs = [r for r in runs if r.split == "baseline"]
    for r in base_runs:
        ingest_run(cfg, mem, r.samples, r.experiment_id, r.truth.get("source", "simulator"), r.truth, r.split,
                   run_detection=False)
    build_asset_baseline(cfg, mem, asset_id, [r.experiment_id for r in base_runs])
    baseline, _ = load_detectors(cfg, mem, asset_id)
    log(f"baseline fitted from {len(base_runs)} normal runs ({baseline.n_windows} windows)")

    # 2. training runs -> confirmed history
    train_ids = set()
    for r in [r for r in runs if r.split == "train"]:
        ingest_run(cfg, mem, r.samples, r.experiment_id, r.truth.get("source", "simulator"), r.truth, r.split)
        train_ids.add(r.experiment_id)
        for inc in mem.incidents(experiment_ids=[r.experiment_id]):
            inv = investigate(cfg, mem, inc["incident_id"], baseline, mode="full",
                              history_experiment_ids=train_ids - {r.experiment_id}, write_markdown=False)
            truth = r.truth["label"] if r.truth["label"] != "normal" else None
            if truth:
                decision = "confirm" if inv["report"]["hypotheses"][0]["cause"] == truth else "correct"
                mem.add_review(inc["incident_id"], decision, truth, "simulated-technician",
                               "Ground truth from experiment log (simulated inspection).", inv["investigation_id"])
                mem.add_maintenance(asset_id, f"Inspection after incident {inc['incident_id']}: {truth}",
                                    "inspected; fault removed", "resolved", inc["incident_id"], "simulated-technician",
                                    ts=inc["end_time"])
            else:
                mem.add_review(inc["incident_id"], "inconclusive", None, "simulated-technician",
                               "False alarm during normal run.", inv["investigation_id"])
        mem.commit()
    log(f"training history: {len(mem.incidents(status='confirmed')) + len(mem.incidents(status='corrected'))} confirmed incidents")

    # 3. test runs
    test_runs = [r for r in runs if r.split == "test"]
    det = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}
    false_alarms = 0
    delays = []
    timeline_ok, timeline_n = 0, 0
    per_mode: dict[str, list[dict]] = {m: [] for m in modes}
    retrieval_rows = []
    per_run_rows = []

    for r in test_runs:
        ingest_run(cfg, mem, r.samples, r.experiment_id, r.truth.get("source", "simulator"), r.truth, r.split)
        is_fault = r.truth["label"] != "normal"
        incs = mem.incidents(experiment_ids=[r.experiment_id])
        if is_fault and incs:
            det["tp"] += 1
        elif is_fault:
            det["fn"] += 1
        elif incs:
            det["fp"] += 1
            false_alarms += len(incs)
        else:
            det["tn"] += 1
        row = {"experiment_id": r.experiment_id, "truth": r.truth["label"], "n_incidents": len(incs)}
        inc = _primary_incident(mem, r.experiment_id)
        if inc is None or not is_fault:
            per_run_rows.append(row)
            continue
        evs = mem.events_by_ids(inc["event_ids"])
        onset = r.truth.get("fault_onset_ts")
        if onset and evs:
            delays.append(min(e.start_time for e in evs) - onset)
        lead = next((e for e in evs if e.event_type != "multivariate_anomaly"), None)
        if lead is not None:
            timeline_n += 1
            timeline_ok += int(lead.sensor_name in EXPECTED_LEADING_SENSOR.get(r.truth["label"], set()))
        for mode in modes:
            inv = investigate(cfg, mem, inc["incident_id"], baseline, mode=mode,
                              history_experiment_ids=train_ids, write_markdown=False)
            rep = inv["report"]
            hyps = sorted(rep["hypotheses"], key=lambda h: h["rank"])
            cited = [e for h in hyps for e in h["supporting_event_ids"] + h["contradicting_event_ids"]]
            per_mode[mode].append({
                "truth": r.truth["label"], "ranked": [h["cause"] for h in hyps], "verdict": rep["verdict"],
                "cited_ok": sum(e in inc["event_ids"] for e in cited), "cited_total": len(cited),
                "duration_s": inv["duration_s"],
            })
            row[f"{mode}_pred"] = hyps[0]["cause"] if hyps else None
            row[f"{mode}_verdict"] = rep["verdict"]
            if mode == "full":
                retrieval_rows.append({"truth": r.truth["label"],
                                       "retrieved": [s["confirmed_cause"] for s in rep.get("similar_incidents", [])]})
        per_run_rows.append(row)
        mem.commit()

    n_normal = sum(1 for r in test_runs if r.truth["label"] == "normal")
    labels = sorted({r.truth["label"] for r in test_runs if r.truth["label"] != "normal"})
    results = {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "data_source": sorted({r.truth.get("source", "?") for r in runs}),
        "n_runs": {s: sum(r.split == s for r in runs) for s in ("baseline", "train", "test")},
        "detection": {**prf(det["tp"], det["fp"], det["fn"]), "tn": det["tn"],
                      "false_alarms_per_normal_run": round(false_alarms / n_normal, 3) if n_normal else None,
                      "mean_detection_delay_s": round(sum(delays) / len(delays), 1) if delays else None},
        "timeline_leading_sensor_accuracy": round(timeline_ok / timeline_n, 3) if timeline_n else None,
        "classification": {m: classification_metrics(rows, labels) for m, rows in per_mode.items()},
        "retrieval": retrieval_metrics(retrieval_rows, k=3),
    }
    mem.close()
    _write_outputs(results, per_run_rows, out_dir)
    return results


def _write_outputs(results: dict, rows: list[dict], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "metrics.json").write_text(json.dumps(results, indent=2))
    if rows:
        keys = sorted({k for r in rows for k in r}, key=lambda k: (k != "experiment_id", k != "truth", k))
        with open(out_dir / "per_run.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=keys)
            w.writeheader()
            w.writerows(rows)
    (out_dir / "summary.md").write_text(summary_markdown(results))


def summary_markdown(res: dict) -> str:
    d = res["detection"]
    L = ["# Evaluation summary", "",
         f"Generated {res['generated_at']} - data source: {', '.join(res['data_source'])} - runs: {res['n_runs']}", ""]
    if "simulator" in res["data_source"]:
        L += ["> **Simulated data.** These numbers validate the software pipeline only. They are NOT experimental "
              "results and must be regenerated on recorded bench runs before being reported.", ""]
    L += ["## Detection (per run)", "",
          f"- Precision {d['precision']}, recall {d['recall']}, F1 {d['f1']} (TP {d['tp']}, FP {d['fp']}, FN {d['fn']}, TN {d['tn']})",
          f"- False alarms per normal run: {d['false_alarms_per_normal_run']}",
          f"- Mean detection delay after fault onset: {d['mean_detection_delay_s']} s",
          f"- Timeline: earliest event on the physically expected sensor: {res['timeline_leading_sensor_accuracy']}", "",
          "## Diagnosis by method (baseline -> ablation -> full)", "",
          "| Method | Top-1 | Top-3 | Inconclusive | Acc. when diagnosed | Confident misdiagnoses | Evidence validity |",
          "|---|---:|---:|---:|---:|---:|---:|"]
    for m, c in res["classification"].items():
        if not c.get("n"):
            continue
        L.append(f"| {m} | {c['top1_accuracy']} | {c['top3_accuracy']} | {c['inconclusive_rate']} | "
                 f"{c['accuracy_when_diagnosed']} | {c['confident_misdiagnoses']} | {c['evidence_validity']} |")
    L += ["", "## Historical retrieval (full mode)", "", f"{res['retrieval']}", "", "## Confusion matrices", ""]
    for m, c in res["classification"].items():
        if c.get("n"):
            L += [f"### {m}", "", "```", json.dumps(c["confusion"], indent=1), "```", ""]
    return "\n".join(L)
