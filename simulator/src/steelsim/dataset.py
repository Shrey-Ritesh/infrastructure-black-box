"""M12 — Dataset export: run scenarios and keep telemetry and scenario logs side by side.

Layout::

    <out>/manifest.json
    <out>/<scenario>_s<seed>.jsonl              telemetry + events + command acks (what the server sees)
    <out>/<scenario>_s<seed>.scenario.jsonl     what the scenario applied (for Phase 2 evaluation only)
    <out>/<scenario>_s<seed>.parquet            optional long format: ts, unit, equipment, signal, v, sp, q
    <out>/signals.json                          signal catalog
"""

from __future__ import annotations

import json
from pathlib import Path

from .core.config import list_scenarios


def jsonl_to_parquet(src: Path, dst: Path) -> None:
    import pandas as pd

    rows = []
    with open(src, encoding="utf-8") as f:
        for line in f:
            m = json.loads(line)
            if not m.get("schema", "").endswith("telemetry/1"):
                continue
            for name, sv in m["signals"].items():
                rows.append((m["ts"], m["unit"], m["equipment"], name, sv.get("v"), sv.get("sp"), sv.get("q")))
    df = pd.DataFrame(rows, columns=["ts", "unit", "equipment", "signal", "v", "sp", "q"])
    df["ts"] = pd.to_datetime(df["ts"])
    df.to_parquet(dst, index=False)


def export_dataset(out: str | Path, scenarios: list[str] | None = None, duration: str | None = None,
                   seeds: list[int] | None = None, parquet: bool = False) -> dict:
    from .core.config import load_plant_config
    from .plant.plant import Plant
    from .runner import run

    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    names = scenarios or list_scenarios()
    manifest = {"runs": []}
    for name in names:
        for seed in seeds or [0]:
            stem = f"{name}_s{seed}"
            tele = out / f"{stem}.jsonl"
            slog = out / f"{stem}.scenario.jsonl"
            res = run(name, duration=duration, seed=seed, outputs=[f"jsonl://{tele}"], scenario_log_path=str(slog),
                      progress=False)
            entry = {"scenario": name, "seed": seed, "telemetry": tele.name, "scenario_log": slog.name,
                     "summary": res.summary, "wall_s": round(res.wall_s, 1)}
            if parquet:
                pq = out / f"{stem}.parquet"
                jsonl_to_parquet(tele, pq)
                entry["parquet"] = pq.name
            manifest["runs"].append(entry)
            print(f"[steelsim] {stem}: {res.summary}")
    (out / "signals.json").write_text(json.dumps(Plant(load_plant_config(), seed=0).signal_catalog(), indent=1))
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1))
    return manifest
