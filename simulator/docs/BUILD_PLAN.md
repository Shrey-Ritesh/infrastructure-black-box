# Build Plan

> **Status: M0–M12 implemented** on branch `simulator-build`. Each milestone below lists where it lives in
> the code. Validation results for a 12 h normal day are in the README.

| # | Implemented in |
|---|---|
| M0 | `core/clock.py`, `core/rng.py`, `core/envelope.py`, `core/unit.py`, `core/config.py`, `io/publishers.py`, `cli.py` |
| M1 | `instrumentation/sensor.py`, `instrumentation/control.py` |
| M2 | `units/reheat.py` |
| M3 | `units/mill.py` |
| M4 | `units/caster.py` |
| M5 | `units/lf.py`, `plant/ladles.py` |
| M6 | `units/eaf.py` |
| M7 | `plant/plant.py`, `plant/material.py` |
| M8 | `units/utilities.py` |
| M9 | `scenarios/engine.py`, `configs/scenarios/*.yaml` (18 scenarios) |
| M10 | `io/commands.py`, `configs/plant.yaml → commands` |
| M11 | `validate.py` (`steelsim validate`) |
| M12 | `Dockerfile`, `docker-compose.yml`, `dataset.py` (`steelsim dataset`), [ADAPTER_SPEC.md](ADAPTER_SPEC.md) |

The simulator is built in milestones. Each one ends with something that runs, streams data and
has tests, so the server side can start consuming telemetry early instead of waiting for the
whole plant.

