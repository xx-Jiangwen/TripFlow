"""Privacy-bounded observability for one ``POST /api/agent/chat`` turn.

The trace is intentionally independent of conversation content. It records
timings, provider token counts, and tool/model names only; prompts, message
text, tool arguments and credentials never enter this module.

Context variables propagate into ``asyncio.create_task`` by default, so the
main agent, sub-agents and planner can record into the same turn trace.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Iterator

MAX_SPANS = 200
MAX_SPANS_BYTES = 64 * 1024
FAILURE_STATUSES = frozenset({"TIMEOUT", "ERROR"})
logger = logging.getLogger("tripflow")

_current_trace: ContextVar["TurnTrace | None"] = ContextVar(
    "tripflow_current_turn_trace", default=None
)
_current_model_purpose: ContextVar[str] = ContextVar(
    "tripflow_current_model_purpose", default="main"
)


def get_current_trace() -> "TurnTrace | None":
    return _current_trace.get()


def get_current_model_purpose() -> str:
    return _current_model_purpose.get()


@contextmanager
def use_trace(trace: "TurnTrace") -> Iterator["TurnTrace"]:
    token = _current_trace.set(trace)
    try:
        yield trace
    finally:
        _current_trace.reset(token)


@contextmanager
def use_model_purpose(purpose: str) -> Iterator[str]:
    """Attribute model calls made in this context to one turn purpose."""
    token = _current_model_purpose.set(purpose)
    try:
        yield purpose
    finally:
        _current_model_purpose.reset(token)


@dataclass
class TurnTrace:
    user_id: str
    request_kind: str
    conversation_id: str | None = None
    turn_index: int | None = None
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC).replace(tzinfo=None))
    _started_monotonic: float = field(default_factory=time.monotonic, repr=False)
    _first_token_monotonic: float | None = field(default=None, repr=False)
    _outcome: str | None = field(default=None, repr=False)
    _error_code: str | None = field(default=None, repr=False)
    _llm_calls: int = field(default=0, repr=False)
    _tool_calls: int = field(default=0, repr=False)
    _tool_failures: int = field(default=0, repr=False)
    _prompt_tokens: int | None = field(default=None, repr=False)
    _completion_tokens: int | None = field(default=None, repr=False)
    _total_tokens: int | None = field(default=None, repr=False)
    _prompt_usage_calls: int = field(default=0, repr=False)
    _completion_usage_calls: int = field(default=0, repr=False)
    _total_usage_calls: int = field(default=0, repr=False)
    _estimated_total_tokens: int = field(default=0, repr=False)
    _models: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False)
    _spans: list[dict[str, Any]] = field(default_factory=list, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def bind_turn(self, conversation_id: str | None, turn_index: int | None) -> None:
        with self._lock:
            self.conversation_id = conversation_id
            self.turn_index = turn_index

    def mark_first_token(self) -> None:
        with self._lock:
            if self._first_token_monotonic is None:
                self._first_token_monotonic = time.monotonic()

    def set_outcome(self, outcome: str, error_code: str | None = None) -> None:
        allowed = {
            "completed", "need_input", "confirm", "max_steps",
            "deadline", "error", "aborted",
            "interrupted", "stopped", "paused",
        }
        if outcome not in allowed:
            raise ValueError(f"unsupported turn outcome: {outcome}")
        with self._lock:
            self._outcome = outcome
            self._error_code = error_code[:64] if error_code else None

    def set_outcome_from_reason(self, reason: str) -> None:
        mapping = {
            "completed": "completed",
            "need_input": "need_input",
            "confirm": "confirm",
            "max_steps": "max_steps",
            "deadline": "deadline",
            "interrupted": "interrupted",
            "stopped": "stopped",
            "paused": "paused",
        }
        self.set_outcome(mapping.get(reason, "error"))

    def record_llm(
        self, model: str, duration_ms: int, usage: Any = None,
        status: str = "OK",
        *,
        purpose: str | None = None,
        prompt_breakdown: dict[str, int] | None = None,
        estimated_tokens: int | None = None,
    ) -> None:
        prompt, completion, total = _usage_values(usage)
        cached = _cached_tokens(usage)
        model_name = _short_name(model, 255)
        purpose_name = _short_name(purpose or get_current_model_purpose(), 32)
        with self._lock:
            self._llm_calls += 1
            self._prompt_tokens = _add_optional(self._prompt_tokens, prompt)
            self._completion_tokens = _add_optional(self._completion_tokens, completion)
            self._total_tokens = _add_optional(self._total_tokens, total)
            self._prompt_usage_calls += int(prompt is not None)
            self._completion_usage_calls += int(completion is not None)
            self._total_usage_calls += int(total is not None)
            self._estimated_total_tokens += int(
                total if total is not None else (estimated_tokens or 0)
            )
            model_row = self._models.setdefault(
                model_name, {"calls": 0, "total_tokens": None, "known_usage_calls": 0}
            )
            model_row["calls"] += 1
            if total is not None:
                model_row["known_usage_calls"] += 1
                model_row["total_tokens"] = int(model_row["total_tokens"] or 0) + int(total)
            span = {
                "kind": "llm",
                "name": model_name,
                "status": _short_name(status, 32),
                "duration_ms": max(0, int(duration_ms)),
                "total_tokens": total,
                "purpose": purpose_name,
            }
            if cached is not None:
                span["cached_tokens"] = cached
            if prompt_breakdown:
                span["prompt_breakdown"] = {
                    key: max(0, int(value))
                    for key, value in prompt_breakdown.items()
                }
            self._append_span(span)

    def record_tool(
        self,
        name: str,
        status: str,
        duration_ms: int,
        agent: str = "main",
    ) -> None:
        status_value = _short_name(status, 32)
        with self._lock:
            self._tool_calls += 1
            if status_value in FAILURE_STATUSES:
                self._tool_failures += 1
            self._append_span({
                "kind": "tool",
                "name": _short_name(name, 255),
                "status": status_value,
                "duration_ms": max(0, int(duration_ms)),
                "agent": _short_name(agent, 64),
            })

    def record_router(
        self,
        agent: str,
        status: str,
        duration_ms: int,
        *,
        mode: str | None = None,
        reason: str | None = None,
        candidates: int | None = None,
        selected: int | None = None,
        pinned: int | None = None,
    ) -> None:
        span: dict[str, Any] = {
            "kind": "router",
            "name": "tool_router",
            "status": _short_name(status, 32),
            "duration_ms": max(0, int(duration_ms)),
            "agent": _short_name(agent, 64),
        }
        if mode:
            span["mode"] = _short_name(mode, 32)
        if reason:
            span["reason"] = _short_name(reason, 96)
        for key, value in (
            ("candidates", candidates),
            ("selected", selected),
            ("pinned", pinned),
        ):
            if value is not None:
                span[key] = max(0, int(value))
        with self._lock:
            self._append_span(span)

    def record_embedding(
        self,
        model: str,
        duration_ms: int,
        status: str = "OK",
    ) -> None:
        with self._lock:
            self._append_span({
                "kind": "embedding",
                "model": _short_name(model, 255),
                "status": _short_name(status, 32),
                "duration_ms": max(0, int(duration_ms)),
            })

    def record_memory(
        self,
        relation: str,
        action: str,
        status: str = "OK",
    ) -> None:
        """Record a host-owned memory decision without any user text."""
        with self._lock:
            self._append_span({
                "kind": "memory",
                "relation": _short_name(relation, 32),
                "action": _short_name(action, 48),
                "status": _short_name(status, 32),
            })

    def _append_span(self, span: dict[str, Any]) -> None:
        """Append while enforcing both the entry cap and the JSON byte cap."""
        if len(self._spans) >= MAX_SPANS:
            return
        candidate = [*self._spans, span]
        size = len(json.dumps(candidate, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        if size <= MAX_SPANS_BYTES:
            self._spans.append(span)

    def summarize(self) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            duration_ms = max(0, int((now - self._started_monotonic) * 1000))
            first_token_ms = (
                max(0, int((self._first_token_monotonic - self._started_monotonic) * 1000))
                if self._first_token_monotonic is not None else None
            )
            models = {}
            for model_name, model_row in self._models.items():
                total = model_row.get("total_tokens")
                models[model_name] = {
                    "calls": int(model_row.get("calls") or 0),
                    # If every call for this model had usage, report the sum.
                    # Otherwise NULL avoids presenting a partial total as exact.
                    "total_tokens": (
                        int(total)
                        if total is not None
                        and model_row.get("known_usage_calls") == model_row.get("calls")
                        else None
                    ),
                }
            return {
                "user_id": self.user_id,
                "conversation_id": self.conversation_id,
                "turn_index": self.turn_index,
                "request_kind": self.request_kind,
                "started_at": self.started_at,
                "duration_ms": duration_ms,
                "first_token_ms": first_token_ms,
                "outcome": self._outcome or "error",
                "error_code": self._error_code,
                "llm_calls": self._llm_calls,
                # Mixed known/unknown provider usage must not look exact.
                "prompt_tokens": (
                    self._prompt_tokens
                    if self._prompt_usage_calls == self._llm_calls else None
                ),
                "completion_tokens": (
                    self._completion_tokens
                    if self._completion_usage_calls == self._llm_calls else None
                ),
                "total_tokens": (
                    self._total_tokens
                    if self._total_usage_calls == self._llm_calls else None
                ),
                "tool_calls": self._tool_calls,
                "tool_failures": self._tool_failures,
                "models": models,
                "spans": list(self._spans),
            }

    @property
    def outcome(self) -> str | None:
        with self._lock:
            return self._outcome


class TurnTraceStore:
    """Persist and read trace rows from the application's MySQL pool."""

    def __init__(self, pool: Any):
        self.pool = pool

    async def save(self, row: dict[str, Any]) -> None:
        if self.pool is None:
            return
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    if os.getenv("TRIPFLOW_ENV", "").lower() == "dev":
                        # Development principals are header-selected and may
                        # not have visited a FK-writing route yet.
                        await cur.execute(
                            "INSERT IGNORE INTO users (user_id) VALUES (%s)",
                            (row["user_id"],),
                        )
                    else:
                        await cur.execute(
                            "SELECT 1 AS found FROM users WHERE user_id=%s",
                            (row["user_id"],),
                        )
                        if not await cur.fetchone():
                            logger.debug(
                                "[agent] turn trace skipped: user %s not found",
                                row["user_id"],
                            )
                            return
                    await cur.execute(
                        "INSERT INTO agent_turn_traces "
                        "(user_id, conversation_id, turn_index, request_kind, started_at, "
                        "duration_ms, first_token_ms, outcome, error_code, llm_calls, "
                        "prompt_tokens, completion_tokens, total_tokens, tool_calls, "
                        "tool_failures, models, spans) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                        (
                            row["user_id"], row.get("conversation_id"), row.get("turn_index"),
                            row["request_kind"], row["started_at"], row["duration_ms"],
                            row.get("first_token_ms"), row["outcome"], row.get("error_code"),
                            row["llm_calls"], row.get("prompt_tokens"),
                            row.get("completion_tokens"), row.get("total_tokens"),
                            row["tool_calls"], row["tool_failures"],
                            _json_dump(row.get("models") or {}),
                            _json_dump(row.get("spans") or []),
                        ),
                    )
                await conn.commit()
            finally:
                await conn.rollback()

    async def rows(
        self,
        *,
        user_id: str | None,
        days: int,
    ) -> list[dict[str, Any]]:
        if self.pool is None:
            return []
        cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=days)
        where = "started_at >= %s"
        args: list[Any] = [cutoff]
        if user_id is not None:
            where += " AND user_id = %s"
            args.append(user_id)
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT user_id, conversation_id, turn_index, request_kind, started_at, "
                        "duration_ms, first_token_ms, outcome, error_code, llm_calls, "
                        "prompt_tokens, completion_tokens, total_tokens, tool_calls, "
                        "tool_failures, models, spans "
                        f"FROM agent_turn_traces WHERE {where} "
                        "ORDER BY started_at, id",
                        tuple(args),
                    )
                    rows = [dict(item) for item in await cur.fetchall()]
                await conn.commit()
            finally:
                await conn.rollback()
        for row in rows:
            row["models"] = _json_value(row.get("models"), {})
            row["spans"] = _json_value(row.get("spans"), [])
        return rows


