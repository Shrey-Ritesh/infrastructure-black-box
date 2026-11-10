"""Core record types shared across layers (mirrors Appendix B of the concept doc)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

CHANNELS = ("vib_rms", "vib_peak", "current_a", "temp_c", "rpm", "flow_lpm")

# Quality flag bits (also produced by the ESP32 firmware, see firmware/config.h)
Q_OK = 0
Q_OUT_OF_RANGE = 1 << 0
Q_MISSING = 1 << 1
Q_SENSOR_ERROR = 1 << 2   # reported by firmware (e.g. DS18B20 returned -127)
Q_SEQ_GAP = 1 << 3        # packet(s) lost before this one
Q_TIME_JUMP = 1 << 4

# Ground-truth / diagnosis labels used across the system.
FAULT_LABELS = (
    "normal",
    "mechanical_imbalance",
    "loose_mounting",
    "increased_load",
    "sensor_fault",
    "restricted_flow",
)


@dataclass
class Sample:
    """One packet from the acquisition layer (ESP32 or simulator)."""

    ts: float                    # epoch seconds (host clock, or firmware-synced)
    seq: int
    asset_id: str
    values: dict[str, float | None]
    flags: int = Q_OK            # packet-level flags from firmware
    channel_flags: dict[str, int] = field(default_factory=dict)  # filled by validator

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FeatureWindow:
    window_id: int | None
    experiment_id: str
    asset_id: str
    start: float
    end: float
    features: dict[str, float]
    quality: dict[str, Any]      # e.g. {"valid_fraction": {...}, "frozen": [...], "low_quality": bool}


@dataclass
class Event:
    event_id: int | None
    asset_id: str
    experiment_id: str
    start_time: float
    end_time: float | None
    event_type: str
    sensor_name: str
    feature: str
    observed_value: float
    baseline_value: float | None
    deviation: float | None      # z-score (or absolute trend for trend rules)
    detector: str
    score: float
    severity: str
    quality_flag: str = "valid"
    window_ids: list[int] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def is_data_quality(self) -> bool:
        return self.event_type.startswith("sensor_")


@dataclass
class Incident:
    incident_id: int | None
    asset_id: str
    experiment_id: str
    start_time: float
    end_time: float | None
    severity: str
    status: str                  # open | awaiting_review | confirmed | corrected | inconclusive
    trigger: str
    event_ids: list[int] = field(default_factory=list)
    ground_truth_label: str | None = None
    confirmed_cause: str | None = None