**Order.** Shared infrastructure comes first. Then plant units, **simplest physics first** rather
than in plant-flow order. Then the units are linked into one plant. Each unit is first built
**standalone**, fed by a stub upstream source (for example, "a 100 t ladle at 1580 °C arrives
every 50 min"). Linking them replaces the stubs.

**Boundary, for every milestone.** No thresholds, alarms, anomaly flags or fault labels in the
telemetry. Control loops (PID) and normal sequence logic, which a real plant's PLC performs,
are part of the simulation. Judging the data is not.

| # | Milestone | Main output |
|---|---|---|
| M0 | Foundations | Clock, config, base classes, publishers, message envelope |
| M1 | Instrumentation layer | Sensor, PID and actuator models |
| M2 | Reheating furnace | First complete plant unit |
| M3 | Hot rolling mill | Second unit, linked to furnace |
| M4 | Continuous caster | Third unit (standalone, stub ladles) |
| M5 | Ladle furnace | Fourth unit, linked to caster |
| M6 | Electric arc furnace | Fifth unit, linked to ladle |
| M7 | Plant integration | One plant: heats → ladles → slabs → coils |
| M8 | Utilities and environment | Cooling water, power, ambient |
| M9 | Scenario engine | Operating conditions, variability, wear, disturbances |
| M10 | Command interface | Plant accepts setpoint changes from the server |
| M11 | Validation and calibration | Plots, sanity checks, realistic ranges |
| M12 | Packaging and Phase 2 hand-off | Docker, datasets, adapter spec |

---

## M0 — Foundations

**Goal:** a skeleton that can step time, hold state and publish messages. No physics yet.

Deliverables
- `simulator/pyproject.toml`: package `steelsim`, Python ≥ 3.10; deps `numpy`, `simpy`, `pyyaml`; extras `mqtt` (`paho-mqtt`) and `dev` (`pytest`, `matplotlib`).
- `core/clock.py`: simulated clock with a fixed physics step (`dt`, default 0.5 s), a time-scale factor (1×–1000×, or as fast as possible), and a simulated start timestamp.
- `core/rng.py`: one master seed, with independent child generators per unit and sensor, so adding a sensor does not change every other signal. Same seed gives the same run.
- `core/unit.py`: a `Unit` base class with `step(dt)`, `state`, `signals()`, `events()`.
- `core/signals.py`: signal registry (name, unit, sample rate, owning unit). A signal is published at its own rate, not every physics step.
- `core/envelope.py`: the message format from [TELEMETRY.md](TELEMETRY.md).
- `io/publishers.py`: `StdoutPublisher`, `JsonlPublisher`, `MqttPublisher` behind one interface. Multiple at once.
- `configs/plant.yaml`: first version, with equipment dimensions and nominal values.
- `cli.py`: `steelsim run --duration --speed --seed --out`.

Done when
- A dummy unit (a sine wave) publishes at 1 Hz to JSONL and to a local Mosquitto broker.
- Two runs with the same seed produce byte-identical JSONL.
- `--speed 60` runs one simulated hour in one real minute.

---

## M1 — Instrumentation layer

**Goal:** every value that leaves the simulator passes through a realistic sensor, and every
actuator responds like real equipment. Built once, reused by all units.

Deliverables
- `instrumentation/sensor.py`. A sensor turns a true value into a measured value:
  - Gaussian noise (σ from config)
  - first-order lag (time constant τ: thermocouples are slow, pressure sensors fast)
  - slow calibration offset that varies per run
  - quantisation (resolution) and range clipping
  - transmission imperfections: occasional dropped samples, jitter in timestamps
  - a quality field (`good`, `stale`, `bad`, `missing`) set by the *transport* (for example, value not updated). It never judges the process.
- `instrumentation/spot.py`: spot measurements, such as a bath temperature dip or a lab chemistry result. These are discrete events with a sampling delay (3–5 min for lab results).
- `instrumentation/pid.py`: PID with anti-windup, output clamping, output rate limits, bumpless setpoint changes, and auto/manual mode.
- `instrumentation/actuators.py`: valves (stroke time, deadband, flow characteristic), variable-speed drives (ramp limits), burners (turndown ratio), on/off pumps.

Done when
- Unit tests: a step change through a lagged sensor reaches 63% at τ; PID settles a first-order plant without windup; a valve cannot move faster than its stroke time.
- A demo tank (heater + PID + thermocouple) shows realistic overshoot and noise in a plot.

---

## M2 — Reheating furnace (first unit)

**Why first:** continuous operation, mostly thermal, no phase change. The easiest unit to get
right, and it exercises everything from M0–M1.

Physics (details in [PHYSICS.md](PHYSICS.md))
- 3–5 zones (preheat, heating, soak; top and bottom). Each zone is a heat balance: burner heat in, heat to slabs, wall losses, flue gas out.
- Slabs move through the zones on a walking beam at a pace set by the mill's demand.
- Slab heating by radiation, ∝ (T_zone⁴ − T_slab⁴). Surface and core are tracked separately (1D conduction through thickness), so the core lags the surface.
- Combustion: fuel flow sets heat release; air follows by an air/fuel ratio controller; flue O₂ and CO follow from stoichiometry.
- Recuperator preheats combustion air from flue gas (efficiency from config).
- Hot charge vs cold charge: slab entry temperature comes from upstream (stub at first: yard temperature or a caster-fed hot slab).

Telemetry: see [TELEMETRY.md § Reheating furnace](TELEMETRY.md#4-reheating-furnace).

Done when
- Furnace heats up from cold to operating temperature in a plausible time.
- At steady pace, slabs discharge at 1200–1250 °C with surface–core difference under ~30 °C.
- Fuel use per tonne is in a plausible range (~1.2–1.6 GJ/t for cold charge).
- Changing the pace (t/h) moves zone setpoints and fuel flow in a sensible way.

---

## M3 — Hot rolling mill

Physics
- Roughing passes, then 6 finishing stands (F1–F6). Each stand: thickness reduction, roll force from a simple flow-stress model (colder or harder steel needs more force), motor torque and current from force and speed.
- Mass flow is constant through the stands, so speed rises as thickness falls. Loopers keep tension between stands.
- Strip temperature: radiation and roll-contact losses, plus deformation heat.
- Run-out table: water cooling banks controlled to hit a target coiling temperature.
- Equipment condition signals that change with load and hours run: bearing temperatures, stand vibration RMS.
- Product schedule: thickness, width, grade per coil.

Link: the furnace discharges slabs on the mill's demand. The furnace pace now follows the mill.

Done when
- Finishing exit temperature ~850–900 °C and coiling ~550–650 °C for the default product.
- Roll forces and motor currents rise for thinner or harder products.
- Furnace and mill run together at a steady rate for 8 simulated hours with no drift in the energy balance.

---

## M4 — Continuous caster (standalone)

Physics
- **Tundish:** mass balance (ladle in, strand out) and heat loss. Superheat = tundish temperature − liquidus.
- **Mould level control:** level changes with inflow (stopper rod opening) minus outflow (casting speed). A PID moves the stopper to hold level.
- **Mould heat removal:** heat flux from shell to cooling water on 4 faces; water ΔT follows. A grid of mould thermocouples gives local temperatures.
- **Secondary cooling:** 6–8 spray zones; spray flow set from a table vs casting speed.
- **Strand thermal model:** 1D finite-difference conduction through slab thickness, stepped along the strand. Gives surface temperature per zone and shell thickness (≈ k·√t). Metallurgical length is where the core becomes solid.
- **Oscillation:** frequency and stroke tied to casting speed; friction signal.
- **Sequence logic:** ladle open → tundish fill → start cast → steady casting → ladle change (tundish level dips) → end of sequence. Slabs are cut to length as events.

Stub upstream: ladles arrive at a configurable interval and temperature.

Done when
- Mould level holds within a few mm at steady speed; a ladle change shows a realistic tundish level and temperature swing.
- Shell thickness at mould exit ~12–22 mm; metallurgical length plausible for slab size and speed.
- Throughput (t/min) matches width × thickness × speed × steel density.

---

## M5 — Ladle furnace

Physics
- Steel temperature: heat loss to the ladle lining (depends on ladle preheat and number of previous heats) and to the surface, plus arc reheating at ~3–5 °C/min.
- Argon stirring: flow vs back-pressure through the porous plug; stirring speeds up temperature and chemistry mixing.
- Alloy additions: change chemistry, and cool the bath by their heat of solution.
- Chemistry state (C, Mn, Si, S, Al) changes with additions and desulphurisation, reported as delayed lab samples.
- Ladle fleet: each ladle has an ID, a lining age and a preheat state, which affect heat loss.

Link: ladles go to the caster; caster stubs removed. Caster casting speed and ladle timing now interact.

Done when
- A heat from tap to caster loses and regains temperature realistically and arrives in the casting window under normal timing.
- Ladle shell temperature rises with lining age over many heats.

---

## M6 — Electric arc furnace

**Last unit because it is the hardest:** phase change, batch phases and strong nonlinearity.

Physics
- Phases: charging (1–2 scrap buckets) → bore-in → melting → flat bath / refining → tapping. Phase changes are events.
- Energy balance with **latent heat**: scrap must absorb sensible plus latent heat before liquid steel heats up. Track solid and liquid fractions.
- Arc: power from voltage tap and current; electrode regulator moves electrodes to hold current. Arc instability is high during bore-in and low at flat bath (noise on current and power).
- Chemical energy: O₂ lancing burns carbon (CO) and some iron; carbon injection and foamy slag change arc efficiency and panel heat load.
- Off-gas: temperature, CO/CO₂/O₂ from reaction rates and post-combustion; furnace pressure from fan suction vs gas generation.
- Water-cooled panels: heat load per panel ∝ arc radiation exposure.
- Electrode consumption over heats; transformer oil temperature from I²R heating.
- Scrap mix (heavy, shredded, pig iron, DRI) sets melting behaviour and energy use per heat.

Link: tapped steel fills a ladle; the ladle furnace stub is removed.

Done when
- Tap-to-tap ~45–60 min, tap temperature ~1620–1650 °C, electrical energy ~350–450 kWh/t.
- Different scrap mixes give visibly different power profiles and energy per tonne.

---

## M7 — Plant integration and scheduling

**Goal:** the five units run as one plant, with material moving between them.

Deliverables
- `plant/orchestrator.py`: SimPy processes for heats, ladles, cranes and transfer cars. Continuous physics runs inside each unit, stepped by the shared clock; SimPy handles queues, waits and material transfers.
- Material tracking: heat ID → ladle ID → slab IDs → coil IDs. Every telemetry message carries the IDs of the material it relates to.
- Production plan: sequence of grades and products, and a target rate.
- Hot charging: slabs go straight to the furnace (hot) or via the yard (cool down over hours).
- Realistic coupling, emerging from the physics and not from scripts: an EAF delay makes the ladle wait and cool, the caster slows or starves, and the furnace pace drops.

Done when
- 24 simulated hours run with consistent mass flow (tonnes tapped ≈ tonnes cast ≈ tonnes rolled ± inventory).
- Every message can be traced from coil back to heat.

---

## M8 — Utilities and environment

- **Ambient:** daily and seasonal temperature and humidity (configurable climate; Indian summer and monsoon presets are useful). Affects heat losses and cooling water.
- **Cooling water circuit:** cooling tower, pumps, supply and return temperatures. Supply temperature rises with ambient and with plant heat load, and feeds every water-cooled unit.
- **Compressed air, argon, oxygen supply** pressures.
- **Electrical:** total plant demand (EAF dominates), voltage at the bus, power factor.
- **Shift and calendar:** shift changes, planned maintenance windows, tariff periods.

Done when: one shared utility visibly affects several units at once (for example, a hot afternoon raises mould water inlet and furnace panel temperatures together).

---

## M9 — Scenario engine (operating conditions)

**Goal:** the user describes conditions; the simulator produces the resulting behaviour.

A scenario is a YAML file that sets conditions over time. It changes **inputs and physical
parameters**, never output values directly. The resulting telemetry follows from the physics.

```yaml
scenario: summer_high_output
duration: 12h
seed: 7
plant:
  ambient: {climate: india_summer}
  production: {grades: [SAE1008, SAE1020], hot_charge_ratio: 0.6}
conditions:
  - {at: "00:00", set: plant.target_tph, value: 122}
  - {at: "02:00", set: eaf.scrap_mix, value: {heavy: 0.5, shredded: 0.3, pig_iron: 0.0, dri: 0.2}}
  - {at: "04:30", ramp: caster.spray_zone3.nozzle_capacity, to: 0.7, over: 2h}
  - {at: "07:00", set: utilities.cooling_tower.fan2, value: false}
  - {at: "09:00", set: reheat.heating.burners_out, value: 1}
  - {at: "11:00", maintenance: caster.spray_zone3}
```

Kinds of conditions
- **Operating:** production rate, product mix, grades, hot vs cold charge, scrap mix, shift patterns.
- **Environmental:** ambient presets, heat waves, monsoon humidity.
- **Equipment state:** gradual wear and fouling (refractory thinning, heat-exchanger fouling, nozzle clogging, bearing wear, electrode consumption), sudden unavailability (a burner, pump or fan out of service), sensor-level conditions (drift, stuck value, dropout) applied in the sensor layer.
- **Random variation:** day-to-day spread in scrap quality, ladle preheat, operator timing, so that two "normal" days are never identical.

Scenario log
- Everything the scenario applied, with timestamps, is written to a **separate scenario log** (file, or a `sim/scenario` topic that the server pipeline does not subscribe to). It records what was *done to the plant*, not any judgement about the telemetry. Phase 2 can use it later to score its own detections.

Done when
- A library of 10+ scenarios exists, including several purely normal ones with different conditions.
- The same scenario and seed reproduce the same run exactly.

---

## M10 — Command interface

**Goal:** the plant can receive changes, so in Phase 2 a human-approved fix can be applied and its effect observed.

- `io/commands.py`: subscribe to `plant/<id>/commands`. Accept only a whitelisted set of operator-level actions: setpoint changes (casting speed, zone temperature, spray flow, air/fuel ratio, O₂ rate), mode changes (auto/manual), switching to a standby unit (backup pump, backup spray header), maintenance actions (for example, "replace nozzle", which resets that condition after a configured duration).
- Each command is checked against limits, applied with a realistic delay, and echoed as an event (`command_applied` or `command_rejected` with a reason).

Done when: changing casting speed over MQTT moves stopper position, mould level, spray flows and shell thickness, with realistic dynamics.

---

## M11 — Validation and calibration

- `steelsim validate <run.jsonl>`: plots per unit and automatic physical checks. These are checks on the **simulator's** correctness, run offline by developers, and are never part of the telemetry:
  - energy balance closure per unit
  - mass balance across the plant
  - all signals inside physically possible ranges
  - typical KPIs (kWh/t, GJ/t, tap-to-tap, yield) inside the ranges in [PHYSICS.md](PHYSICS.md)
- Compare against published typical values for each unit, and get a review from someone with plant experience if possible.
- Performance target: the full plant at ≥ 100× real time on a laptop.

---

## M12 — Packaging and Phase 2 hand-off

- `docker-compose.yml`: Mosquitto broker + simulator (+ optional InfluxDB/Grafana for viewing raw telemetry).
- Dataset export: long runs across the scenario library as JSONL/Parquet, with the matching scenario logs kept alongside.
- **Adapter spec for `src/ibb`:** the server currently expects the motor bench's flat 10 Hz packet (`vib_rms`, `current_a`, …). Phase 2 needs a steel-plant source in `src/ibb/acquisition/` that subscribes to the topics in [TELEMETRY.md](TELEMETRY.md), handles the multi-unit, multi-rate envelope, and maps signals to assets. This milestone writes that spec; implementing it belongs to Phase 2.

---

## Suggested timeline (one developer, part-time)

| Weeks | Milestones |
|---|---|
| 1 | M0, M1 |
| 2–3 | M2, M3 |
| 4–5 | M4, M5 |
| 6–7 | M6 |
| 8 | M7, M8 |
| 9 | M9, M10 |
| 10 | M11, M12 |

Telemetry is streaming from week 2, so the server side can start ingestion work in parallel.
