"""steelsim command line.

    steelsim run --scenario normal_day --speed 60 --out mqtt://localhost:1883
    steelsim run --scenario summer_high_output --duration 8h --out jsonl://runs/summer.jsonl --scenario-log runs/summer.scenario.jsonl
    steelsim validate runs/summer.jsonl --plots runs/plots
    steelsim scenarios
    steelsim signals
    steelsim dataset --out datasets/v1 --duration 24h
"""

from __future__ import annotations

import argparse
import json
import sys


def _cmd_run(a: argparse.Namespace) -> int:
    from .runner import run

    outs = a.out or ["stdout"]
    res = run(a.scenario, duration=a.duration, seed=a.seed, outputs=outs, scenario_log_path=a.scenario_log,
              speed=a.speed, warmup=a.warmup, commands_file=a.commands_file, mqtt_commands=a.mqtt_commands,
              progress=not a.quiet)
    print(json.dumps({"summary": res.summary, "wall_s": round(res.wall_s, 1)}), file=sys.stderr)
    return 0


def _cmd_validate(a: argparse.Namespace) -> int:
    from .validate import validate_file

    report = validate_file(a.file, plots_dir=a.plots)
    print(report.render())
    return 0 if report.ok or not a.strict else 1


def _cmd_scenarios(a: argparse.Namespace) -> int:
    from .core.config import list_scenarios
    from .scenarios.engine import Scenario

    for name in list_scenarios():
        sc = Scenario.load(name)
        first = sc.description.splitlines()[0] if sc.description else ""
        print(f"{name:28s} {sc.duration_s / 3600:5.1f} h  {first}")
    return 0


def _cmd_signals(a: argparse.Namespace) -> int:
    from .core.config import load_plant_config
    from .plant.plant import Plant

    p = Plant(load_plant_config(), seed=0)
    cat = p.signal_catalog()
    if a.format == "json":
        print(json.dumps(cat, indent=1))
    else:
        for s in cat:
            sp = " (sp)" if s["has_setpoint"] else ""
            print(f"{s['unit']:10s} {s['equipment']:9s} {s['signal']:40s} {s['uom']:8s} {s['rate_s']:>5} s{sp}")
        print(f"{len(cat)} signals", file=sys.stderr)
    return 0


def _cmd_dataset(a: argparse.Namespace) -> int:
    from .dataset import export_dataset

    export_dataset(a.out, scenarios=a.scenarios, duration=a.duration, seeds=a.seeds, parquet=a.parquet)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="steelsim", description="Mini steel plant process simulator (simulation only).")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run a scenario and stream telemetry")
    r.add_argument("--scenario", "-s", default="normal_day", help="scenario name in configs/scenarios or a YAML path")
    r.add_argument("--duration", "-d", help="override scenario duration, e.g. 30m, 8h, 2d")
    r.add_argument("--seed", type=int, help="override scenario seed")
    r.add_argument("--speed", type=float, default=0.0, help="time scale: 1 = real time, 60 = 1 sim min per s, 0 = max")
    r.add_argument("--out", "-o", action="append", help="stdout | jsonl://path | mqtt://host:port (repeatable)")
    r.add_argument("--scenario-log", help="JSONL file for the scenario log (kept apart from telemetry)")
    r.add_argument("--warmup", help="silent settling time before publishing (default from plant.yaml)")
    r.add_argument("--commands-file", help="JSONL file of timed commands")
    r.add_argument("--mqtt-commands", help="listen for commands on mqtt://host:port")
    r.add_argument("--quiet", "-q", action="store_true")
    r.set_defaults(func=_cmd_run)

    v = sub.add_parser("validate", help="physical sanity checks and plots for a recorded run")
    v.add_argument("file")
    v.add_argument("--plots", help="directory for PNG plots (needs matplotlib)")
    v.add_argument("--strict", action="store_true", help="exit 1 if any check fails")
    v.set_defaults(func=_cmd_validate)

    s = sub.add_parser("scenarios", help="list available scenarios")
    s.set_defaults(func=_cmd_scenarios)

    g = sub.add_parser("signals", help="list every published signal")
    g.add_argument("--format", choices=["text", "json"], default="text")
    g.set_defaults(func=_cmd_signals)

    d = sub.add_parser("dataset", help="run several scenarios and export telemetry + scenario logs")
    d.add_argument("--out", required=True)
    d.add_argument("--scenarios", nargs="*", help="default: all")
    d.add_argument("--duration", help="override each scenario's duration")
    d.add_argument("--seeds", type=int, nargs="*", default=[0])
    d.add_argument("--parquet", action="store_true", help="also write long-format Parquet (needs pandas + pyarrow)")
    d.set_defaults(func=_cmd_dataset)

    a = ap.parse_args(argv)
    return a.func(a)


if __name__ == "__main__":
    sys.exit(main())
