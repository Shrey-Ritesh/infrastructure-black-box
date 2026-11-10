"""Command-line interface: `ibb <command>` (or `python -m ibb.cli <command>`)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
import time
from pathlib import Path

from .config import REPO_ROOT, load_config
from .memory.db import Memory


def _mem(cfg) -> Memory:
    return Memory(cfg.db_path)


def _exp_id(prefix: str) -> str:
    return f"{prefix}-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}"


def _auto_investigator(cfg, mem, baseline_getter, enabled: bool, mode: str | None):
    def cb(inc):
        print(f"  -> incident #{inc.incident_id} closed ({inc.trigger})")
        if not enabled:
            return
        from .agent.coordinator import investigate

        res = investigate(cfg, mem, inc.incident_id, baseline_getter(), mode=mode)
        top = res["report"]["hypotheses"][0]
        print(f"     investigation #{res['investigation_id']} [{res['mode']}]: {res['verdict']} - "
              f"{top['cause']} ({top['confidence']:.2f})  report: {res['markdown_path']}")
    return cb


def _ingest(cfg, mem, samples, experiment_id, source, truth, split, investigate_flag, mode, detect=True):
    from .pipeline import Pipeline, load_detectors

    asset_id = cfg.asset_id
    mem.upsert_asset(asset_id, cfg.sensors["asset"].get("name", ""), cfg.sensors["asset"].get("kind", ""), cfg.sensors["asset"])
    mem.create_experiment(experiment_id, asset_id, source, (truth or {}).get("label"), truth, split)
    baseline, iforest = load_detectors(cfg, mem, asset_id)
    if detect and baseline is None:
        print("  ! no stored asset baseline - using in-run calibration (first "
              f"{cfg.thresholds['baseline']['calibration_s']} s must be normal). Run `ibb baseline` after normal runs.")
    pipe = Pipeline(cfg, mem, experiment_id, asset_id, baseline, iforest, (truth or {}).get("label"), detect,
                    on_incident_closed=None)
    pipe.on_incident_closed = _auto_investigator(cfg, mem, lambda: pipe.baseline, investigate_flag, mode)
    n = 0
    try:
        for s in samples:
            pipe.push(s)
            n += 1
            if n % 600 == 0:
                lat = s.values
                print(f"  {n} samples | vib {lat.get('vib_rms')} g | I {lat.get('current_a')} A | "
                      f"T {lat.get('temp_c')} C | rpm {lat.get('rpm')}", flush=True)
    except KeyboardInterrupt:
        print("\n  stopped by user")
    incidents = pipe.finish()
    print(f"experiment {experiment_id}: {n} samples, {pipe.n_windows} windows, {pipe.n_events} events, "
          f"{len(incidents)} incidents")
    return incidents


# ---------------------------------------------------------------------------- commands
def cmd_init(args, cfg):
    mem = _mem(cfg)
    a = cfg.sensors["asset"]
    mem.upsert_asset(a["asset_id"], a.get("name", ""), a.get("kind", ""), a)
    mem.commit()
    print(f"database ready at {cfg.db_path}")


def cmd_simulate(args, cfg):
    from .acquisition.simulator import ScenarioSpec, iter_realtime, simulate_run
    from .acquisition.sources import write_csv, write_truth

    spec = ScenarioSpec(args.scenario, duration_s=args.duration, onset_s=args.onset or args.duration * 0.33,
                        ramp_s=args.ramp or args.duration * 0.25, seed=args.seed,
                        start_ts=time.time() if args.realtime else time.time() - args.duration,
                        asset_id=cfg.asset_id, sample_rate_hz=cfg.sample_rate_hz, variant=args.variant)
    samples, truth = simulate_run(spec)
    eid = args.experiment_id or _exp_id(f"sim-{args.scenario}")
    if args.csv:
        write_csv(samples, Path(args.csv))
        write_truth(truth, Path(args.csv).with_suffix(".truth.json"))
        print(f"wrote {args.csv}")
    stream = iter_realtime(samples, args.speed) if args.realtime else samples
    mem = _mem(cfg)
    print(f"simulating '{args.scenario}' (seed {args.seed}) -> experiment {eid}")
    _ingest(cfg, mem, stream, eid, "simulator", truth, args.split, not args.no_investigate, args.mode,
            detect=not args.no_detect)


def cmd_record(args, cfg):
    from .acquisition.sources import mqtt_source, serial_source

    t = cfg.sensors["transport"]
    eid = args.experiment_id or _exp_id(f"bench-{args.label or 'live'}")
    raw_log = cfg.resolve(f"data/raw/{eid}.jsonl")
    raw_log.parent.mkdir(parents=True, exist_ok=True)
    if args.source == "serial":
        src = serial_source(args.port or t["serial"]["port"], args.baud or t["serial"]["baud"], cfg.asset_id, raw_log)
    else:
        src = mqtt_source(t["mqtt"]["host"], int(t["mqtt"]["port"]), t["mqtt"]["topic"], cfg.asset_id)
    if args.duration:
        end = time.time() + args.duration

        def limited(it):
            for s in it:
                if time.time() > end:
                    break
                yield s
        src = limited(src)
    truth = {"label": args.label, "fault_onset_ts": None, "source": "bench", "notes": args.notes or ""}
    mem = _mem(cfg)
    print(f"recording from {args.source} -> experiment {eid} (Ctrl+C to stop). Raw log: {raw_log}")
    print("Remember to log fault introduction/removal times in data/experiment_log.csv.")
    _ingest(cfg, mem, src, eid, args.source, truth, args.split, not args.no_investigate, args.mode,
            detect=not args.no_detect)


def cmd_replay(args, cfg):
    from .acquisition.sources import csv_replay, jsonl_replay

    p = Path(args.file)
    samples = list(csv_replay(p) if p.suffix == ".csv" else jsonl_replay(p, cfg.asset_id))
    truth_p = p.with_suffix(".truth.json")
    truth = json.loads(truth_p.read_text()) if truth_p.exists() else {"label": args.label, "source": "replay"}
    if args.label:
        truth["label"] = args.label
    eid = args.experiment_id or _exp_id(f"replay-{p.stem}")
    _ingest(cfg, _mem(cfg), samples, eid, "replay", truth, args.split, not args.no_investigate, args.mode,
            detect=not args.no_detect)


def cmd_baseline(args, cfg):
    from .pipeline import build_asset_baseline

    mem = _mem(cfg)
    if args.experiments:
        ids = args.experiments.split(",")
    else:
        ids = [e["experiment_id"] for e in mem.experiments() if e["scenario_label"] == "normal"
               and (args.split is None or e["split"] == args.split)]
    if not ids:
        sys.exit("no normal experiments found; record some with --label normal first")
    b = build_asset_baseline(cfg, mem, cfg.asset_id, ids)
    print(f"baseline from {len(ids)} experiments ({b.n_windows} windows):")
    for k in ("vib_rms_mean", "vib_crest", "current_a_mean", "temp_c_mean", "rpm_mean", "rpm_cv"):
        if k in b.stats:
            print(f"  {k:16s} mean {b.stats[k][0]:.4g}  std {b.stats[k][1]:.3g}")


def cmd_investigate(args, cfg):
    from .agent.coordinator import investigate
    from .pipeline import load_detectors

    mem = _mem(cfg)
    baseline, _ = load_detectors(cfg, mem, cfg.asset_id)
    res = investigate(cfg, mem, args.incident_id, baseline, mode=args.mode)
    print(Path(res["markdown_path"]).read_text() if res["markdown_path"] else json.dumps(res["report"], indent=2))


def cmd_review(args, cfg):
    mem = _mem(cfg)
    inv = mem.latest_investigation(args.incident_id)
    cause = args.cause
    if args.decision == "confirm" and not cause:
        if not inv:
            sys.exit("no investigation to confirm; pass --cause")
        cause = sorted(inv["report"]["hypotheses"], key=lambda h: h["rank"])[0]["cause"]
    mem.add_review(args.incident_id, args.decision, cause, args.reviewer, args.note or "",
                   inv["investigation_id"] if inv else None)
    if args.action:
        mem.add_maintenance(cfg.asset_id, args.note or "", args.action, args.outcome or "", args.incident_id, args.reviewer)
    mem.commit()
    print(f"incident #{args.incident_id}: {args.decision} ({cause or '-'}) recorded")


def cmd_incidents(args, cfg):
    mem = _mem(cfg)
    rows = mem.incidents(status=args.status)
    if not rows:
        print("no incidents")
    for i in rows:
        inv = mem.latest_investigation(i["incident_id"])
        top = sorted(inv["report"]["hypotheses"], key=lambda h: h["rank"])[0] if inv else None
        when = dt.datetime.fromtimestamp(i["start_time"]).strftime("%Y-%m-%d %H:%M")
        print(f"#{i['incident_id']:4d} {when} {i['status']:22s} {i['severity']:8s} events={len(i['event_ids']):2d} "
              f"{(inv['verdict'] + ': ' + top['cause']) if top else '(not investigated)'}"
              f"{'  confirmed=' + i['confirmed_cause'] if i['confirmed_cause'] else ''}")


def cmd_maintenance(args, cfg):
    mem = _mem(cfg)
    aid = mem.add_maintenance(cfg.asset_id, args.note, args.action or "", args.outcome or "", args.incident_id, args.author)
    mem.commit()
    print(f"maintenance record #{aid} added")


def cmd_demo(args, cfg):
    """Build a demo database: baseline, a confirmed incident history, and one fresh incident awaiting review."""
    from .acquisition.simulator import ScenarioSpec, simulate_run
    from .agent.coordinator import investigate
    from .pipeline import build_asset_baseline, ingest_run, load_detectors

    if cfg.db_path.exists() and not args.keep:
        cfg.db_path.unlink()
    mem = _mem(cfg)
    now = time.time()
    t = now - 14 * 86400
    print("1/3 recording normal reference runs ...")
    normals = []
    for i in range(6):
        s, tr = simulate_run(ScenarioSpec("normal", seed=1000 + i, start_ts=t, asset_id=cfg.asset_id))
        eid = f"demo-normal-{i:02d}"
        ingest_run(cfg, mem, s, eid, "simulator", tr, "baseline", run_detection=False)
        normals.append(eid)
        t += 86400 / 2
    build_asset_baseline(cfg, mem, cfg.asset_id, normals)
    baseline, _ = load_detectors(cfg, mem, cfg.asset_id)
    print("2/3 building confirmed incident history (simulated technician reviews) ...")
    for i, lab in enumerate(["mechanical_imbalance", "increased_load", "loose_mounting", "sensor_fault",
                             "mechanical_imbalance", "increased_load", "loose_mounting", "mechanical_imbalance"]):
        s, tr = simulate_run(ScenarioSpec(lab, seed=2000 + i, start_ts=t, asset_id=cfg.asset_id))
        eid = f"demo-hist-{i:02d}-{lab}"
        for inc in ingest_run(cfg, mem, s, eid, "simulator", tr, "train"):
            res = investigate(cfg, mem, inc.incident_id, baseline, mode="full", write_markdown=False)
            top = res["report"]["hypotheses"][0]["cause"]
            mem.add_review(inc.incident_id, "confirm" if top == lab else "correct", lab, "demo-technician",
                           "Simulated inspection outcome", res["investigation_id"])
            mem.add_maintenance(cfg.asset_id, f"Inspection confirmed {lab.replace('_', ' ')}", "fault removed",
                                "resolved", inc.incident_id, "demo-technician", ts=inc.end_time)
        t += 86400
    print(f"3/3 new unlabelled incident ({args.scenario}) for the live demonstration ...")
    s, tr = simulate_run(ScenarioSpec(args.scenario, seed=args.seed, start_ts=now - 700, asset_id=cfg.asset_id))
    incs = ingest_run(cfg, mem, s, "demo-current", "simulator", tr, "live")
    for inc in incs:
        res = investigate(cfg, mem, inc.incident_id, baseline, mode=args.mode)
        top = res["report"]["hypotheses"][0]
        print(f"   incident #{inc.incident_id}: {res['verdict']} - {top['cause']} ({top['confidence']:.2f})")
        print(f"   report: {res['markdown_path']}")
    mem.commit()
    print(f"demo database ready: {cfg.db_path}\nNext: `ibb dashboard` (or `ibb api`).")


def cmd_evaluate(args, cfg):
    from .evaluation.runner import ALL_MODES, EvalConfig, load_recorded_runs, run_evaluation, simulated_runs

    modes = args.modes.split(",") if args.modes else list(ALL_MODES)
    if args.recorded:
        runs = load_recorded_runs(cfg.resolve("data/experiment_log.csv"), cfg.resolve("data/raw"), cfg.asset_id)
        if not runs:
            sys.exit("no recorded runs listed in data/experiment_log.csv with CSVs in data/raw/")
    else:
        ec = EvalConfig(n_baseline=args.n_baseline, n_train=args.n_train, n_test=args.n_test,
                        n_test_normal=args.n_test_normal, seed=args.seed, duration_s=args.duration)
        if args.pump:
            ec.faults.append("restricted_flow")
        runs = simulated_runs(ec, cfg.asset_id)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = cfg.resolve(cfg.settings["reports"]["evaluation_dir"]) / stamp
    res = run_evaluation(cfg, runs, cfg.resolve(f"data/eval-{stamp}.db"), out, modes)
    print((out / "summary.md").read_text())
    print(f"outputs: {out}")
    return res


def cmd_api(args, cfg):
    import uvicorn

    uvicorn.run("ibb.api.app:app", host=args.host, port=args.port, reload=False)


def cmd_dashboard(args, cfg):
    app = Path(__file__).parent / "dashboard" / "app.py"
    subprocess.run([sys.executable, "-m", "streamlit", "run", str(app), "--server.port", str(args.port)],
                   cwd=REPO_ROOT, check=False)


# ---------------------------------------------------------------------------- parser
def build_parser() -> argparse.ArgumentParser:
    from .acquisition.simulator import SCENARIOS
    from .agent.deterministic import MODES

    modes = [*MODES, "llm"]
    p = argparse.ArgumentParser(prog="ibb", description="Infrastructure Black Box")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create the database and register the asset")
    s.set_defaults(fn=cmd_init)

    def ingest_opts(s):
        s.add_argument("--experiment-id")
        s.add_argument("--split", default="live", help="baseline | train | test | live")
        s.add_argument("--no-detect", action="store_true", help="store data only (e.g. normal reference runs)")
        s.add_argument("--no-investigate", action="store_true")
        s.add_argument("--mode", choices=modes, help="investigator mode (default from settings.yaml)")

    s = sub.add_parser("simulate", help="run a simulated scenario through the full pipeline")
    s.add_argument("--scenario", choices=SCENARIOS, default="mechanical_imbalance")
    s.add_argument("--variant", choices=["frozen_temp", "current_dropout"])
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--duration", type=float, default=600)
    s.add_argument("--onset", type=float)
    s.add_argument("--ramp", type=float)
    s.add_argument("--realtime", action="store_true", help="pace samples in wall-clock time (live dashboard demo)")
    s.add_argument("--speed", type=float, default=10.0, help="realtime speed-up factor")
    s.add_argument("--csv", help="also write the raw samples to this CSV")
    ingest_opts(s)
    s.set_defaults(fn=cmd_simulate)

    s = sub.add_parser("record", help="record live data from the ESP32 (serial or MQTT)")
    s.add_argument("--source", choices=["serial", "mqtt"], default="serial")
    s.add_argument("--port")
    s.add_argument("--baud", type=int)
    s.add_argument("--label", help="ground-truth label for this run (normal, mechanical_imbalance, ...)")
    s.add_argument("--notes")
    s.add_argument("--duration", type=float, help="stop after N seconds")
    ingest_opts(s)
    s.set_defaults(fn=cmd_record)

    s = sub.add_parser("replay", help="replay a recorded CSV or raw .jsonl serial log")
    s.add_argument("file")
    s.add_argument("--label")
    ingest_opts(s)
    s.set_defaults(fn=cmd_replay)

    s = sub.add_parser("baseline", help="fit the normal baseline (+ Isolation Forest) from normal experiments")
    s.add_argument("--experiments", help="comma-separated experiment IDs (default: all labelled normal)")
    s.add_argument("--split")
    s.set_defaults(fn=cmd_baseline)

    s = sub.add_parser("investigate", help="(re)investigate an incident")
    s.add_argument("incident_id", type=int)
    s.add_argument("--mode", choices=modes)
    s.set_defaults(fn=cmd_investigate)

    s = sub.add_parser("review", help="human review: confirm / correct / inconclusive")
    s.add_argument("incident_id", type=int)
    s.add_argument("--decision", choices=["confirm", "correct", "inconclusive"], required=True)
    s.add_argument("--cause", help="confirmed cause (required for correct)")
    s.add_argument("--note")
    s.add_argument("--action", help="maintenance action taken")
    s.add_argument("--outcome")
    s.add_argument("--reviewer", default="technician")
    s.set_defaults(fn=cmd_review)

    s = sub.add_parser("incidents", help="list incidents")
    s.add_argument("--status")
    s.set_defaults(fn=cmd_incidents)

    s = sub.add_parser("maintenance", help="add a maintenance/technician note")
    s.add_argument("--note", required=True)
    s.add_argument("--action")
    s.add_argument("--outcome")
    s.add_argument("--incident-id", type=int)
    s.add_argument("--author", default="technician")
    s.set_defaults(fn=cmd_maintenance)

    s = sub.add_parser("demo", help="build a demo database with history and one fresh incident")
    s.add_argument("--scenario", choices=SCENARIOS, default="mechanical_imbalance")
    s.add_argument("--seed", type=int, default=4242)
    s.add_argument("--mode", choices=modes)
    s.add_argument("--keep", action="store_true", help="do not wipe the existing database")
    s.set_defaults(fn=cmd_demo)

    s = sub.add_parser("evaluate", help="run the controlled evaluation (baselines + ablations)")
    s.add_argument("--recorded", action="store_true", help="use recorded bench runs from data/experiment_log.csv")
    s.add_argument("--modes", help=f"comma-separated subset of {','.join(modes)}")
    s.add_argument("--n-baseline", type=int, default=6)
    s.add_argument("--n-train", type=int, default=4)
    s.add_argument("--n-test", type=int, default=5)
    s.add_argument("--n-test-normal", type=int, default=5)
    s.add_argument("--duration", type=float, default=600)
    s.add_argument("--seed", type=int, default=7)
    s.add_argument("--pump", action="store_true", help="include restricted_flow scenarios")
    s.set_defaults(fn=cmd_evaluate)

    s = sub.add_parser("api", help="start the FastAPI backend")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.set_defaults(fn=cmd_api)

    s = sub.add_parser("dashboard", help="start the Streamlit dashboard")
    s.add_argument("--port", type=int, default=8501)
    s.set_defaults(fn=cmd_dashboard)
    return p


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    args.fn(args, load_config())


if __name__ == "__main__":
    main()
