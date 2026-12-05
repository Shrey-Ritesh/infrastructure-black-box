"""M10 — Command interface.

The plant accepts operator-level commands (for example a setpoint change or a maintenance action that a
human approved in Phase 2). Commands arrive on MQTT ``plant/<id>/commands`` or from a JSONL file, are
checked against a whitelist with limits (configs/plant.yaml → commands), applied after a realistic delay,
and acknowledged on ``plant/<id>/commands/ack``.

Command format::

    {"cmd_id": "c-001", "target": "caster.casting_speed_sp_mpm", "value": 0.85}
    {"cmd_id": "c-002", "action": "maintenance", "target": "caster.spray_zone3"}
    {"cmd_id": "c-003", "target": "utilities.cw_pump3", "value": true}

In a commands file each line may also carry ``"at": "HH:MM"`` (time from the start of published data).
"""

from __future__ import annotations

import fnmatch
import json
import queue
import threading
from pathlib import Path
from typing import Any

from ..core.clock import iso, parse_clock_time
from ..core.envelope import ACK_SCHEMA


class CommandProcessor:
    def __init__(self, plant, cfg: dict[str, Any] | None = None):
        self.plant = plant
        cfg = cfg if cfg is not None else plant.cfg.get("commands", {})
        self.setpoints: dict[str, Any] = cfg.get("setpoints", {})
        self.delay = tuple(cfg.get("apply_delay_s", [2, 6]))
        self.maint_s = float(cfg.get("maintenance_duration_s", 900))
        self.inbox: queue.Queue[dict[str, Any]] = queue.Queue()
        self.scheduled: list[tuple[float, dict[str, Any]]] = []     # (apply_at, command)
        self.timed: list[tuple[float, dict[str, Any]]] = []          # from a commands file
        self.rng = plant.rng.get("commands")
        self.t0 = plant.clock.t
        self._mqtt = None
        plant.step_hooks.append(self._hook)

    # ---- sources --------------------------------------------------------------------------
    def submit(self, cmd: dict[str, Any]) -> None:
        self.inbox.put(dict(cmd))

    def load_file(self, path: str | Path) -> None:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                c = json.loads(line)
                self.timed.append((parse_clock_time(c.pop("at", 0)), c))
        self.timed.sort(key=lambda x: x[0])

    def listen_mqtt(self, host: str, port: int = 1883) -> None:
        import paho.mqtt.client as mqtt

        topic = f"plant/{self.plant.plant_id}/commands"

        def on_message(_c, _u, msg):
            try:
                self.submit(json.loads(msg.payload.decode("utf-8")))
            except Exception as e:  # malformed payloads are acknowledged as rejected
                self.submit({"cmd_id": None, "_malformed": str(e)})

        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"steelsim-cmd-{self.plant.plant_id}")
        client.on_message = on_message
        client.connect(host, port)
        client.subscribe(topic, qos=1)
        client.loop_start()
        self._mqtt = client

    def close(self) -> None:
        if self._mqtt is not None:
            self._mqtt.loop_stop()
            self._mqtt.disconnect()

    # ---- validation -----------------------------------------------------------------------
    def _limits(self, target: str) -> Any:
        for pat, lim in self.setpoints.items():
            if fnmatch.fnmatchcase(target, pat):
                return lim
        return None

    def validate(self, cmd: dict[str, Any]) -> str | None:
        if "_malformed" in cmd:
            return f"malformed command: {cmd['_malformed']}"
        target = cmd.get("target")
        if not isinstance(target, str) or "." not in target:
            return "missing or invalid 'target'"
        if cmd.get("action") == "maintenance":
            head = target.split(".", 1)[0]
            if head not in self.plant.by_name:
                return f"unknown unit {head!r}"
            return None
        lim = self._limits(target)
        if lim is None:
            return f"target {target!r} is not an accepted command"
        if "value" not in cmd:
            return "missing 'value'"
        v = cmd["value"]
        try:
            self.plant.get_param(target)
        except Exception as e:
            return f"unknown parameter: {e}"
        if lim == "bool":
            if not isinstance(v, bool):
                return "value must be true or false"
            return None
        try:
            fv = float(v)
        except (TypeError, ValueError):
            return "value must be a number"
        lo, hi = lim
        if not (lo <= fv <= hi):
            return f"value {fv} outside limits [{lo}, {hi}]"
        return None

    # ---- applying --------------------------------------------------------------------------
    def _ack(self, cmd: dict[str, Any], status: str, detail: str = "") -> None:
        msg = {"schema": ACK_SCHEMA, "ts": iso(self.plant.clock.ts), "plant": self.plant.plant_id,
               "cmd_id": cmd.get("cmd_id"), "target": cmd.get("target"), "status": status}
        if "value" in cmd:
            msg["value"] = cmd["value"]
        if detail:
            msg["detail"] = detail
        self.plant._emit(msg)

    def _hook(self, dt: float) -> None:
        now = self.plant.clock.t
        rel = now - self.t0
        while self.timed and self.timed[0][0] <= rel:
            self.submit(self.timed.pop(0)[1])
        while True:
            try:
                cmd = self.inbox.get_nowait()
            except queue.Empty:
                break
            err = self.validate(cmd)
            if err:
                self._ack(cmd, "rejected", err)
                continue
            if cmd.get("action") == "maintenance":
                delay = float(cmd.get("duration_s", self.maint_s))
            else:
                delay = float(self.rng.uniform(*self.delay))
            self.scheduled.append((now + delay, cmd))
            self._ack(cmd, "accepted", f"applies in {delay:.0f} s")
        if self.scheduled:
            due = [c for c in self.scheduled if c[0] <= now]
            self.scheduled = [c for c in self.scheduled if c[0] > now]
            for _, cmd in due:
                try:
                    if cmd.get("action") == "maintenance":
                        detail = self.plant.maintenance(cmd["target"])
                    else:
                        self.plant.set_param(cmd["target"], cmd["value"])
                        detail = ""
                    self._ack(cmd, "applied", detail)
                except Exception as e:
                    self._ack(cmd, "rejected", str(e))
