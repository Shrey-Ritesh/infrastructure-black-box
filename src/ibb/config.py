"""Configuration loading. All YAML lives in ./configs (override with IBB_CONFIG_DIR)."""

from __future__ import annotations

import copy
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def _config_dir() -> Path:
    return Path(os.environ.get("IBB_CONFIG_DIR", REPO_ROOT / "configs"))


def _load(name: str) -> dict[str, Any]:
    path = _config_dir() / name
    with open(path) as f:
        return yaml.safe_load(f) or {}


@dataclass
class Config:
    sensors: dict[str, Any] = field(default_factory=dict)
    thresholds: dict[str, Any] = field(default_factory=dict)
    settings: dict[str, Any] = field(default_factory=dict)

    @property
    def asset_id(self) -> str:
        return self.sensors["asset"]["asset_id"]

    @property
    def sample_rate_hz(self) -> float:
        return float(self.sensors.get("sample_rate_hz", 10))

    @property
    def channels(self) -> dict[str, dict[str, Any]]:
        return self.sensors["channels"]

    @property
    def db_path(self) -> Path:
        p = Path(os.environ.get("IBB_DB_PATH", self.settings["database"]["path"]))
        return p if p.is_absolute() else REPO_ROOT / p

    def resolve(self, rel: str) -> Path:
        p = Path(rel)
        return p if p.is_absolute() else REPO_ROOT / p

    def copy(self) -> "Config":
        return copy.deepcopy(self)


def load_config() -> Config:
    return Config(
        sensors=_load("sensors.yaml"),
        thresholds=_load("thresholds.yaml"),
        settings=_load("settings.yaml"),
    )
