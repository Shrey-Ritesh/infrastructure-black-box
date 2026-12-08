# How `src/ibb` uses steelsim

Implemented in `src/ibb/acquisition/sources.py` (sources and commands) and `src/ibb/features/indicators.py`.

1. **Input**: in-process simulator, MQTT (`plant/<id>/+/+/telemetry`, `plant/<id>/+/+/events`,
   `plant/<id>/commands/ack`) or a saved JSONL file. `sim/#`, the scenario log, is never read.
2. **Assets**: one per plant unit, e.g. `steel01/caster`.
3. **Different sample rates**: each signal is averaged over one-minute windows. Raw samples are not stored.
4. **Quality**: values marked `missing`, `bad` or `stale` are left out, and each signal's missing share is kept.
5. **Process events** (taps, phases, slabs, coils) are stored as context, with heat, ladle, slab and coil IDs, so
   material can be traced across units.
6. **Commands**: only fixes a person approved go to `plant/<id>/commands`. Acks update the fix's status.

Ground truth for evaluation comes from the run definitions in `src/ibb/evaluation/faults.py`.
