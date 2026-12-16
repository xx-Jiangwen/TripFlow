"""Write-time semantic matching configuration (Stages 2A and 2B).

Thresholds live in ``config/config.yaml`` under ``memory.semantic`` and can be
overridden with ``TRIPFLOW_SEMANTIC_NEAR`` / ``TRIPFLOW_SEMANTIC_SAME``.
The model-assisted flags are ``llm_parse`` and ``llm_relation`` and default to
the gate outcome recorded in the plan (updated after the 2B eval).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

# Defaults come from the 2A offline measurement on canonical phrases.
# ``same`` is the row-6 "同一个意思吗？" threshold; ``near`` is kept for the 2B
# relation band and reported by the eval.
DEFAULT_NEAR = 0.40
DEFAULT_SAME = 0.86
DEFAULT_LLM_PARSE = True
DEFAULT_LLM_RELATION = True
DEFAULT_MERGE_PAIRS_PER_RUN = 5


def _float_env(name: str, fallback: Any) -> float:
    raw = os.getenv(name)
    if raw is not None and raw.strip():
        try:
            return float(raw.strip())
        except ValueError:
            pass
    try:
        return float(fallback)
    except (TypeError, ValueError):
        return 0.0


def _bool_env(name: str, fallback: Any) -> bool:
    raw = os.getenv(name)
    if raw is not None and raw.strip():
        value = raw.strip().lower()
        if value in {"1", "true", "yes", "on"}:
            return True
        if value in {"0", "false", "no", "off"}:
            return False
    if isinstance(fallback, bool):
        return fallback
    if isinstance(fallback, str):
        return fallback.strip().lower() in {"1", "true", "yes", "on"}
    return bool(fallback)


def _int_env(name: str, fallback: Any) -> int:
    raw = os.getenv(name)
    if raw is not None and raw.strip():
        try:
            return int(raw.strip())
        except ValueError:
            pass
    try:
        return int(fallback)
    except (TypeError, ValueError):
        return DEFAULT_MERGE_PAIRS_PER_RUN


def semantic_config(config: dict[str, Any] | None = None) -> dict[str, Any]:
    if config is None:
        try:
            import yaml

            config = yaml.safe_load(
                (Path(__file__).resolve().parents[2] / "config/config.yaml").read_text(
                    encoding="utf-8",
                )
            ) or {}
        except Exception:
            config = {}
    if "memory" in config and isinstance(config.get("memory"), dict):
        section = ((config.get("memory") or {}).get("semantic") or {})
    elif "semantic" in config and isinstance(config.get("semantic"), dict):
        section = config.get("semantic") or {}
    else:
        section = config
    near = _float_env("TRIPFLOW_SEMANTIC_NEAR", section.get("near", DEFAULT_NEAR))
    same = _float_env("TRIPFLOW_SEMANTIC_SAME", section.get("same", DEFAULT_SAME))
    if near < 0:
        near = 0.0
    if same < 0:
        same = 0.0
    return {
        "near": near,
        "same": same,
        "llm_parse": _bool_env(
            "TRIPFLOW_SEMANTIC_LLM_PARSE",
            section.get("llm_parse", DEFAULT_LLM_PARSE),
        ),
        "llm_relation": _bool_env(
            "TRIPFLOW_SEMANTIC_LLM_RELATION",
            section.get("llm_relation", DEFAULT_LLM_RELATION),
        ),
        "merge_pairs_per_run": max(
            0,
            _int_env(
                "TRIPFLOW_SEMANTIC_MERGE_PAIRS_PER_RUN",
                section.get("merge_pairs_per_run", DEFAULT_MERGE_PAIRS_PER_RUN),
            ),
        ),
    }
