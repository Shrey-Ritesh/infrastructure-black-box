"""Message formats (see docs/TELEMETRY.md §7)."""

from __future__ import annotations

import math
from typing import Any

from .clock import iso

TELEMETRY_SCHEMA = "steelsim.telemetry/1"
EVENT_SCHEMA = "steelsim.event/1"
ACK_SCHEMA = "steelsim.command_ack/1"
SCENARIO_SCHEMA = "steelsim.scenario/1"

# Transport quality only. These never express a judgement about the process.
Q_GOOD, Q_STALE, Q_BAD, Q_MISSING = "good", "stale", "bad", "missing"


def _r(v: float | None, nd: int = 4) -> float | None:
    if v is None:
        return None
    v = float(v)
    if v != v or v in (math.inf, -math.inf):
        return None
    return round(v, nd)


def signal_value(v: float | None, q: str, sp: float | None = None) -> dict[str, Any]:
    d: dict[str, Any] = {"v": _r(v)}
    if sp is not None:
        d["sp"] = _r(sp)
    d["q"] = q
    return d


def telemetry(ts: float, seq: int, plant: str, unit: str, equipment: str,
              material: dict[str, Any], signals: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {
        "schema": TELEMETRY_SCHEMA,
        "ts": iso(ts),
        "seq": seq,
        "plant": plant,
        "unit": unit,
        "equipment": equipment,
        "material": {k: v for k, v in material.items() if v is not None},
        "signals": signals,
    }


def event(ts: float, plant: str, unit: str, equipment: str, name: str,
          material: dict[str, Any] | None = None, data: dict[str, Any] | None = None) -> dict[str, Any]:
    clean = {}
    for k, v in (data or {}).items():
        clean[k] = _r(v) if isinstance(v, float) else v
    return {
        "schema": EVENT_SCHEMA,
        "ts": iso(ts),
        "plant": plant,
        "unit": unit,
        "equipment": equipment,
        "material": {k: v for k, v in (material or {}).items() if v is not None},
        "event": name,
        "data": clean,
    }


def topic_for(msg: dict[str, Any]) -> str:
    schema = msg.get("schema")
    plant = msg.get("plant", "plant")
    if schema == TELEMETRY_SCHEMA:
        return f"plant/{plant}/{msg['unit']}/{msg['equipment']}/telemetry"
    if schema == EVENT_SCHEMA:
        return f"plant/{plant}/{msg['unit']}/{msg['equipment']}/events"
    if schema == ACK_SCHEMA:
        return f"plant/{plant}/commands/ack"
    if schema == SCENARIO_SCHEMA:
        return f"sim/{plant}/scenario"
    return f"plant/{plant}/misc"
