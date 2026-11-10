# Experiment protocol

The goal is a **versioned, labelled dataset** that can show which faults the chosen sensors can distinguish,
and whether temporal reconstruction and incident memory improve diagnosis.

## Run structure (each run ≈ 10 min)

1. Warm-up: run the motor normally for ≥ 5 min before recording, so the temperature is near steady state.
2. Start recording: `ibb record --label <label> --split <split> --experiment-id <id> --duration 600`.
3. Run **normal for the first ~3 min**.
4. Introduce the fault safely (see `safety.md`). **Write down the exact time** (`fault_onset_ts`, from the
   host clock: `date +%s`).
5. Keep running until the end of the run, or stop early if any safety limit is reached.
6. Remove the fault and record `fault_removed_ts`. Add a short note.

## Plan (minimum viable dataset)

| Label | Baseline runs | Train runs | Test runs |
|---|---:|---:|---:|
| normal | 6 | - | 5 |
| mechanical_imbalance | - | 4 | 5 |
| loose_mounting | - | 4 | 5 |
| increased_load | - | 4 | 5 |
| sensor_fault | - | 2 | 3 |

* Interleave labels across days (don't record all of one fault in one session) and re-mount the sensors
  between sessions, as happens in real use.
* Vary the fault magnitude (e.g. two offset masses, two brake settings) so the test set isn't trivial.
* **Test runs are frozen.** Never look at them while tuning thresholds or knowledge-base weights. If you
  do retune, record new test runs.
* Blind demo: one person introduces a fault without telling whoever runs the investigation.

## Logging

Every run gets a row in `data/experiment_log.csv`:

```
experiment_id,date,split,label,fault_onset_ts,fault_removed_ts,magnitude,operator,include,notes
```

* `include=no` for aborted or invalid runs (keep them, record why).
* `ibb record` saves every raw serial line to `data/raw/<experiment_id>.jsonl`. `ibb evaluate --recorded`
  replays these logs (or `data/raw/<experiment_id>.csv`, if present) for every `include=yes` row. Use the
  same `experiment_id` in the log and in `--experiment-id`. Raw logs are the dataset of record: back them up
  and version them.

## Analysis

`ibb evaluate --recorded` → `reports/evaluation/<timestamp>/` (metrics.json, summary.md, per_run.csv).
Report, at minimum:

* detection precision/recall/F1 and false alarms per normal run
* top-1/top-3 accuracy and confusion matrix **per method** (threshold → anomaly_profile → current_incident → full)
* how many misdiagnoses were flagged inconclusive vs. confidently wrong
* which fault pairs were *not* distinguishable (limitations section)
