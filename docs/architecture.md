# Architecture

## Data flow

```
ESP32 (10 Hz JSON lines) ──serial/MQTT/HTTP──┐
Simulator (same packet format) ──────────────┤
CSV / raw-log replay ────────────────────────┘
        │
        ▼
 PacketParser ─ clock anchoring, sequence-gap & reboot flags
        ▼
 Validator ─ range/missing checks; invalid values -> None + per-channel flags (never "fixed")
        ▼
 Windower ─ 5 s windows: mean/std/min/max/rms/range/slope per channel, vib_crest, rpm_cv,
        │   valid fraction, frozen & dropout channels
        ▼
 EventDetector ─ z / delta / absolute-trend rules vs. normal baseline, persistence state machines,
        │        data-quality rules (frozen, dropout), optional Isolation Forest (supporting only)
        ▼
 IncidentManager ─ trigger (>=2 distinct event types | critical | data-quality), lookback, quiet-close,
        │          PRECEDED_BY / CO_OCCURRED_WITH links, incident signature
        ▼
 Infrastructure Memory (SQLite)
        ▼
 Investigator (deterministic or Claude) ── bounded tools ──> validated report ──> dashboard
        ▼
 Human review (confirm / correct / inconclusive) ──> confirmed outcome stored ──> future retrieval
```

## Key design decisions

* **The ESP32 sends features, not raw bursts.** Each packet carries the RMS and peak of an 80-sample, 1 kHz
  accelerometer burst. That keeps serial bandwidth small and the host pipeline simple. If spectral (FFT)
  features become necessary (e.g. to separate imbalance from looseness by the 1x-rpm peak), add a raw-burst
  mode to the firmware and spectral features to `features/extract.py`.
* **Persistence before events.** A rule must hold for `persist` consecutive windows to open an event and fail
  for `clear` windows to close it. Single noisy windows and short bench knocks never create events.
* **Baseline from normal runs across sessions.** Fitting on several normal runs captures run-to-run variation
  (remounting, ambient temperature), so z-scores are not over-sensitive. Without a stored baseline, the first
  `calibration_s` seconds of a run are used, which is less robust.
* **Temporal relations are not causal.** Links are stored as `PRECEDED_BY` / `CO_OCCURRED_WITH`. Causes appear
  only as hypotheses (`diagnoses`) or human-confirmed outcomes (`reviews`, `incidents.confirmed_cause`).
* **Ground truth is isolated.** `experiments.scenario_label` and `incidents.ground_truth_label` exist for
  evaluation only. No investigation tool or API response exposes them.
* **History visibility is explicit.** `ToolContext.history_experiment_ids` restricts which past incidents can be
  retrieved, so evaluation test runs cannot leak into history. In live use, only incidents that started earlier
  and were human-confirmed are retrievable.
* **One coordinator, few tools.** No multi-agent framework or graph database (concept doc §18). SQL tables hold
  the event graph. `networkx` can load `event_links` if graph analysis is needed later.
* **The LLM is optional and fenced.** Strict tool schemas, a schema-constrained final report, server-side ID
  validation, a confidence/margin policy that forces "inconclusive", and a deterministic fallback.

## Data model (Appendix B mapping)

| Concept doc record | Table | Notes |
|---|---|---|
| Measurement | `measurements` | wide format (one row per packet, one column per channel) plus `quality_flags`. Equivalent to the long `(sensor_name, value, unit)` form; units live in `configs/sensors.yaml` |
| Feature window | `feature_windows` | `features_json` holds all features of one window, `quality_json` its data quality |
| Event | `events` | + `severity`, `window_ids_json` (evidence references), `details_json` (rule, peak value) |
| Event link | `event_links` | `PRECEDED_BY`, `CO_OCCURRED_WITH` |
| (part of incident) | `incident_events` | `PART_OF_INCIDENT` |
| (similar to) | `incident_links` | `SIMILAR_TO`, written when similar cases are retrieved |
| Incident | `incidents` | + `trigger`, `signature_json`, `confirmed_cause` (human only) |
| Diagnosis | `diagnoses` | one row per hypothesis per investigation; status hypothesis -> confirmed/rejected after review |
| (investigation) | `investigations` | full report JSON, tool trace, validation warnings, timing |
| (`CONFIRMED_BY`) | `reviews` | human decision, confirmed cause, reviewer, note |
| Maintenance action | `maintenance_actions` | technician notes and repairs |

## Incident similarity

`signature = {sequence: ordered first-occurrence event types, profile: sustained peak z per key feature}`.
`similarity = 0.5 * LCS sequence similarity + 0.5 * cosine(profile)`. Only human-confirmed incidents are
candidates. In the `full` mode, their causes add a similarity-weighted vote to the rule-based scores.

## Investigation tools

| Tool | Purpose |
|---|---|
| `get_incident_overview` | time span, trigger, sensors, event types, data-quality events |
| `get_incident_timeline` | ordered events with IDs, offsets, observed vs. baseline, deviations, relations |
| `get_event_evidence` | rule, feature values across the event's windows, window quality |
| `get_feature_trend` | downsampled feature trend before/through the incident with baseline |
| `check_sensor_health` | valid fraction, frozen and dropout windows per channel |
| `find_similar_incidents` | confirmed past incidents, similarity, confirmed cause, maintenance notes |
| `get_maintenance_history` | technician notes before the incident |
| `get_fault_knowledge` | knowledge base: expected/leading/contradicting events, inspections |
| `evaluate_hypotheses` | transparent rule scoring per cause with supporting/contradicting event IDs |
| `submit_report` (LLM only) | schema-constrained final report, validated against memory |
