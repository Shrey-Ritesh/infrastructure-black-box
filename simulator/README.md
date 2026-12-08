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
> about the telemetry it sends; a test (`test_simulation_only_no_judgement_in_stream`) enforces it.

## Quick start

```bash
cd simulator
pip install -e ".[mqtt,dev]"

steelsim scenarios                                   # list the 18 scenarios
steelsim run -s quick_check -o stdout | head         # 30 simulated minutes to the terminal
steelsim run -s normal_day -d 12h -o jsonl://runs/day.jsonl --scenario-log runs/day.scenario.jsonl
steelsim validate runs/day.jsonl --plots runs/plots  # plausibility checks + PNG plots
steelsim signals                                     # every published signal (287)
pytest                                               # 31 tests, ~1 min
python tools/scenario_matrix.py --workers 2          # all 18 scenarios at full length + effect checks (~25 min)
```

Live, with an MQTT broker (Docker):

```bash
docker compose up            # mosquitto + simulator (normal_day at 60x)
mosquitto_sub -h localhost -t 'plant/#' -v
# send a command (`ibb` does this when a person approves a fix):
mosquitto_pub -h localhost -t plant/steel01/commands -m '{"cmd_id":"c1","target":"caster.casting_speed_sp_mpm","value":0.85}'
```

Without Docker: `steelsim run -s normal_day --speed 60 -o mqtt://localhost:1883 --mqtt-commands mqtt://localhost:1883`.

`--speed 1` is real time, `--speed 60` one simulated minute per second, `--speed 0` (default) as fast as
possible (~400× real time on a laptop for the whole plant).

## Documents

| File | What it covers |
|---|---|
| [docs/BUILD_PLAN.md](docs/BUILD_PLAN.md) | Milestones M0–M12, done-criteria, and where each one is implemented |
| [docs/TELEMETRY.md](docs/TELEMETRY.md) | What each unit sends, how each value is generated, message formats and MQTT topics |
| [docs/SIGNALS.md](docs/SIGNALS.md) | Generated catalogue of all 287 signals (unit, rate, setpoint) |
| [docs/PHYSICS.md](docs/PHYSICS.md) | The models behind the numbers and the typical operating values used for validation |
| [docs/ADAPTER_SPEC.md](docs/ADAPTER_SPEC.md) | How `src/ibb` reads steelsim data |
| [docs/SCENARIO_RESULTS.md](docs/SCENARIO_RESULTS.md) | Every scenario run end to end, with checks that each condition shows up in the telemetry (`python tools/scenario_matrix.py`) |

## How it fits this repository

The rest of this repo (`src/ibb`) is the **server**: acquisition → features → detection →
incident memory → investigator → human review. `simulator/` is a **separate, self-contained package**.
It does not import from or change `src/ibb`; `ibb` connects through the message
format below, over MQTT, from a JSONL file, or by running steelsim in the same process (`ibb live`):

```
simulator/ (steelsim)                         src/ibb (server)         
┌──────────────────────────────┐   MQTT /    ┌─────────────────────────────────┐
│ physics → controllers →      │   JSONL     │ steel adapter → features →      │
│ sensor layer → publisher     │ ──────────▶ │ detection → investigator →      │
│                              │             │ proposed fix → human            │
│ command listener  ◀──────────┼─────────────┤ approved setpoint changes       │
└──────────────────────────────┘             └─────────────────────────────────┘
          │
          └── scenario log (conditions applied, for evaluation only        ; never on telemetry topics)
```

## Scenarios

Scenarios (`configs/scenarios/*.yaml`) change plant **inputs and physical parameters**, never output values;
the telemetry follows from the physics. There are normal ones (day, monsoon, winter, high output, low output,
grade changes, hot/cold charging, high-DRI scrap) and ones that change equipment or instrument condition
(equipment wear over a week, constrained cooling water, spray nozzle restriction, burner outage, EAF panel
water, porous plug wear, air-meter error, instrument drift/freeze/dropout). Write your own: see the docstring in
`src/steelsim/scenarios/engine.py`. Any parameter can be addressed as `unit.parameter`
(e.g. `caster.spray_zone3.nozzle_capacity`, `reheat.heating.burners_out`, `caster.sensor.tundish_temp_c.drift_rate`).

## Validation (12 h `normal_day`, seed 11)

| check | value | typical |
|---|---|---|
| EAF tap-to-tap | 53.4 min | 45–60 |
| EAF tap temperature | 1635 °C | 1620–1650 |
| EAF electrical energy | 442 kWh/t | 350–450 |
| LF treatment time | 41 min | 25–70 |
| Tundish superheat (median) | 24 °C | 15–35 |
| Tundish superheat (5th percentile) | 16 °C | 10–35 |
| Mould level std | 0.95 mm | < 3 |
| Mould water ΔT (broad face) | 5.3 °C | 5–10 |
| Shell thickness at mould exit | 15 mm | 10–25 |
| Metallurgical length | 13.5 m | 10–25 |
| Slab discharge temperature | 1236 °C | 1200–1250 |
| Reheat fuel use | 1.1 GJ/t | 0.9–1.7 |
| Finishing / coiling temperature | 882 / 598 °C | 850–900 / 550–650 |

These are plausibility checks against typical published values, not a calibration to a specific plant.

## Layout

```
simulator/
  pyproject.toml, Dockerfile, docker-compose.yml
  configs/plant.yaml             equipment sizes, nominal setpoints, accepted commands
  configs/scenarios/*.yaml       operating-condition scenarios
  examples/commands.jsonl        timed commands for --commands-file
  src/steelsim/
    core/                        clock, RNG streams, message envelope, Unit base, steel properties, config
    instrumentation/             sensor model (noise, lag, drift, quantisation, dropout), PID, valves
    units/                       eaf.py, lf.py, caster.py, reheat.py, mill.py, utilities.py
    plant/                       plant.py (SimPy orchestration), ladles.py, material.py
    scenarios/engine.py          scenario loader and runner (+ separate scenario log)
    io/                          publishers (stdout, JSONL, MQTT), command processor
    runner.py, cli.py, validate.py, dataset.py, testing.py
  tools/scenario_matrix.py       end-to-end run of every scenario with effect checks
  tests/
```
