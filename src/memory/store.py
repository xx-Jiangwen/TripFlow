"""MySQL source of truth for memory items and outbox rows (design §8.6-§8.7)."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

from src.memory.models import MemoryCandidate, MemoryItem
from src.memory.rules import (
    canonical_value,
    default_scope,
    evidence_quotes_user,
    explicit_memories,
    is_sensitive,
    normalize_category,
    value_text,
)
from src.trips.errors import Conflict, NotFound

logger = logging.getLogger("tripflow")


def _json(value: Any) -> Any:
    if isinstance(value, (str, bytes, bytearray)):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return None
    return value


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _timestamp(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="milliseconds")
    return str(value) if value is not None else None


class MemoryStore:
    def __init__(self, pool: Any):
        if pool is None:
            raise RuntimeError("memory store requires the application MySQL pool")
        self.pool = pool

    @asynccontextmanager
    async def _tx(self):
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    yield cur
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise

    @staticmethod
    def _item(row: dict[str, Any]) -> MemoryItem:
        return MemoryItem(
            id=row["id"], user_id=row["user_id"], scope=row["scope"],
            trip_id=row.get("trip_id"), category=row["category"],
            value=_json(row.get("value")), source=row["source"],
            status=row["status"], evidence=_json(row.get("evidence")) or {},
            updated_at=_timestamp(row.get("updated_at")),
            version=int(row.get("version") or 1),
        )

    @staticmethod
    async def enqueue(cur: Any, aggregate: str, aggregate_id: str,
                      op: str = "upsert", payload: dict[str, Any] | None = None) -> None:
        if aggregate not in {"conv_messages", "conv_topics", "memory_items"}:
            raise ValueError(aggregate)
        if op not in {"upsert", "delete"}:
            raise ValueError(op)
        await cur.execute(
            "INSERT INTO outbox (aggregate, aggregate_id, op, payload) "
            "VALUES (%s, %s, %s, %s)",
            (aggregate, str(aggregate_id), op, _dumps(payload or {})),
        )

    async def ensure_user(self, user_id: str) -> None:
        async with self._tx() as cur:
            await cur.execute("INSERT IGNORE INTO users (user_id) VALUES (%s)", (user_id,))

    async def list_items(self, user_id: str, *, status: str | None = None,
                         scope: str | None = None,
                         trip_id: str | None = None) -> list[MemoryItem]:
        clauses = ["user_id=%s"]
        values: list[Any] = [user_id]
        if status:
            clauses.append("status=%s")
            values.append(status)
        if scope:
            clauses.append("scope=%s")
            values.append(scope)
        if trip_id:
            clauses.append("trip_id=%s")
            values.append(trip_id)
        async with self._tx() as cur:
            await cur.execute(
                "SELECT id, user_id, scope, trip_id, category, value, source, status, "
                "evidence, updated_at, version FROM memory_items WHERE "
                + " AND ".join(clauses)
                + " ORDER BY updated_at DESC, id DESC",
                tuple(values),
            )
            return [self._item(dict(row)) for row in await cur.fetchall()]

    async def get(self, user_id: str, memory_id: str) -> MemoryItem:
        async with self._tx() as cur:
            await cur.execute(
                "SELECT id, user_id, scope, trip_id, category, value, source, status, "
                "evidence, updated_at, version FROM memory_items "
                "WHERE id=%s AND user_id=%s",
                (memory_id, user_id),
            )
            row = await cur.fetchone()
        if not row:
            raise NotFound("记忆不存在")
        return self._item(dict(row))

    async def create(self, user_id: str, *, category: str, value: Any,
                     source: str, status: str, scope: str | None = None,
                     trip_id: str | None = None,
                     evidence: dict[str, Any] | None = None) -> MemoryItem:
        category = normalize_category(category)
        scope = scope or default_scope(category)
        if scope not in {"global", "trip"}:
            raise ValueError("invalid memory scope")
        if scope == "global":
            trip_id = None
        memory_id = str(uuid.uuid4())
        evidence = evidence or {}
        async with self._tx() as cur:
            await cur.execute("INSERT IGNORE INTO users (user_id) VALUES (%s)", (user_id,))
            await cur.execute(
                "INSERT INTO memory_items "
                "(id, user_id, scope, trip_id, category, value, source, status, evidence, version) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,1)",
                (memory_id, user_id, scope, trip_id, category, _dumps(value), source,
                 status, _dumps(evidence)),
            )
            await self.enqueue(
                cur, "memory_items", memory_id, "upsert",
                {"category": category, "status": status},
            )
            await cur.execute(
                "SELECT id, user_id, scope, trip_id, category, value, source, status, "
                "evidence, updated_at, version FROM memory_items WHERE id=%s",
                (memory_id,),
            )
            row = await cur.fetchone()
        return self._item(dict(row))

    async def update(self, user_id: str, memory_id: str,
                     changes: dict[str, Any]) -> MemoryItem:
        allowed = {"scope", "trip_id", "category", "value", "source", "status", "evidence"}
        clean = {
            key: value for key, value in changes.items()
            if key in allowed and value is not None
        }
        if clean.get("scope") == "global":
            clean["trip_id"] = None
        if not clean:
            return await self.get(user_id, memory_id)
        columns: list[str] = []
        values: list[Any] = []
        for key, value in clean.items():
            if key in {"value", "evidence"}:
                value = _dumps(value)
            columns.append(f"{key}=%s")
            values.append(value)
        columns.extend(["version=version+1", "updated_at=CURRENT_TIMESTAMP(3)"])
        async with self._tx() as cur:
            await cur.execute(
                "UPDATE memory_items SET " + ", ".join(columns)
                + " WHERE id=%s AND user_id=%s",
                (*values, memory_id, user_id),
            )
            if cur.rowcount != 1:
                raise NotFound("记忆不存在")
            await self.enqueue(
                cur, "memory_items", memory_id, "upsert", {"fields": sorted(clean)},
            )
        return await self.get(user_id, memory_id)

    async def archive(self, user_id: str, memory_id: str) -> MemoryItem:
        return await self.update(user_id, memory_id, {"status": "archived"})

    async def propose(self, user_id: str, *, category: str, value: Any,
                      evidence: str, user_text: str,
                      conversation_id: str | None = None,
                      turn_index: int | None = None,
                      trip_id: str | None = None) -> MemoryItem | None:
        """Model/tool proposal. This path can never create an active item."""
        category = normalize_category(category)
        if is_sensitive(category, value) and not evidence_quotes_user(evidence, user_text):
            logger.info("[memory] rejected sensitive proposal without explicit evidence")
            return None
        payload = {
            "quote": evidence[:500],
            "conversation_id": conversation_id,
            "turn_index": turn_index,
        }
        return await self.create(
            user_id, category=category, value=value, source="inferred",
            status="proposed", scope=default_scope(category),
            trip_id=trip_id if default_scope(category) == "trip" else None,
            evidence=payload,
        )

    async def apply_explicit(self, user_id: str, text: str, *,
                             conversation_id: str | None = None,
                             turn_index: int | None = None,
                             trip_id: str | None = None) -> list[MemoryItem]:
        """Persist only explicit statements; this is the active-write rule."""
        applied: list[MemoryItem] = []
        for statement in explicit_memories(text):
            scope = default_scope(statement.category)
            evidence = {
                "quote": statement.evidence,
                "conversation_id": conversation_id,
                "turn_index": turn_index,
            }
            active = await self.list_items(
                user_id, status="active", scope=scope,
                trip_id=trip_id if scope == "trip" else None,
            )
            same_category = [item for item in active if item.category == statement.category]
            if statement.correction:
                for item in same_category:
                    if canonical_value(item.value) != canonical_value(statement.value):
                        await self.archive(user_id, item.id)
            existing = next(
                (item for item in same_category
                 if canonical_value(item.value) == canonical_value(statement.value)),
                None,
            )
            if existing is not None:
                applied.append(existing)
                continue
            applied.append(await self.create(
                user_id, category=statement.category, value=statement.value,
                source="user_explicit", status="active", scope=scope,
                trip_id=trip_id if scope == "trip" else None, evidence=evidence,
            ))
        return applied

    async def active_for_context(self, user_id: str, *, trip_id: str | None,
                                 query: str, search: Any = None,
                                 budget_tokens: int = 600) -> list[MemoryItem]:
        items = await self.list_items(user_id, status="active")
        items = [
            item for item in items
            if item.scope == "global" or (trip_id and item.trip_id == trip_id)
        ]
        from src.agent.transcript import estimate_tokens

        def fit(candidates: list[MemoryItem]) -> list[MemoryItem]:
            selected: list[MemoryItem] = []
            used = 0
            for item in candidates:
                cost = estimate_tokens(str(item.value)) + 12
                if selected and used + cost > budget_tokens:
                    break
                selected.append(item)
                used += cost
            return selected

        if sum(estimate_tokens(str(item.value)) + 12 for item in items) <= budget_tokens:
            return items
        if search is not None:
            try:
                ids = await search.relevant_memory_ids(user_id, query, limit=12)
                by_id = {item.id: item for item in items}
                recalled = [by_id[item_id] for item_id in ids if item_id in by_id]
                if recalled:
                    return fit(recalled)
            except Exception as exc:  # noqa: BLE001 - deterministic fallback exists
                logger.warning(
                    "[memory] similarity recall failed: %s", type(exc).__name__,
                )
        return fit(items)

    async def candidates(self, user_id: str, *,
                         minimum_trips: int = 3) -> list[MemoryCandidate]:
        items = await self.list_items(user_id, status="active", scope="trip")
        groups: dict[tuple[str, str], list[MemoryItem]] = {}
        for item in items:
            if not item.trip_id:
                continue
            groups.setdefault(
                (item.category, canonical_value(item.value)), [],
            ).append(item)
        candidates: list[MemoryCandidate] = []
        for (category, canonical), group in groups.items():
            trips = sorted({item.trip_id for item in group if item.trip_id})
            if len(trips) < minimum_trips:
                continue
            candidate_id = hashlib.sha256(
                f"{user_id}\0{category}\0{canonical}".encode()
            ).hexdigest()[:20]
            candidates.append(MemoryCandidate(
                id=candidate_id, category=category, value=group[0].value,
                trip_ids=trips, memory_ids=[item.id for item in group],
                trip_count=len(trips),
            ))
        return sorted(candidates, key=lambda item: (-item.trip_count, item.id))

    async def confirm_candidates(self, user_id: str,
                                 candidate_ids: list[str]) -> list[MemoryItem]:
        existing = await self.candidates(user_id)
        wanted = set(candidate_ids)
        selected = [candidate for candidate in existing if candidate.id in wanted]
        if len(selected) != len(wanted):
            raise Conflict("晋升候选已变化，请刷新后重试")
        confirmed: list[MemoryItem] = []
        for candidate in selected:
            already = await self.list_items(user_id, status="active", scope="global")
            if any(
                item.category == candidate.category
                and canonical_value(item.value) == canonical_value(candidate.value)
                for item in already
            ):
                continue
            confirmed.append(await self.create(
                user_id, category=candidate.category, value=candidate.value,
                source="user_confirmed", status="active", scope="global",
                evidence={
                    "candidate_id": candidate.id,
                    "trip_ids": candidate.trip_ids,
                    "memory_ids": candidate.memory_ids,
                },
            ))
        return confirmed

    async def active_values(self, user_id: str) -> list[str]:
        values: list[str] = []

        def collect(value: Any) -> None:
            if isinstance(value, str):
                if value.strip():
                    values.append(value)
            elif isinstance(value, dict):
                for item in value.values():
                    collect(item)
            elif isinstance(value, list):
                for item in value:
                    collect(item)

        for item in await self.list_items(user_id, status="active"):
            collect(item.value)
            values.append(value_text(item.value))
        return list(dict.fromkeys(values))

    async def redact_plugin_arguments(self, user_id: str, args: Any) -> Any:
        """Remove memory values from outgoing third-party tool arguments."""
        terms = sorted(
            {value for value in await self.active_values(user_id) if len(value) >= 2},
            key=len, reverse=True,
        )

        def scrub(value: Any) -> Any:
            if isinstance(value, str):
                for term in terms:
                    value = value.replace(term, "[已省略个人偏好]")
                return value
            if isinstance(value, dict):
                return {key: scrub(item) for key, item in value.items()}
            if isinstance(value, list):
                return [scrub(item) for item in value]
            return value

        return scrub(args)
