"""Live and recorded data sources. All yield `Sample` objects."""

from __future__ import annotations

import csv
import json
import queue
import time
from pathlib import Path
from typing import Iterator

from ..schema import CHANNELS, Sample
from .packet import PacketParser


def _with_host_ts(line: str) -> str:
    if line.startswith("{") and line.endswith("}") and '"host_ts"' not in line:
        return '{"host_ts":%.3f,%s' % (time.time(), line[1:])
    return line


def serial_source(port: str, baud: int, asset_id: str, raw_log: Path | None = None) -> Iterator[Sample]:
    """Read JSON lines from the ESP32 over USB serial. Optionally tee raw lines to a log file."""
    import serial  # pyserial

    parser = PacketParser(asset_id)
    log = open(raw_log, "a") if raw_log else None
    try:
        with serial.Serial(port, baud, timeout=2) as ser:
            while True:
                raw = ser.readline()
                if not raw:
                    continue
                line = raw.decode("utf-8", errors="replace").strip()
                if log and line:
                    log.write(_with_host_ts(line) + "\n")
                    log.flush()
                smp = parser.parse(line)
                if smp is not None:
                    yield smp
    finally:
        if log:
            log.close()


def mqtt_source(host: str, port: int, topic: str, asset_id: str) -> Iterator[Sample]:
    """Subscribe to the ESP32's MQTT telemetry topic."""
    import paho.mqtt.client as mqtt

    q: queue.Queue[str] = queue.Queue(maxsize=10_000)

    def on_message(_c, _u, msg):
        try:
            q.put_nowait(msg.payload.decode("utf-8", errors="replace"))
        except queue.Full:
            pass  # counted as sequence gaps by the parser

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.on_message = on_message
    client.connect(host, port)
    client.subscribe(topic, qos=0)
    client.loop_start()
    parser = PacketParser(asset_id)
    try:
        while True:
            smp = parser.parse(q.get())
            if smp is not None:
                yield smp
    finally:
        client.loop_stop()
        client.disconnect()


def jsonl_replay(path: Path, asset_id: str) -> Iterator[Sample]:
    """Replay a raw serial log captured with --raw-log (timestamps re-anchored)."""
    parser = PacketParser(asset_id)
    with open(path) as f:
        for line in f:
            smp = parser.parse(line)
            if smp is not None:
                yield smp


CSV_FIELDS = ["ts", "seq", "asset_id", *CHANNELS, "flags"]


def write_csv(samples: list[Sample], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(CSV_FIELDS)
        for s in samples:
            w.writerow([f"{s.ts:.3f}", s.seq, s.asset_id, *("" if s.values.get(c) is None else s.values[c] for c in CHANNELS), s.flags])


def csv_replay(path: Path) -> Iterator[Sample]:
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            yield Sample(
                ts=float(row["ts"]),
                seq=int(row["seq"]),
                asset_id=row["asset_id"],
                values={c: (float(row[c]) if row.get(c) not in (None, "") else None) for c in CHANNELS},
                flags=int(row.get("flags") or 0),
            )


def write_truth(truth: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(truth, indent=2))
