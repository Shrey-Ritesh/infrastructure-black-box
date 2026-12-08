"""Core record types shared across layers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Plant units in material-flow order. Each one is an asset: "<plant_id>/<unit>".
UNITS = ("eaf", "lf", "caster", "reheat", "mill", "utilities")
UNIT_NAMES = {
    "eaf": "Electric arc furnace",
    "lf": "Ladle furnace",
    "caster": "Continuous caster",
    "reheat": "Reheating furnace",
    "mill": "Hot strip mill",
    "utilities": "Utilities",
}


def asset_id(plant_id: str, unit: str) -> str:
    return f"{plant_id}/{unit}"


def unit_of(asset: str) -> str:
    return asset.rsplit("/", 1)[-1]


@dataclass
class FeatureWindow:
    """One minute of one unit: mean of every signal, plus engineering indicators and signal health."""

    window_id: int | None
    experiment_id: str
    asset_id: str
    start: float
    end: float
    signals: dict[str, float]           # signal -> window mean
    features: dict[str, float]          # indicator (optionally "name.component") -> value
    quality: dict[str, Any]             # {"frozen": [signal], "missing": {signal: fraction}}


@dataclass
class Event:
    event_id: int | None
    asset_id: str
    experiment_id: str
    start_time: float
    end_time: float | None
    event_type: str
    component: str                      # e.g. "z3", "p7", "f2", or a signal name for sensor events
    feature: str
    observed_value: float | None
    baseline_value: float | None
    deviation: float | None             # in the rule's own terms (ratio, delta or absolute value)
    detector: str
    score: float                        # how far past the limit: 1.0 = exactly at the limit
    severity: str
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
    status: str                         # open | awaiting_review | confirmed | corrected | inconclusive
    trigger: str
    event_ids: list[int] = field(default_factory=list)
    ground_truth_label: str | None = None
