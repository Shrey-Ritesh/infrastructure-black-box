"""Builds and runs a plant from a scenario + plant config."""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .core.clock import parse_duration
from .core.config import deep_merge, load_plant_config
from .io.commands import CommandProcessor
from .io.publishers import FanOut, JsonlPublisher, MemoryPublisher, Publisher, from_uri
from .plant.plant import Plant
from .scenarios.engine import Scenario, ScenarioRunner


@dataclass
class RunResult:
    plant: Plant
    summary: dict[str, Any]
    wall_s: float


def build(scenario: Scenario | None, seed: int | None = None, plant_config: dict[str, Any] | None = None,
          overrides: dict[str, Any] | None = None, outputs: list[Publisher] | None = None,
          scenario_log: Publisher | None = None, speed: float = 0.0, warmup: str | float | None = None):
    base = plant_config if plant_config is not None else load_plant_config()
    cfg = scenario.merged_config(base) if scenario else dict(base)
    cfg = deep_merge(cfg, overrides or {})
    if seed is None:
        seed = int(scenario.seed) if scenario and scenario.seed is not None else 0
    warm = parse_duration(warmup if warmup is not None else cfg.get("warmup", "1h"))
    out = FanOut(outputs or [])
    plant = Plant(cfg, seed=seed, emit=out.publish,
                  scenario_emit=(scenario_log.publish if scenario_log else None), speed=speed, warmup_s=warm)
    return plant, out


def run(scenario_name: str | None, duration: str | float | None = None, seed: int | None = None,
        outputs: list[str] | None = None, scenario_log_path: str | None = None, speed: float = 0.0,
        warmup: str | float | None = None, commands_file: str | None = None, mqtt_commands: str | None = None,
        overrides: dict[str, Any] | None = None, progress: bool = True,
        extra_outputs: list[Publisher] | None = None) -> RunResult:
    sc = Scenario.load(scenario_name) if scenario_name else None
    pubs: list[Publisher] = [from_uri(u) for u in (outputs or [])] + list(extra_outputs or [])
    slog = JsonlPublisher(scenario_log_path) if scenario_log_path else None
    plant, out = build(sc, seed, overrides=overrides, outputs=pubs, scenario_log=slog, speed=speed, warmup=warmup)
    t0 = time.time()
    plant.warmup()
    if sc is not None:
        ScenarioRunner(plant, sc)
    cmds = CommandProcessor(plant)
    if commands_file:
        cmds.load_file(commands_file)
    if mqtt_commands:
        host, _, port = mqtt_commands.replace("mqtt://", "").partition(":")
        cmds.listen_mqtt(host or "localhost", int(port or 1883))
    total = parse_duration(duration) if duration is not None else (sc.duration_s if sc else 3600.0)
    chunk = 3600.0
    done = 0.0
    try:
        while done < total - 1e-9:
            step = min(chunk, total - done)
            plant.run(step, publish=True)
            done += step
            if progress:
                print(f"[steelsim] {done / 3600:.1f}/{total / 3600:.1f} h simulated, wall {time.time() - t0:.0f} s",
                      file=sys.stderr)
    except KeyboardInterrupt:
        print("[steelsim] interrupted", file=sys.stderr)
    finally:
        cmds.close()
        out.close()
        if slog:
            slog.close()
    return RunResult(plant, plant.summary(), time.time() - t0)
