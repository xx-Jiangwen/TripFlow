"""Write-time semantic matching configuration (Stage 2A).

Thresholds live in ``config/config.yaml`` under ``memory.semantic`` and can be
overridden with ``TRIPFLOW_SEMANTIC_NEAR`` / ``TRIPFLOW_SEMANTIC_SAME``.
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


def semantic_config(config: dict[str, Any] | None = None) -> dict[str, float]:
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
    section = ((config.get("memory") or {}).get("semantic") or {})
    near = _float_env("TRIPFLOW_SEMANTIC_NEAR", section.get("near", DEFAULT_NEAR))
    same = _float_env("TRIPFLOW_SEMANTIC_SAME", section.get("same", DEFAULT_SAME))
    if near < 0:
        near = 0.0
    if same < 0:
        same = 0.0
    return {"near": near, "same": same}
