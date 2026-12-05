# Infrastructure Black Box

**An agentic AI system for temporal failure reconstruction and root-cause investigation** (SDG 9).

A flight recorder for a machine: it records a motor/pump's operating history, detects abnormal
behaviour, turns measurements into structured events, reconstructs how an incident unfolded, and
uses a tool-using AI investigator to produce an **evidence-linked** root-cause report for a human
to confirm, correct or mark inconclusive. Confirmed outcomes are stored and retrieved in later
investigations.

> **No hardware yet? Everything runs today.** A built-in simulator produces the same 10 Hz packet
> stream the ESP32 firmware will send, so the full pipeline, dashboard, investigator and evaluation
> work now. When the bench is built, switch the source from `simulate` to `record`. Nothing else changes.

## Steel plant simulator

[`simulator/`](simulator/README.md) holds `steelsim`, a separate process simulator for a mini steel plant
(EAF → ladle furnace → caster → reheating furnace → hot strip mill, plus utilities). It streams ~290 signals
of realistic telemetry over MQTT or JSONL for the server to consume. It only simulates; detection and fix
proposals are Phase 2. See [simulator/docs/ADAPTER_SPEC.md](simulator/docs/ADAPTER_SPEC.md) for how this
pipeline will ingest it.

## Quick start

```bash
cd infrastructure-black-box
python3 -m venv .venv && source .venv/bin/activate      # or: uv venv && source .venv/bin/activate
pip install -e ".[dev,llm]"

ibb demo            # builds data/blackbox.db: baseline + 8 confirmed past incidents + 1 new incident
ibb dashboard       # http://localhost:8501
pytest              # 22 tests: unit, integration (incl. API + mocked LLM loop), evaluation smoke test
```

Other useful commands:

```bash
ibb simulate --scenario loose_mounting --seed 3                   # one run through the full pipeline
ibb simulate --scenario increased_load --realtime --speed 10      # watch it live in the dashboard
ibb incidents                                                     # list incidents + AI verdicts
ibb investigate 9 --mode full                                     # (re)investigate, prints the report
ibb review 9 --decision confirm --note "rotor had added mass"     # human verification -> memory
ibb evaluate                                                      # baselines vs ablations, writes reports/evaluation/
ibb api                                                           # FastAPI at http://127.0.0.1:8000/docs
```

Scenarios: `normal`, `mechanical_imbalance`, `loose_mounting`, `increased_load`, `sensor_fault`,
`restricted_flow` (pump only).

## Using Claude as the investigator

The default investigator is **deterministic** (offline and reproducible). To use the Claude
tool-calling coordinator instead:

```bash
export ANTHROPIC_API_KEY=...            # or `ant auth login`
ibb investigate 9 --mode llm            # one investigation
# or make it the default: configs/settings.yaml -> agent.provider: anthropic
```

The LLM can only call bounded read-only tools (`src/ibb/investigation_tools/tools.py`). It must finish
with a schema-constrained `submit_report`, and every cited event or incident ID is checked against the
database. Invalid reports go back to the model to fix. If the LLM is unavailable or fails validation,
the system falls back to the deterministic investigator. Acquisition and storage never depend on the LLM.
Model: `claude-opus-5-5` with adaptive thinking and server-side refusal fallback enabled (see `settings.yaml`).

## When the hardware arrives

1. Wire the sensors ([docs/wiring.md](docs/wiring.md)) and read [docs/safety.md](docs/safety.md).
2. Flash `firmware/esp32_sensor_reader` (set `SIMULATE_SENSORS 1` first to test the USB path with a bare ESP32).
3. Record normal reference runs, then fit the baseline:
   ```bash
   ibb record --label normal --split baseline --no-detect --duration 600 --port /dev/cu.usbserial-XXXX
   ibb baseline
   ```
4. Run labelled fault trials following [docs/experiment_protocol.md](docs/experiment_protocol.md):
   ```bash
   ibb record --label mechanical_imbalance --split train --duration 600
   ```
5. List each run (with fault onset time) in `data/experiment_log.csv`, then run `ibb evaluate --recorded`.
   Raw serial logs are kept in `data/raw/<experiment_id>.jsonl`.

Retune `configs/thresholds.yaml` on **training runs only**. The knowledge-base weights in
`investigation_tools/knowledge.py` are starting points. Update them once real data shows which
faults your sensors can actually tell apart.

## Architecture

| Layer | Code | Output |
|---|---|---|
| 1. Physical asset | the bench (or `acquisition/simulator.py`) | behaviour under labelled conditions |
| 2. Sensor acquisition | `firmware/`, `acquisition/` (serial, MQTT, HTTP, CSV replay) | timestamped 10 Hz packets |
| 3. Signal processing & detection | `preprocessing/`, `features/`, `detection/` | feature windows, persistence-filtered events |
| 4. Infrastructure Memory | `memory/db.py` (SQLite), `event_store/`, `memory/similarity.py` | events, incidents, links, history |
| 5. Agentic investigation | `investigation_tools/`, `agent/` | ranked, evidence-linked report |
| 6. Dashboard & human review | `dashboard/app.py`, `api/app.py` | reviewed incident + stored verified outcome |

See [docs/architecture.md](docs/architecture.md) for the data model and design decisions.

## Evaluation

`ibb evaluate` runs the protocol from the concept doc. Splits are by **whole run**, and the
test runs never feed tuning or history. It compares four methods:

| Mode | What it uses |
|---|---|
| `threshold` | largest single-sensor deviation only (alerts baseline) |
| `anomaly_profile` | cross-sensor deviation profile, no temporal order, no history |
| `current_incident` | + temporal event order (timeline reconstruction) |
| `full` | + similar human-confirmed historical incidents |
| `llm` (optional) | Claude coordinator over the same tools |

Metrics: detection P/R/F1, false alarms per normal run, detection delay, top-1/top-3 accuracy,
confusion matrices, inconclusive handling, evidence validity, leading-sensor timeline accuracy,
retrieval hit@k, and investigation time.

> Results on simulated data only validate the software. They are **not experimental results**.
> Regenerate them on recorded bench runs before reporting anything.

## Repository layout

```
firmware/esp32_sensor_reader/   ESP32 Arduino sketch + config.h (pins, calibration, SIMULATE_SENSORS)
configs/                        sensors.yaml, thresholds.yaml, settings.yaml
src/ibb/
  acquisition/                  packet parser, serial/MQTT/CSV sources, simulator
  preprocessing/ features/      validation, windowing, feature extraction
  detection/                    baseline, rule state machines, Isolation Forest
  event_store/                  incident lifecycle, PRECEDED_BY / CO_OCCURRED_WITH links
  memory/                       SQLite Infrastructure Memory, incident signatures & similarity
  investigation_tools/          bounded tools + engineering knowledge base
  agent/                        deterministic & Claude coordinators, report schema/validation
  api/ dashboard/               FastAPI backend, Streamlit dashboard
  evaluation/                   protocol runner and metrics
  pipeline.py cli.py
tests/{unit,integration,evaluation}/
data/experiment_log.csv         ground-truth log template for bench trials
docs/                           architecture, wiring, safety, experiment protocol
```