def percentile(values: list[int | float], p: float) -> float | None:
    """Linear-interpolated percentile; returns NULL for an empty sample."""
    if not values:
        return None
    if p < 0 or p > 100:
        raise ValueError("percentile must be between 0 and 100")
    ordered = sorted(float(value) for value in values)
    rank = (len(ordered) - 1) * p / 100
    lower = int(rank)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = rank - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def aggregate_traces(rows: list[dict[str, Any]]) -> dict[str, Any]:
    turns = len(rows)
    completed = sum(1 for row in rows if row.get("outcome") == "completed")
    durations = [int(row["duration_ms"]) for row in rows if row.get("duration_ms") is not None]
    first_tokens = [
        int(row["first_token_ms"]) for row in rows if row.get("first_token_ms") is not None
    ]
    known_token_rows = [
        int(row["total_tokens"]) for row in rows if row.get("total_tokens") is not None
    ]
    tool_spans = [
        span for row in rows for span in (row.get("spans") or [])
        if isinstance(span, dict) and span.get("kind") == "tool"
    ]
    llm_spans = [
        span for row in rows for span in (row.get("spans") or [])
        if isinstance(span, dict) and span.get("kind") == "llm"
    ]
    successful_tools = sum(1 for span in tool_spans if span.get("status") == "OK")
    failed_tools = sum(
        1 for span in tool_spans if span.get("status") in FAILURE_STATUSES
    )
    by_tool_status: dict[str, int] = {}
    for span in tool_spans:
        status = str(span.get("status") or "UNKNOWN")
        by_tool_status[status] = by_tool_status.get(status, 0) + 1
    by_outcome: dict[str, int] = {}
    for row in rows:
        outcome = str(row.get("outcome") or "error")
        by_outcome[outcome] = by_outcome.get(outcome, 0) + 1

    by_model: dict[str, dict[str, Any]] = {}
    for row in rows:
        for model, values in (row.get("models") or {}).items():
            if not isinstance(values, dict):
                continue
            item = by_model.setdefault(
                str(model), {"calls": 0, "total_tokens": 0, "unknown_usage_calls": 0}
            )
            calls = int(values.get("calls") or 0)
            item["calls"] += calls
            total = values.get("total_tokens")
            if total is None:
                item["unknown_usage_calls"] += calls
            else:
                item["total_tokens"] += int(total)
    for item in by_model.values():
        if item["unknown_usage_calls"]:
            item["total_tokens"] = None

    by_purpose: dict[str, dict[str, Any]] = {}
    for span in llm_spans:
        purpose = str(span.get("purpose") or "unknown")
        item = by_purpose.setdefault(
            purpose, {"calls": 0, "total_tokens": 0, "unknown_usage_calls": 0},
        )
        item["calls"] += 1
        if span.get("total_tokens") is None:
            item["unknown_usage_calls"] += 1
        else:
            item["total_tokens"] += int(span["total_tokens"])
    for item in by_purpose.values():
        if item["unknown_usage_calls"]:
            item["total_tokens"] = None
        item.pop("unknown_usage_calls", None)

    breakdown_totals: list[dict[str, int]] = []
    for row in rows:
        turn_breakdown: dict[str, int] = {}
        for span in (row.get("spans") or []):
            if not isinstance(span, dict) or span.get("kind") != "llm":
                continue
            breakdown = span.get("prompt_breakdown")
            if not isinstance(breakdown, dict):
                continue
            for key, value in breakdown.items():
                turn_breakdown[key] = turn_breakdown.get(key, 0) + int(value)
        if turn_breakdown:
            breakdown_totals.append(turn_breakdown)
    breakdown_keys = sorted({
        key for breakdown in breakdown_totals for key in breakdown
    })
    breakdown_average = {
        key: (
            sum(item.get(key, 0) for item in breakdown_totals) / len(breakdown_totals)
            if breakdown_totals else None
        )
        for key in breakdown_keys
    }

    return {
        "turns": turns,
        "completion_rate": completed / turns if turns else None,
        "first_token_ms_p50": percentile(first_tokens, 50),
        "first_token_ms_p95": percentile(first_tokens, 95),
        "duration_ms_p50": percentile(durations, 50),
        "duration_ms_p95": percentile(durations, 95),
        "tokens_per_turn_average": (
            sum(known_token_rows) / len(known_token_rows) if known_token_rows else None
        ),
        "tokens_per_turn_p95": percentile(known_token_rows, 95),
        "token_samples": len(known_token_rows),
        "tool_success_rate": successful_tools / len(tool_spans) if tool_spans else None,
        "tool_failure_rate": failed_tools / len(tool_spans) if tool_spans else None,
        "tool_by_status": dict(sorted(by_tool_status.items())),
        "tool_samples": len(tool_spans),
        "by_model": by_model,
        "tokens_by_purpose": dict(sorted(by_purpose.items())),
        "prompt_breakdown_average": breakdown_average,
        "by_outcome": dict(sorted(by_outcome.items())),
        "percentile_method": "python_linear_interpolation",
    }


