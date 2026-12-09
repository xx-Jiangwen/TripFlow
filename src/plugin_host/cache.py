"""Process-wide result cache and short-lived quota memory for plugin tools."""

from __future__ import annotations

import copy
import json
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from .outcome import ToolOutcome, ToolStatus
from .settings import plugin_settings

_WHITESPACE = re.compile(r"\s+")


def canonical_cache_args(args: Any) -> str:
    value = copy.deepcopy(args)
    if isinstance(value, dict) and isinstance(value.get("query"), str):
        value["query"] = _WHITESPACE.sub(" ", value["query"].strip())
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str,
    )


@dataclass(frozen=True)
class CachedToolResult:
    content: str
    summary: str
    title: str
    renderer: str
    data: dict[str, Any]
    provenance: dict[str, Any]
    fetched_monotonic: float
    fetched_at: str


class ToolResultCache:
    """Bounded process-local LRU keyed by user/plugin/tool/canonical arguments."""

    def __init__(
        self,
        *,
        max_entries: int = 200,
        clock: Callable[[], float] = time.monotonic,
        utcnow: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ):
        self.max_entries = max(1, max_entries)
        self.clock = clock
        self.utcnow = utcnow
        self._entries: OrderedDict[tuple[str, str, str, str], tuple[CachedToolResult, float]] = (
            OrderedDict()
        )

    def put(
        self,
        user_id: str,
        plugin: str,
        tool: str,
        args: Any,
        outcome: ToolOutcome,
        *,
        ttl_s: float,
    ) -> None:
        if outcome.status is not ToolStatus.OK:
            return
        artifact = outcome.artifact
        if artifact is None:
            return
        key = (user_id, plugin, tool, canonical_cache_args(args))
        fetched = CachedToolResult(
            content=outcome.content,
            summary=outcome.summary,
            title=artifact.title,
            renderer=artifact.renderer,
            data=copy.deepcopy(artifact.data),
            provenance=copy.deepcopy(artifact.provenance),
            fetched_monotonic=self.clock(),
            fetched_at=self.utcnow().isoformat(),
        )
        self._entries[key] = (fetched, self.clock() + max(0.0, ttl_s))
        self._entries.move_to_end(key)
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)

    def get(
        self,
        user_id: str,
        plugin: str,
        tool: str,
        args: Any,
    ) -> CachedToolResult | None:
        key = (user_id, plugin, tool, canonical_cache_args(args))
        item = self._entries.get(key)
        if item is None:
            return None
        result, expires = item
        if self.clock() >= expires:
            self._entries.pop(key, None)
            return None
        self._entries.move_to_end(key)
        return result

    def purge(self, user_id: str, plugin: str) -> None:
        for key in [key for key in self._entries if key[:2] == (user_id, plugin)]:
            self._entries.pop(key, None)

    def clear(self) -> None:
        self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)


class QuotaStore:
    """Remember quota exhaustion without issuing another upstream request."""

    def __init__(
        self,
        *,
        ttl_s: float = 1800.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.ttl_s = max(0.0, ttl_s)
        self.clock = clock
        self._entries: dict[tuple[str, str], tuple[float, ToolOutcome]] = {}

    def remember(self, user_id: str, plugin: str, outcome: ToolOutcome) -> None:
        self._entries[(user_id, plugin)] = (
            self.clock() + self.ttl_s,
            copy.deepcopy(outcome),
        )

    def get(self, user_id: str, plugin: str) -> ToolOutcome | None:
        entry = self._entries.get((user_id, plugin))
        if entry is None:
            return None
        expires, outcome = entry
        if self.clock() >= expires:
            self._entries.pop((user_id, plugin), None)
            return None
        result = copy.deepcopy(outcome)
        result.duration_ms = 0
        result.extra = {**result.extra, "quota_short_circuit": True}
        return result

    def clear(self, user_id: str, plugin: str) -> None:
        self._entries.pop((user_id, plugin), None)

    def purge(self, user_id: str, plugin: str) -> None:
        self.clear(user_id, plugin)

    def clear_all(self) -> None:
        self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)


_SETTINGS = plugin_settings()
_CACHE = ToolResultCache(max_entries=_SETTINGS.cache_max_entries)
_QUOTA = QuotaStore(ttl_s=_SETTINGS.quota_ttl_s)


def get_tool_result_cache() -> ToolResultCache:
    return _CACHE


def get_quota_store() -> QuotaStore:
    return _QUOTA


def purge_plugin_state(user_id: str, plugin: str) -> None:
    _CACHE.purge(user_id, plugin)
    _QUOTA.purge(user_id, plugin)


def clear_plugin_state() -> None:
    _CACHE.clear()
    _QUOTA.clear_all()
