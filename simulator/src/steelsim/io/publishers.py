"""Output sinks. Several can be active at once (``--out`` may be repeated)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from ..core.envelope import topic_for


def dumps(msg: dict[str, Any]) -> str:
    return json.dumps(msg, separators=(",", ":"), ensure_ascii=False)


class Publisher:
    def publish(self, msg: dict[str, Any]) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def close(self) -> None:
        pass


class MemoryPublisher(Publisher):
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    def publish(self, msg: dict[str, Any]) -> None:
        self.messages.append(msg)


class StdoutPublisher(Publisher):
    def publish(self, msg: dict[str, Any]) -> None:
        sys.stdout.write(dumps(msg) + "\n")

    def close(self) -> None:
        sys.stdout.flush()


class JsonlPublisher(Publisher):
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._f = open(self.path, "w", encoding="utf-8", buffering=1 << 20)

    def publish(self, msg: dict[str, Any]) -> None:
        self._f.write(dumps(msg) + "\n")

    def close(self) -> None:
        self._f.close()


class MqttPublisher(Publisher):
    def __init__(self, host: str = "localhost", port: int = 1883, client_id: str = "steelsim", qos: int = 0):
        import paho.mqtt.client as mqtt

        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
        self.client.connect(host, port)
        self.client.loop_start()
        self.qos = qos

    def publish(self, msg: dict[str, Any]) -> None:
        self.client.publish(topic_for(msg), dumps(msg), qos=self.qos)

    def close(self) -> None:
        self.client.loop_stop()
        self.client.disconnect()


class FanOut(Publisher):
    def __init__(self, pubs: list[Publisher]):
        self.pubs = pubs

    def publish(self, msg: dict[str, Any]) -> None:
        for p in self.pubs:
            p.publish(msg)

    def close(self) -> None:
        for p in self.pubs:
            p.close()


def from_uri(uri: str) -> Publisher:
    """stdout | jsonl://path | mqtt://host[:port] | memory://"""
    if uri in ("stdout", "-"):
        return StdoutPublisher()
    if uri.startswith("jsonl://"):
        return JsonlPublisher(uri[len("jsonl://"):])
    if uri.startswith("mqtt://"):
        rest = uri[len("mqtt://"):].rstrip("/")
        host, _, port = rest.partition(":")
        return MqttPublisher(host or "localhost", int(port or 1883))
    if uri.startswith("memory://"):
        return MemoryPublisher()
    if uri.endswith(".jsonl"):
        return JsonlPublisher(uri)
    raise ValueError(f"unknown output {uri!r} (use stdout, jsonl://path, mqtt://host:port)")
