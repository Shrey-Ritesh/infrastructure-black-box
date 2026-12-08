"""Command-line interface: `ibb <command>`."""

from __future__ import annotations

import argparse
import datetime as dt
import subprocess
import sys
import time
from pathlib import Path

from .agent.coordinator import investigate
from .agent.deterministic import MODES
from .config import REPO_ROOT, load_config
from .investigation_tools.knowledge import CAUSES
from .memory.db import Memory
from .ml.classifier import MODEL_FILE
from .ml.monitor import load_models
from .pipeline import PlantPipeline, approve_fix, build_baselines, load_baseline, register_run
from .schema import UNITS, asset_id, unit_of


def _stamp() -> str:
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S")


def _when(ts: float | None) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else "-"


def _investigator(cfg, mem, mode):
    def cb(inc):
        res = investigate(cfg, mem, inc.incident_id, load_baseline(mem, inc.asset_id), mode=mode)
        top = res["report"]["hypotheses"][0]
        print(f"  incident #{inc.incident_id} on {unit_of(inc.asset_id)} [{inc.trigger}]: {res['verdict']} - "
              f"{top['cause']} ({top['confidence']:.2f})", flush=True)
        if fix := res["report"]["proposed_fix"]["text"]:
            print(f"    proposed fix: {fix}   (approve in the dashboard or with `ibb approve {inc.incident_id}`)", flush=True)
    return cb


def cmd_demo(args, cfg):
    """Baseline + confirmed history for every fault, so live runs have something to compare with."""
    from .evaluation.faults import FAULTS, RunSpec
    from .evaluation.runner import baseline_specs, confirm_truth, ingest, simulate_all

    mem = Memory(cfg.db_path)
    if mem.experiments():
        if not args.reset:
            sys.exit(f"{cfg.db_path} already has data. Use `ibb demo --reset` to delete it and start again.")
        for e in mem.experiments():
            mem.delete_experiment(e["experiment_id"])
        mem.conn.execute("DELETE FROM maintenance_actions")
        mem.commit()
    t = time.time() - 30 * 86400
    specs = baseline_specs(1000, 12.0, t)
    specs += [RunSpec(f"history-{f}", f, "train", 2000 + i, t + (5 + i) * 86400) for i, f in enumerate(FAULTS)]
    print(f"simulating 4 normal runs and {len(FAULTS)} past faults (a few minutes) ...", flush=True)
    base = []
    for run in simulate_all(specs, args.workers):
        if run.spec.split == "baseline":
            ingest(cfg, mem, run, detect=False)
            base.append(run.spec.experiment_id)
            if len(base) == 4:
                build_baselines(mem, cfg.plant_id, base)
            continue
        incs = ingest(cfg, mem, run)
        confirm_truth(cfg, mem, run, incs)
        print(f"  {run.spec.label}: {len(incs)} incident(s)", flush=True)
    print(f"ready: {cfg.db_path}\nNext: `ibb live` in one terminal and `ibb dashboard` in another.")


def cmd_live(args, cfg):
    """Run the plant (or listen to one over MQTT), investigate incidents and send approved fixes back."""
    from .acquisition.sources import MqttSource, SimSource, send_approved

    mem = Memory(cfg.db_path)
    eid = f"live-{'mqtt' if args.mqtt else Path(args.scenario).stem}-{_stamp()}"
    register_run(mem, cfg.plant_id, eid, "mqtt" if args.mqtt else "simulator")
    pipe = PlantPipeline(cfg, mem, eid, on_investigate=_investigator(cfg, mem, args.mode),
                         ml_models=load_models(cfg.resolve(MODEL_FILE)))
    src = None

    def on_message(m):
        if m.get("schema") == "steelsim.command_ack/1":
            print(f"  plant: {m['target']} {m['status']} {m.get('detail', '')}", flush=True)
        if pipe.push(m):
            send_approved(mem, eid, src.send)
            if int(pipe.last_ts) % 1800 == 0:
                print(f"  plant time {_when(pipe.last_ts)}", flush=True)

    print(f"run {eid} (Ctrl+C to stop)", flush=True)
    try:
        if args.mqtt:
            host, _, port = args.mqtt.partition(":")
            src = MqttSource(host or cfg.settings["mqtt"]["host"], int(port or cfg.settings["mqtt"]["port"]), cfg.plant_id)
            src.run(on_message)
        else:
            print("  warming up the plant ...", flush=True)
            src = SimSource(args.scenario, on_message, args.seed, args.speed, start=time.time())
            src.run(args.hours * 3600 if args.hours else None)
    except KeyboardInterrupt:
        print("\n  stopped")
    incs = pipe.finish()
    print(f"run {eid}: {len(incs)} incident(s)")