def _add_optional(current: int | None, value: int | None) -> int | None:
    if value is None:
        return current
    return int(value) + int(current or 0)


def _short_name(value: Any, limit: int) -> str:
    return str(value or "")[:limit]


def _pick(value: Any, *names: str) -> Any:
    if isinstance(value, dict):
        for name in names:
            if value.get(name) is not None:
                return value[name]
        return None
    for name in names:
        found = getattr(value, name, None)
        if found is not None:
            return found
    return None


def _usage_values(usage: Any) -> tuple[int | None, int | None, int | None]:
    if usage is None:
        return None, None, None
    prompt = _pick(usage, "prompt_tokens", "input_tokens")
    completion = _pick(usage, "completion_tokens", "output_tokens")
    total = _pick(usage, "total_tokens")
    prompt = int(prompt) if prompt is not None else None
    completion = int(completion) if completion is not None else None
    if total is not None:
        total = int(total)
    elif prompt is not None and completion is not None:
        total = prompt + completion
    return prompt, completion, total


def _cached_tokens(usage: Any) -> int | None:
    if usage is None:
        return None
    direct = _pick(usage, "cache_read_input_tokens", "cached_tokens")
    if direct is not None:
        return int(direct)
    details = _pick(
        usage, "prompt_tokens_details", "input_tokens_details", "cache_creation",
    )
    nested = _pick(details, "cached_tokens", "cache_read_input_tokens")
    return int(nested) if nested is not None else None


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _json_value(value: Any, default: Any) -> Any:
    if isinstance(value, (str, bytes, bytearray)):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return default
    return value if value is not None else default
