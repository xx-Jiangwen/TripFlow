"""Runtime limits for user-defined and remote plugins."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

CONFIG_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "config.yaml"


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    try:
        value = int(raw) if raw and raw.strip() else default
    except ValueError:
        value = default
    return max(0, value)


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    try:
        value = float(raw) if raw and raw.strip() else default
    except ValueError:
        value = default
    return max(0.1, value)


@dataclass(frozen=True)
class PluginSettings:
    custom_max_per_user: int = 10
    call_timeout_s: float = 30.0
    attempt_timeout_s: float = 12.0
    total_timeout_s: float = 45.0
    max_result_bytes: int = 1_000_000
    max_redirects: int = 5
    cache_max_entries: int = 200
    quota_ttl_s: float = 1800.0


def plugin_settings() -> PluginSettings:
    data: dict[str, Any] = {}
    try:
        loaded = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
        if isinstance(loaded, dict) and isinstance(loaded.get("plugins"), dict):
            data = loaded["plugins"]
    except (FileNotFoundError, OSError, yaml.YAMLError):
        data = {}
    return PluginSettings(
        custom_max_per_user=_int_env(
            "TRIPFLOW_CUSTOM_PLUGIN_MAX_PER_USER",
            int(data.get("custom_max_per_user", 10)),
        ),
        call_timeout_s=_float_env(
            "TRIPFLOW_PLUGIN_CALL_TIMEOUT_S",
            float(data.get("call_timeout_s", 30.0)),
        ),
        attempt_timeout_s=_float_env(
            "TRIPFLOW_PLUGIN_ATTEMPT_TIMEOUT_S",
            float(data.get("attempt_timeout_s", 12.0)),
        ),
        total_timeout_s=_float_env(
            "TRIPFLOW_PLUGIN_TOTAL_TIMEOUT_S",
            float(data.get("total_timeout_s", 45.0)),
        ),
        max_result_bytes=_int_env(
            "TRIPFLOW_PLUGIN_RESULT_MAX_BYTES",
            int(data.get("result_max_bytes", 1_000_000)),
        ),
        max_redirects=_int_env(
            "TRIPFLOW_PLUGIN_MAX_REDIRECTS",
            int(data.get("max_redirects", 5)),
        ),
        cache_max_entries=_int_env(
            "TRIPFLOW_PLUGIN_CACHE_MAX_ENTRIES",
            int(data.get("cache_max_entries", 200)),
        ),
        quota_ttl_s=_float_env(
            "TRIPFLOW_PLUGIN_QUOTA_TTL_S",
            float(data.get("quota_ttl_s", 1800.0)),
        ),
    )
