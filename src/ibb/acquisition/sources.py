"""Where plant messages come from: the simulator in this process, MQTT, or a saved .jsonl file.

Each source calls `on_message(msg)` for telemetry, process events and command acks. None of them passes on
the scenario log. Live sources also accept commands through `send`.
"""

from __future__ import annotations

import datetime as dt
import json
import queue
from pathlib import Path
from typing import Any, Callable, Iterator

OnMessage = Callable[[dict[str, Any]], None]


def replay(path: Path) -> Iterator[dict[str, Any]]:
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


class SimSource:
    """Runs steelsim in this process. `scenario` is a scenario name or a scenario dict."""

    def __init__(self, scenario: str | dict, on_message: OnMessage, seed: int | None = None, speed: float = 0.0,
                 start: float | None = None):
        from steelsim.io.commands import CommandProcessor
        from steelsim.io.publishers import Publisher
        from steelsim.runner import build
        from steelsim.scenarios.engine import Scenario, ScenarioRunner

        class _Callback(Publisher):
            def publish(self, msg):
                on_message(msg)

        sc = Scenario.from_dict(scenario) if isinstance(scenario, dict) else Scenario.load(scenario)
        over = {}
        if start is not None:
            over["start"] = dt.datetime.fromtimestamp(start, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.duration_s = sc.duration_s
        self.plant, _ = build(sc, seed, overrides=over, outputs=[_Callback()], speed=speed)
        self.plant.warmup()
        ScenarioRunner(self.plant, sc)
        self._commands = CommandProcessor(self.plant)

    def run(self, seconds: float | None = None) -> None:
        self.plant.run(self.duration_s if seconds is None else seconds)

    def send(self, cmd: dict[str, Any]) -> None:
        self._commands.submit(cmd)


class MqttSource:
    """Listens to a steelsim running elsewhere (e.g. `docker compose up` in simulator/)."""

    TOPICS = ("plant/{}/+/+/telemetry", "plant/{}/+/+/events", "plant/{}/commands/ack")

    def __init__(self, host: str, port: int, plant_id: str):
        import paho.mqtt.client as mqtt

        self.plant_id = plant_id
        self.q: queue.Queue[bytes] = queue.Queue()
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self.client.on_message = lambda _c, _u, m: self.q.put(m.payload)
        self.client.on_connect = lambda c, *_: [c.subscribe(t.format(plant_id), qos=1) for t in self.TOPICS]
        self.client.connect(host, port)
        self.client.loop_start()

    def run(self, on_message: OnMessage) -> None:
        try:
            while True:
                try:
                    on_message(json.loads(self.q.get(timeout=1.0)))
                except queue.Empty:
                    continue
        finally:
            self.client.loop_stop()
            self.client.disconnect()

    def send(self, cmd: dict[str, Any]) -> None:
        self.client.publish(f"plant/{self.plant_id}/commands", json.dumps(cmd), qos=1)


def send_approved(mem, experiment_id: str, send: OnMessage) -> None:
    """Forward fixes a human approved (in the dashboard, API or CLI) to the plant."""
    rows = mem.commands(experiment_id=experiment_id, status="approved")
    for c in rows:
        mem.set_command_status(c["command_id"], "sent")
    if rows:
        mem.commit()
    for c in rows:
        send({"cmd_id": f"ibb-{c['command_id']}", **c["command"]})
