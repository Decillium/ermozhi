"""YAML policy loader validated strictly against `PolicyConfig` with LRU caching."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import ValidationError

from src.contracts.v1.policy import PolicyConfig


class PolicyLoadError(Exception):
    """Raised when a policy YAML file cannot be read, parsed, or validated."""


@lru_cache(maxsize=16)
def _load_policy_cached(resolved_path: str) -> PolicyConfig:
    path = Path(resolved_path)
    if not path.is_file():
        raise PolicyLoadError(f"Policy file not found: '{path}'")

    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PolicyLoadError(f"Failed to read policy file '{path}': {exc}") from exc

    try:
        data = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise PolicyLoadError(f"Invalid YAML in policy file '{path}': {exc}") from exc

    if not isinstance(data, dict):
        raise PolicyLoadError(f"Policy file '{path}' must contain a YAML mapping at root.")

    try:
        return PolicyConfig.model_validate(data)
    except ValidationError as exc:
        raise PolicyLoadError(f"Policy schema validation failed for '{path}': {exc}") from exc


def load_policy(path: str | Path) -> PolicyConfig:
    """Load, validate, and cache a versioned policy YAML file."""
    return _load_policy_cached(str(Path(path).resolve()))


def clear_policy_cache() -> None:
    """Clear the cached policies (useful for unit tests and hot reloads)."""
    _load_policy_cached.cache_clear()
