# Phase 2 hand-off: steel-plant source for `src/ibb`

This is the spec for connecting `steelsim` to the server pipeline in `src/ibb`. Implementing it is
Phase 2 work. Nothing here changes the simulator.

## What the server receives today vs. what steelsim sends

| | `src/ibb` today (motor bench) | `steelsim` |
|---|---|---|
| Assets | one (`motor-01`) | 6 units, 7 equipment streams (`eaf1`, `lf1`, `strand1`, `furnace1`, `hsm1`, `site`) |
| Packet | flat JSON line, fixed channels (`vib_rms`, `current_a`, `temp_c`, `rpm`, `flow_lpm`) | envelope with a `signals` map; ~290 signals |
| Rate | 10 Hz, every channel in every packet | per-signal rates (0.5 s … 60 s), batched per equipment and rate |
| Time | `t_ms` since ESP32 boot, anchored on the host | absolute ISO-8601 simulated time in `ts` |
| Gaps | `seq` per stream | `seq` per equipment stream (+ `q: "missing"` per signal) |
| Context | none | setpoints (`sp`), material IDs (`heat_id`, `ladle_id`, `slab_id`, `coil_id`), process events |

## Proposed adapter (`src/ibb/acquisition/steelsim_source.py`)

1. **Subscribe** to `plant/<plant_id>/+/+/telemetry` and `plant/<plant_id>/+/+/events` (MQTT), or replay a
   steelsim JSONL file. **Do not** subscribe to `sim/#`: that is the scenario log, kept for evaluation only.
2. **Asset mapping**: one asset per `(unit, equipment)`, e.g. `steel01/caster/strand1`. Add asset kinds to
   `configs/sensors.yaml` (or a new `configs/steel_assets.yaml`) with channel lists taken from
   `steelsim signals --format json`, including units and plausible ranges.
3. **Multi-rate alignment**: keep the native rates in storage. For feature windows, resample per asset to a
   common grid (e.g. 1 s, forward-fill up to 2× the signal's own period; leave longer gaps as missing).
4. **Quality**: map `q` to the existing flags. `missing` → `Q_MISSING`, `bad` → `Q_OUT_OF_RANGE`,
   `stale` → treated as missing. A `seq` jump → `Q_SEQ_GAP`.
5. **Setpoints**: store `sp` next to the value (column `<signal>__sp`), so features can use the
   value-vs-setpoint error and actuator position together.
6. **Events**: store process events (phase changes, taps, dips, lab results, slab/coil movements) in the
   event store as *context records*. They are plant facts, not detections, and give the investigator the
   operating phase and the material involved.
7. **Material genealogy**: keep `heat_id → ladle_id → slab_id → coil_id` from the event stream so an
   investigation can follow material across units (for example, a cold slab at the mill traced back to the
   ladle and the heat).
8. **Command channel** (closing the loop after human approval): publish to `plant/<plant_id>/commands`,
   read `plant/<plant_id>/commands/ack`. Accepted targets and limits are in `simulator/configs/plant.yaml`
   under `commands`.

## Evaluation using the scenario log

Every run can write a scenario log (`--scenario-log`, or `sim/<plant_id>/scenario` on MQTT). Each entry
records what was applied to the plant and when (`set`, `ramp`, `ramp_complete`, `maintenance`). Phase 2
can line these up against its own detections to measure detection delay and whether the proposed fix
matches what was applied. The live pipeline must never read it, just as `experiments.scenario_label` is
hidden from investigation tools today.

## Data sets

`steelsim dataset --out datasets/v1 --seeds 0 1 2` runs every scenario and writes telemetry, scenario
logs, a manifest and the signal catalogue side by side (optionally long-format Parquet with
`--parquet`). Split train/test by whole run, as `ibb evaluate` already does.