def cmd_replay(args, cfg):
    from .acquisition.sources import replay

    mem = Memory(cfg.db_path)
    eid = f"replay-{Path(args.file).stem}-{_stamp()}"
    register_run(mem, cfg.plant_id, eid, "replay", "normal" if args.normal else None, split="baseline" if args.normal else "live")
    pipe = PlantPipeline(cfg, mem, eid, detect=not args.normal, on_investigate=_investigator(cfg, mem, args.mode),
                         ml_models=load_models(cfg.resolve(MODEL_FILE)))
    for m in replay(Path(args.file)):
        pipe.push(m)
    print(f"run {eid}: {len(pipe.finish())} incident(s)")


def cmd_baseline(args, cfg):
    mem = Memory(cfg.db_path)
    ids = [e["experiment_id"] for e in mem.experiments(split="baseline")]
    build_baselines(mem, cfg.plant_id, ids)
    print(f"learned normal behaviour from {len(ids)} run(s) for {len(UNITS)} units")


def cmd_incidents(args, cfg):
    mem = Memory(cfg.db_path)
    for i in mem.incidents(status=args.status):
        inv = mem.latest_investigation(i["incident_id"])
        top = inv["report"]["hypotheses"][0]["cause"] if inv else "(not investigated)"
        print(f"#{i['incident_id']:<4d} {_when(i['start_time'])}  {unit_of(i['asset_id']):10s} {i['status']:16s} {top}"
              f"{'  confirmed=' + i['confirmed_cause'] if i['confirmed_cause'] else ''}")


def _get_incident(mem, iid):
    inc = mem.incident(iid)
    if inc is None:
        sys.exit(f"incident {iid} not found")
    return inc


def cmd_investigate(args, cfg):
    mem = Memory(cfg.db_path)
    inc = _get_incident(mem, args.incident_id)
    res = investigate(cfg, mem, args.incident_id, load_baseline(mem, inc["asset_id"]), mode=args.mode)
    print(Path(res["markdown_path"]).read_text())


def cmd_approve(args, cfg):
    mem = Memory(cfg.db_path)
    try:
        approve_fix(mem, args.incident_id, args.reviewer)
    except ValueError as e:
        sys.exit(str(e))
    print("approved:", mem.latest_investigation(args.incident_id)["report"]["proposed_fix"]["text"])


def cmd_review(args, cfg):
    mem = Memory(cfg.db_path)
    inc = _get_incident(mem, args.incident_id)
    inv = mem.latest_investigation(args.incident_id)
    cause = args.cause or (inv["report"]["hypotheses"][0]["cause"] if args.decision == "confirm" and inv else None)
    if args.decision != "inconclusive" and not cause:
        sys.exit("pass --cause")
    mem.add_review(args.incident_id, args.decision, cause, args.reviewer, args.note, inv["investigation_id"] if inv else None)
    if args.note:
        mem.add_maintenance(inc["asset_id"], args.note, "", "", args.incident_id, args.reviewer)
    mem.commit()
    print(f"incident #{args.incident_id}: {args.decision} ({cause or '-'}) recorded")


def cmd_evaluate(args, cfg):
    from .evaluation.runner import EvalConfig, run_evaluation

    stamp = _stamp()
    out = cfg.resolve(cfg.settings["reports"]["evaluation_dir"]) / stamp
    run_evaluation(cfg, EvalConfig(args.n_train, args.n_test, args.n_normal, seed=args.seed, workers=args.workers),
                   ":memory:", out, args.modes.split(",") if args.modes else None)
    print((out / "summary.md").read_text())
    print(f"outputs: {out}")


