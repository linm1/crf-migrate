"""YAML profile loading, validation, and inheritance resolution."""
import copy
from pathlib import Path

import yaml

from src.profile_models import Profile


def list_profiles(profiles_dir: Path) -> list[str]:
    """Return sorted profile stems from .yaml files in profiles_dir."""
    return [p.stem for p in sorted(profiles_dir.glob("*.yaml"))]


def _load_raw(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _deep_merge(base: dict, override: dict) -> dict:
    """Immutably deep-merge override onto base, honoring _append/_replace list directives."""
    result = copy.deepcopy(base)
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        elif key in result and isinstance(result[key], list) and isinstance(value, dict):
            if "_append" in value:
                result[key] = result[key] + list(value["_append"])
            elif "_replace" in value:
                result[key] = list(value["_replace"])
            else:
                result[key] = value
        else:
            result[key] = copy.deepcopy(value)
    return result


def _resolve_inheritance(raw: dict, profiles_dir: Path, visited: set[str] | None = None) -> dict:
    visited = visited or set()
    parent_name = (raw.get("meta") or {}).get("parent")
    if parent_name is None:
        return raw
    if parent_name in visited:
        raise ValueError(f"Circular profile inheritance detected: {parent_name}")
    parent_path = profiles_dir / f"{parent_name}.yaml"
    if not parent_path.exists():
        raise FileNotFoundError(f"Parent profile not found: {parent_path}")
    parent_resolved = _resolve_inheritance(_load_raw(parent_path), profiles_dir, visited | {parent_name})
    return _deep_merge(parent_resolved, raw)


def load_profile(path: Path, profiles_dir: Path | None = None) -> Profile:
    """Load, resolve inheritance, validate, and return a Profile from YAML."""
    return validate_profile_data(_load_raw(path), profiles_dir or path.parent)


def validate_profile_data(raw: dict, profiles_dir: Path) -> Profile:
    """Resolve inheritance for raw YAML data and validate it as a Profile."""
    return Profile.model_validate(_resolve_inheritance(raw, profiles_dir))
