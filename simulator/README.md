# Steel Plant Simulator (`steelsim`)

A process simulator for a **mini steel plant**. It models how the plant behaves under different
working conditions and streams the resulting telemetry to the server, as a real plant's sensors
and PLCs would.

```
EAF (melt scrap) → Ladle Furnace (refine) → Continuous Caster → Reheating Furnace → Hot Rolling Mill
                                      + plant utilities (cooling water, power, ambient)
```

> **Scope: the simulator simulates. It does not detect, diagnose or alarm.**
> It produces the operating behaviour of the plant (temperatures, flows, powers, positions,
> setpoints, batch events) under the conditions a scenario sets. Detecting abnormal behaviour
> and proposing a fix for a human is **Phase 2** and lives on the server side
> (the existing `src/ibb` pipeline). Nothing in `simulator/` makes or labels any judgement
> about the telemetry it sends.

## Documents

| File | What it covers |
|---|---|
| [docs/BUILD_PLAN.md](docs/BUILD_PLAN.md) | Milestone-by-milestone build plan (M0–M12), with deliverables and done-criteria for each |
| [docs/TELEMETRY.md](docs/TELEMETRY.md) | Every metric each plant unit sends, its unit, rate and how it is generated, plus the message format and MQTT topics |
| [docs/PHYSICS.md](docs/PHYSICS.md) | The models behind the numbers: heat balances, controllers, sensor layer, and typical operating values |

## How it fits this repository

The rest of this repo (`src/ibb`) is the **server**: acquisition → features → detection →
incident memory → investigator → human review. Today it is fed by a small motor/pump bench
simulator (`src/ibb/acquisition/simulator.py`) or by an ESP32.

`simulator/` is a **separate, self-contained package** that produces a much richer industrial
data source. It does not import from or change `src/ibb`. The two connect only through the wire:

```
simulator/ (steelsim)                         src/ibb (server, Phase 2)
┌──────────────────────────────┐   MQTT /    ┌─────────────────────────────────┐
│ physics → controllers →      │   JSONL     │ steel adapter → features →      │
│ sensor layer → publisher     │ ──────────▶ │ detection → investigator →      │
│                              │             │ proposed fix → human            │
│ command listener  ◀──────────┼─────────────┤ approved setpoint changes       │
└──────────────────────────────┘             └─────────────────────────────────┘
          │
          └── scenario log (conditions applied, for Phase 2 evaluation only; never sent on telemetry topics)
```

## Planned layout

```
simulator/
  README.md
  pyproject.toml                 own package: steelsim (numpy, simpy, pyyaml, paho-mqtt)
  docs/                          this plan
  configs/
    plant.yaml                   equipment sizes, nominal setpoints, sensor specs, sample rates
    scenarios/*.yaml             operating-condition scenarios
  src/steelsim/
    core/                        clock, RNG, base Unit, signal registry, message envelope
    instrumentation/             sensor models, PID, actuators (valves, drives)
    units/                       eaf.py, ladle.py, caster.py, reheat.py, mill.py, utilities.py
    plant/                       SimPy orchestration: heats, ladles, slabs, coils, crane/transfer
    scenarios/                   scenario loader and condition scheduler
    io/                          publishers (stdout, JSONL, MQTT), command listener
    cli.py                       steelsim run | replay | validate
  tests/
  tools/                         plotting and sanity-check scripts
  docker-compose.yml             mosquitto + simulator
```

## Planned usage (once built)

```bash
cd simulator && pip install -e ".[mqtt,dev]"
steelsim run --scenario normal_day --speed 60 --out mqtt://localhost:1883
steelsim run --scenario summer_high_output --duration 8h --out jsonl://runs/summer.jsonl
steelsim validate runs/summer.jsonl        # plots and physical sanity checks (energy, mass, ranges)
```