def cmd_train(args, cfg):
    """Train the ML classifier and compare it with the rules."""
    from .ml.compare import compare, train_model

    folder, model = cfg.resolve("data/ml"), cfg.resolve(MODEL_FILE)
    if not args.compare_only:
        train_model(cfg, folder, model, args.workers, 1.0)
    out = cfg.resolve(cfg.settings["reports"]["evaluation_dir"]) / f"ml-{_stamp()}"
    compare(cfg, folder, model, out, args.workers, 1.0)
    print((out / "ml_comparison.md").read_text())


def cmd_api(args, cfg):
    import uvicorn

    uvicorn.run("ibb.api.app:app", host="127.0.0.1", port=args.port)


def cmd_dashboard(args, cfg):
    app = Path(__file__).parent / "dashboard" / "app.py"
    subprocess.run([sys.executable, "-m", "streamlit", "run", str(app), "--server.port", str(args.port)],
                   cwd=REPO_ROOT, check=False)


def build_parser() -> argparse.ArgumentParser:
    modes = list(MODES)
    p = argparse.ArgumentParser(prog="ibb", description="Infrastructure Black Box for a steel plant")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_):
        s = sub.add_parser(name, help=help_)
        s.set_defaults(fn=fn)
        return s

    s = add("demo", cmd_demo, "build the database: normal behaviour + one confirmed past incident per fault")
    s.add_argument("--reset", action="store_true", help="delete the existing steel data first")
    s.add_argument("--workers", type=int, default=6)

    s = add("live", cmd_live, "run the simulated plant live and investigate incidents")
    s.add_argument("--scenario", default="caster_spray_restriction", help="steelsim scenario name or YAML file")
    s.add_argument("--speed", type=float, default=120.0, help="simulated seconds per real second (0 = as fast as possible)")
    s.add_argument("--hours", type=float, help="simulated hours (default: the scenario's own duration)")
    s.add_argument("--seed", type=int)
    s.add_argument("--mqtt", metavar="HOST[:PORT]", help="listen to a steelsim running elsewhere instead")
    s.add_argument("--mode", choices=modes)

    s = add("replay", cmd_replay, "analyse a telemetry file saved with `steelsim run -o jsonl://...`")
    s.add_argument("file")
    s.add_argument("--normal", action="store_true", help="store as a normal reference run (then run `ibb baseline`)")
    s.add_argument("--mode", choices=modes)

    add("baseline", cmd_baseline, "relearn normal behaviour from the stored normal runs")
    s = add("incidents", cmd_incidents, "list incidents")
    s.add_argument("--status")
    s = add("investigate", cmd_investigate, "(re)investigate an incident and print the report")
    s.add_argument("incident_id", type=int)
    s.add_argument("--mode", choices=modes)
    s = add("approve", cmd_approve, "approve the proposed fix; it is sent to the running plant")
    s.add_argument("incident_id", type=int)
    s.add_argument("--reviewer", default="engineer")
    s = add("review", cmd_review, "record the confirmed cause")
    s.add_argument("incident_id", type=int)
    s.add_argument("--decision", choices=["confirm", "correct", "inconclusive"], required=True)
    s.add_argument("--cause", choices=CAUSES)
    s.add_argument("--note", default="")
    s.add_argument("--reviewer", default="engineer")

    s = add("evaluate", cmd_evaluate, "measure detection and diagnosis on held-out simulated runs")
    s.add_argument("--modes", help=f"comma-separated subset of {','.join(modes)}")
    s.add_argument("--n-train", type=int, default=2)
    s.add_argument("--n-test", type=int, default=3)
    s.add_argument("--n-normal", type=int, default=2)
    s.add_argument("--seed", type=int, default=7)
    s.add_argument("--workers", type=int, default=6)

    s = add("train", cmd_train, "train the ML classifier and compare it with the rules (about 45 minutes the first time)")
    s.add_argument("--compare-only", action="store_true", help="keep the current model")
    s.add_argument("--workers", type=int, default=6)

    s = add("api", cmd_api, "start the FastAPI backend")
    s.add_argument("--port", type=int, default=8000)
    s = add("dashboard", cmd_dashboard, "start the dashboard")
    s.add_argument("--port", type=int, default=8501)
    return p


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    args.fn(args, load_config())


if __name__ == "__main__":
    main()
