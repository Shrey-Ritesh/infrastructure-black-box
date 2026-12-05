"""Configuration loading and merging."""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

import yaml


def config_dir() -> Path:
    env = os.environ.get("STEELSIM_CONFIG_DIR")
    if env:
        return Path(env)
    src_tree = Path(__file__).resolve().parents[3] / "configs"   # simulator/configs in a source checkout
    if src_tree.is_dir():
        return src_tree
    return Path.cwd() / "configs"


def deep_merge(base: dict[str, Any], over: dict[str, Any] | None) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_yaml(path: str | Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_plant_config(path: str | Path | None = None) -> dict[str, Any]:
    return load_yaml(path or config_dir() / "plant.yaml")


def scenario_path(name_or_path: str) -> Path:
    p = Path(name_or_path)
    if p.suffix in (".yaml", ".yml") and p.exists():
        return p
    cand = config_dir() / "scenarios" / f"{name_or_path}.yaml"
    if cand.exists():
        return cand
    raise FileNotFoundError(f"scenario {name_or_path!r} not found (looked in {config_dir() / 'scenarios'})")


def list_scenarios() -> list[str]:
    d = config_dir() / "scenarios"
    return sorted(p.stem for p in d.glob("*.yaml")) if d.is_dir() else []
