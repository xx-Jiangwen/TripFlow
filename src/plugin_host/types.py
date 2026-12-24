"""Plugin registry/runtime value types shared without import cycles."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .manifest import (
    DEFAULT_ATTEMPT_TIMEOUT_S,
    DEFAULT_HEDGE_INTERVAL_S,
    DEFAULT_HEDGE_MAX_IN_FLIGHT,
    DEFAULT_HEDGE_TOTAL_S,
    DEFAULT_TOTAL_TIMEOUT_S,
    ToolSpec,
)


@dataclass(frozen=True)
class ToolEntry:
    """One model-callable tool, as projected from a plugin."""

    name: str
    plugin: str
    server: str
    tool: str
    description: str
    input_schema: dict[str, Any]
    spec: ToolSpec
    timeout_s: float
    demo: bool
    mounts: tuple[str, ...]
    display_name: str
    server_obj: Any
    attempt_timeout_s: float = DEFAULT_ATTEMPT_TIMEOUT_S
    total_timeout_s: float = DEFAULT_TOTAL_TIMEOUT_S
    stateless: bool = False
    hedge_interval_s: float = DEFAULT_HEDGE_INTERVAL_S
    hedge_max_in_flight: int = DEFAULT_HEDGE_MAX_IN_FLIGHT
    hedge_total_s: float = DEFAULT_HEDGE_TOTAL_S
    builtin: bool = False

    def openai_schema(self) -> dict[str, Any]:
        return {"type": "function", "function": {
            "name": self.name,
            "description": self.description[:1024],
            "parameters": self.input_schema or {"type": "object", "properties": {}},
        }}


@dataclass(frozen=True)
class SkillEntry:
    plugin: str
    plugin_display_name: str
    name: str
    description: str
    body: str
    root: Path | None
    resources: tuple[str, ...]


@dataclass(frozen=True)
class RemoteServer:
    url: str
    headers: dict[str, str] = dataclasses.field(default_factory=dict)
