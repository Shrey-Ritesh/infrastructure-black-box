"""Parsing of ESP32 telemetry packets (one JSON object per line).

Firmware packet format (see firmware/esp32_sensor_reader):
    {"asset":"motor-01","seq":1234,"t_ms":123456,"vib_rms":0.21,"vib_peak":0.30,
     "current_a":0.81,"temp_c":36.2,"rpm":2994,"flow_lpm":null,"flags":0}

The ESP32 has no real-time clock, so `t_ms` is millis() since boot. The parser anchors
firmware time to the host clock on the first packet (and again after a reboot), which keeps
the ESP32's precise inter-sample spacing while giving absolute timestamps. Raw logs written by
`serial_source` carry the host receipt time ("host_ts") so replays reproduce the original times.
"""

from __future__ import annotations

import json
import time
from typing import Any

from ..schema import CHANNELS, Q_MISSING, Q_SENSOR_ERROR, Q_SEQ_GAP, Q_TIME_JUMP, Sample


def parse_packet_line(line: str) -> dict[str, Any] | None:
    line = line.strip()
    if not line or not line.startswith("{"):
        return None  # firmware debug output, boot banner etc.
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return None
    if "seq" not in obj or "t_ms" not in obj:
        return None
    return obj


class PacketParser:
    def __init__(self, default_asset_id: str, clock=time.time):
        self.default_asset_id = default_asset_id
        self.clock = clock
        self._anchor_host: float | None = None
        self._anchor_fw_ms: int | None = None
        self._last_seq: int | None = None
        self._last_fw_ms: int | None = None
        self.dropped_packets = 0
        self.malformed_lines = 0

    def parse(self, line: str) -> Sample | None:
        obj = parse_packet_line(line)
        if obj is None:
            if line.strip().startswith("{"):
                self.malformed_lines += 1
            return None
        return self.from_dict(obj)

    def from_dict(self, obj: dict[str, Any]) -> Sample:
        seq = int(obj["seq"])
        fw_ms = int(obj["t_ms"])
        flags = int(obj.get("flags", 0))

        rebooted = self._last_fw_ms is not None and fw_ms < self._last_fw_ms
        if self._anchor_host is None or rebooted:
            # host_ts is added by the host when logging raw lines, so replays keep the original wall-clock time
            self._anchor_host = float(obj["host_ts"]) if obj.get("host_ts") is not None else self.clock()
            self._anchor_fw_ms = fw_ms
            if rebooted:
                flags |= Q_TIME_JUMP
        elif self._last_seq is not None and seq > self._last_seq + 1:
            self.dropped_packets += seq - self._last_seq - 1
            flags |= Q_SEQ_GAP

        self._last_seq, self._last_fw_ms = seq, fw_ms
        ts = self._anchor_host + (fw_ms - self._anchor_fw_ms) / 1000.0

        values: dict[str, float | None] = {}
        for ch in CHANNELS:
            v = obj.get(ch)
            values[ch] = None if v is None else float(v)
        if any(values[c] is None for c in ("vib_rms", "current_a", "temp_c", "rpm")):
            flags |= Q_MISSING
        if obj.get("err"):
            flags |= Q_SENSOR_ERROR
        return Sample(ts=ts, seq=seq, asset_id=obj.get("asset", self.default_asset_id), values=values, flags=flags)
