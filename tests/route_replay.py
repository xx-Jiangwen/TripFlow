"""Strict replay host for Tianyi captures used by route-compare tests."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from src.plugin_host.cache import canonical_cache_args
from src.plugin_host.manifest import tool_name
from src.plugin_host.outcome import Artifact, ToolOutcome, ToolStatus


class ReplayMiss(KeyError):
    """The test asked for a tool call that is absent from the recording."""


def _canonical_tool(name: str) -> str:
    value = str(name)
    if "__" not in value:
        return tool_name("tianyi-travel", value)
    plugin, tool = value.split("__", 1)
    # Runtime names replace hyphens with underscores; normalize both spellings.
    plugin = plugin.replace("_", "-")
    return tool_name(plugin, tool)


def _tool_entry(name: str) -> SimpleNamespace:
    plugin = name.split("__", 1)[0].replace("_", "-")
    if plugin == "tianyi-travel":
        mounts = ("transport",)
    elif plugin == "guide-search":
        mounts = ("research",)
    else:
        mounts = ("main",)
    return SimpleNamespace(
        name=name,
        plugin=plugin,
        mounts=mounts,
        display_name=name,
        tool=name.split("__", 1)[1],
        spec=SimpleNamespace(idempotent=True),
    )


class ReplayHost:
    """Return recorded outcomes and fail hard for any unrecorded call."""

    def __init__(self, capture_path: str | Path):
        self.capture_path = Path(capture_path)
        self.records: dict[tuple[str, str], dict[str, Any]] = {}
        self.calls: list[tuple[str, Any, str]] = []
        with self.capture_path.open(encoding="utf-8") as stream:
            for line_number, line in enumerate(stream, start=1):
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"{self.capture_path}:{line_number} 不是合法 JSON",
                    ) from exc
                if not isinstance(record, dict) or "tool" not in record or "args" not in record:
                    raise ValueError(
                        f"{self.capture_path}:{line_number} 缺少 tool / args",
                    )
                key = (
                    _canonical_tool(str(record["tool"])),
                    canonical_cache_args(record["args"]),
                )
                self.records[key] = record
        self._tools = {
            tool: _tool_entry(tool)
            for tool, _args in self.records
        }

    def entry(self, name: str) -> SimpleNamespace | None:
        return self._tools.get(_canonical_tool(name))

    def tools_for(self, mount: str, user_id: str | None = None) -> list[SimpleNamespace]:
        del user_id
        return [
            entry for entry in self._tools.values()
            if mount in entry.mounts
        ]

    async def tools_for_async(
        self,
        mount: str,
        user_id: str | None = None,
    ) -> list[SimpleNamespace]:
        return self.tools_for(mount, user_id=user_id)

    async def call(
        self,
        name: str,
        args: Any,
        *,
        mount: str = "transport",
        **kwargs: Any,
    ) -> ToolOutcome:
        del kwargs
        tool = _canonical_tool(name)
        canonical_args = canonical_cache_args(args)
        self.calls.append((tool, args, mount))
        key = (tool, canonical_args)
        record = self.records.get(key)
        if record is None:
            raise ReplayMiss(
                f"未录制调用：tool={tool} args={canonical_args}",
            )
        artifact_record = record.get("artifact")
        artifact = None
        if isinstance(artifact_record, dict):
            artifact = Artifact(
                id=str(artifact_record.get("id") or ""),
                renderer=str(artifact_record.get("renderer") or "markdown"),
                title=str(artifact_record.get("title") or ""),
                data=artifact_record.get("data")
                if isinstance(artifact_record.get("data"), dict) else {},
                provenance=artifact_record.get("provenance")
                if isinstance(artifact_record.get("provenance"), dict) else {},
            )
        return ToolOutcome(
            status=ToolStatus(str(record["status"])),
            content=str(record.get("content") or ""),
            artifact=artifact,
            error_code=record.get("error_code"),
            duration_ms=int(record.get("duration_ms") or 0),
        )
