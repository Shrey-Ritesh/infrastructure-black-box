# Architecture

| Step | Code | What it does |
|---|---|---|
| 1. Plant | `simulator/` | Physics-based signals, process events, accepts commands |
| 2. Input | `acquisition/sources.py` | Simulator in-process, MQTT or file |
| 3. Indicators | `features/indicators.py` | One-minute averages, and ratios that should stay constant while healthy |
| 4. Detection | `detection/` | Compares indicators with learned normal values; a limit must be passed for several windows |
| 5. Incidents | `event_store/incidents.py` | Groups a unit's events into one incident |
| 6. Memory | `memory/` | SQLite: windows, events, incidents, investigations, reviews, commands |
| 7. Investigation | `investigation_tools/`, `agent/` | Ranks causes against the evidence and confirmed history, proposes a fix |
| 8. Second opinion | `ml/` | Random Forest per unit; a disagreement adds an "inspect first" note |
| 9. People | `dashboard/`, `api/`, `cli.py` | Review the cause, approve the fix |
| Evaluation | `evaluation/` | Labelled runs with known faults. Detection and investigation never import it |

## Design decisions

* **Indicators, not raw alarms.** A controller hides many faults: when spray nozzles block, the valve opens further
  and flow stays normal. So `ibb` watches flow relative to pressure, which falls as soon as the nozzles block.
* **Normal is learned** per unit from fault-free runs in four climates.
* **Order in time is evidence, not proof.** A cause is a hypothesis until a person confirms it.
* **"None of these" is a candidate**, so weak evidence gives an inconclusive verdict.
* **History is human-confirmed only**, from the same unit.
* **The answers stay hidden.** The pipeline never reads the scenario log, and tools and API never return labels.
* **Nothing reaches the plant without approval.** An approved fix is stored as a command, sent once, and tracked
  until the plant reports it applied.
* **No paid service.** Rules and the ML classifier both run offline on one computer.
