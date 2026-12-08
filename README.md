# Infrastructure Black Box: steel plant

**A flight recorder and AI failure investigator for a steel plant** (SDG 9). Simulation only, no hardware.

`steelsim` simulates a mini steel plant: electric arc furnace → ladle furnace → continuous caster → reheating
furnace → hot strip mill, plus utilities. `ibb` watches its signals, spots abnormal behaviour, works out the likely
cause from the evidence and from similar past incidents, and proposes a fix. **A person approves the fix**, it is
sent to the simulated plant, and the plant recovers.

```
steelsim ── telemetry, process events ──▶ 1-minute indicators ─▶ events ─▶ incident ─▶ investigator
   ▲                                                                                       │
   └────────────── approved fix ◀── person approves in dashboard / CLI / API ◀── report + proposed fix
```

## Quick start

```bash
cd infrastructure-black-box
uv venv && source .venv/bin/activate
uv pip install -e "./simulator[mqtt,dev]" -e ".[dev]"

ibb demo          # once, a few minutes: learns normal behaviour and stores one past incident per fault
```

Then use two terminals, both with the venv activated:

```bash
ibb dashboard     # terminal 1: http://localhost:8501
ibb live          # terminal 2: spray nozzles in caster zone 3 slowly block
```

`ibb live` runs at 120 simulated seconds per second. When an incident appears, open **Incidents** in the dashboard,
read the diagnosis and press **Approve and send to the plant**.

```bash
ibb live --scenario reheat_burner_outage --speed 300    # any scenario in simulator/configs/scenarios
ibb incidents                                           # list incidents
ibb investigate 16                                      # print a report
ibb approve 16                                          # approve a fix without the dashboard
ibb review 16 --decision confirm --note "nozzles were scaled up"
ibb train                                               # retrain the ML classifier (about 45 min the first time)
ibb evaluate                                            # measure accuracy on held-out runs (slow)
ibb replay day.jsonl                                    # analyse a saved steelsim file
ibb live --mqtt localhost                               # listen to a steelsim running elsewhere
pytest                                                  # ibb tests (simulator tests: cd simulator && pytest)
```

All 18 scenarios with their commands: [scenario.md](scenario.md).

## Faults it can diagnose

| Unit | Causes |
|---|---|
| Arc furnace | wall-panel water leak, hearth lining wear |
| Ladle furnace | porous plug blockage |
| Caster | spray nozzle blockage, entry nozzle clogging, mould water restriction, steel too cold |
| Reheating furnace | burner outage, combustion-air meter error, recuperator fouling |
| Hot strip mill | bearing wear |
| Utilities | cooling fan outage, cooling tower fouling, pump wear |
| Any unit | faulty sensor |

Signs, inspections and fixes for each are in `src/ibb/investigation_tools/knowledge.py`; limits are in
`configs/thresholds.yaml`.

## Results

`ibb evaluate` (seed 7, not used for tuning) on 57 test runs with other fault locations, severities and climates:

| | Seed 7 | Seed 202 (looked at during development) |
|---|---|---|
| Faults detected | 45 of 45 | 29 of 30 (missed mild pump wear) |
| Cause and fix correct, of those detected | 45 of 45 | 29 of 29 |
| False alarms on fault-free runs | 0 of 12 | 1 of 6 (cold steel during slow casting) |
| Median time from fault start to first sign | 23 min | 25 min |

**Read these with care.** They are simulated, the indicators use the same kind of physics as the simulator, and each
run has one fault with its own clear sign. Even the simplest method (biggest alarm wins) scores 100% on seed 7, so this
test does **not** show that incident history or the AI improves diagnosis. That needs harder cases: two faults at
once, faults that look alike, or faults missing from the knowledge base.

## ML classifier

A Random Forest per plant unit, trained on 417 simulated runs, gives a second opinion on every incident. On 173 separate
test runs with a fault it named the right cause in 156, against 104 for the rules. It is much better on mild faults and
on faulty gauges that imitate a fault, but it got all 12 cases with gauge types it had never seen wrong. Full results
and limits: [docs/ml_results.md](docs/ml_results.md).

## Using Claude as the investigator

The default investigator follows fixed rules and works offline. To use Claude instead:

```bash
uv pip install -e ".[llm]"
export ANTHROPIC_API_KEY=...
ibb investigate 16 --mode llm        # or agent.provider: anthropic in configs/settings.yaml
```

Claude can only call read-only tools, and every event it cites is checked against the database. Commands come from
the knowledge base, never from text Claude writes. If Claude fails, the rule-based investigator takes over.

See [docs/architecture.md](docs/architecture.md) for the design and [simulator/README.md](simulator/README.md) for the plant.
