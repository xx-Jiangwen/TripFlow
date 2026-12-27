"""MySQL source of truth for memory items and outbox rows (design §8.6-§8.7)."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from src.memory.matching import (
    ExistingMemory,
    MemoryQuestion,
    WritePlan,
    build_question,
    decide_write,
    match_answer,
)
from src.memory.merge import (
    claim_open_merge_question as claim_merge_question,
    release_merge_question,
    resolve_merge_answer,
)
from src.memory.context import render_memory_context
from src.expiry import (
    desired_expiry,
    load_trip_lifecycles,
    utcnow,
)
from src.memory.models import MemoryCandidate, MemoryItem
from src.memory.preferences import (
    CanonicalPreference,
    PreferenceCandidate,
    canonicalize_preference,
)
from src.memory.rules import (
    MULTI_VALUED_CATEGORIES,
    canonical_key,
    canonical_phrase,
    canonical_value,
    default_scope,
    evidence_quotes_user,
    explicit_memories,
    forget_requests,
    has_correction_cue,
    human_value,
    is_sensitive,
    normalize_category,
    polarity as value_polarity,
    unsuppress_categories,
    value_text,
)
from src.memory.semantic import semantic_config
from src.memory.semantic_llm import classify_relations_with_llm
from src.errors import Conflict, NotFound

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


def _merged_evidence(
    evidence: dict[str, Any] | None,
    quote: str,
    *,
    conversation_id: str | None = None,
    turn_index: int | None = None,
) -> dict[str, Any]:
    """Keep the original quote plus up to five appended quotes."""
    merged = dict(evidence or {})
    quotes: list[str] = []
    raw_quotes = merged.get("quotes")
    if isinstance(raw_quotes, list):
        quotes = [str(item) for item in raw_quotes if item]
    elif merged.get("quote"):
        quotes = [str(merged["quote"])]
    if quote:
        quotes.append(quote)
    merged["quotes"] = quotes[-5:]
    if quote and not merged.get("quote"):
        merged["quote"] = quote
    if conversation_id is not None and merged.get("conversation_id") is None:
        merged["conversation_id"] = conversation_id
    if turn_index is not None and merged.get("turn_index") is None:
        merged["turn_index"] = turn_index
    return merged


def _same_memory_value(category: str, left: Any, right: Any) -> bool:
    left_key = canonical_key(category, left)
    right_key = canonical_key(category, right)
    if left_key is not None and right_key is not None:
        return left_key == right_key
    return canonical_value(left) == canonical_value(right)


@dataclass
class ExplicitWriteOutcome:
    """Result of applying one turn's explicit statements."""

    applied: list[MemoryItem] = field(default_factory=list)
    questions: list[MemoryQuestion] = field(default_factory=list)
    archived: list[str] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)
    unresolved_correction: bool = False
    suppressed_categories: list[str] = field(default_factory=list)
    blocked_categories: list[str] = field(default_factory=list)


@dataclass
class ForgetOutcome:
    archived_count: int = 0
    archived_ids: list[str] = field(default_factory=list)
    categories: tuple[str, ...] = ()
    never_categories: tuple[str, ...] = ()
    unsuppressed_categories: tuple[str, ...] = ()
    notes: list[str] = field(default_factory=list)


@dataclass
class MemoryChoiceResult:
    answered: bool
    choice: str | None = None
    confirmation: str = ""
    archived: list[str] = field(default_factory=list)
    updated: MemoryItem | None = None


class MemoryStore:
    def __init__(self, pool: Any, *, search: Any = None,
                 embedding_provider: Any = None,
                 semantic: dict[str, Any] | None = None):
        if pool is None:
            raise RuntimeError("memory store requires the application MySQL pool")
        self.pool = pool
        self.search = search
        self.embedding_provider = embedding_provider
        self.semantic = semantic

    def semantic_thresholds(self) -> dict[str, float]:
        cfg = semantic_config(self.semantic)
        return cfg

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
            expires_at=_timestamp(row.get("expires_at")),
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
        if status in {"active", "proposed"}:
            clauses.append("(expires_at IS NULL OR expires_at > NOW())")
        async with self._tx() as cur:
            await cur.execute(
                "SELECT id, user_id, scope, trip_id, category, value, source, status, "
                "evidence, updated_at, expires_at, version FROM memory_items WHERE "
                + " AND ".join(clauses)
                + " ORDER BY updated_at DESC, id DESC",
                tuple(values),
            )
            return [self._item(dict(row)) for row in await cur.fetchall()]

    async def get(self, user_id: str, memory_id: str) -> MemoryItem:
        async with self._tx() as cur:
            await cur.execute(
                "SELECT id, user_id, scope, trip_id, category, value, source, status, "
                "evidence, updated_at, expires_at, version FROM memory_items "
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
        expires_at = (
            utcnow() + timedelta(days=14)
            if status == "proposed" else None
        )
        async with self._tx() as cur:
            await cur.execute("INSERT IGNORE INTO users (user_id) VALUES (%s)", (user_id,))
            await cur.execute(
                "INSERT INTO memory_items "
                "(id, user_id, scope, trip_id, category, value, source, status, evidence, "
                "expires_at, version) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1)",
                (memory_id, user_id, scope, trip_id, category, _dumps(value), source,
                 status, _dumps(evidence), expires_at),
            )
            await self.enqueue(
                cur, "memory_items", memory_id, "upsert",
                {"category": category, "status": status},
            )
            await cur.execute(
                "SELECT id, user_id, scope, trip_id, category, value, source, status, "
                "evidence, updated_at, expires_at, version FROM memory_items WHERE id=%s",
                (memory_id,),
            )
            row = await cur.fetchone()
        return self._item(dict(row))

    async def update(self, user_id: str, memory_id: str,
                     changes: dict[str, Any]) -> MemoryItem:
        allowed = {
            "scope", "trip_id", "category", "value", "source", "status",
            "evidence", "expires_at",
        }
        clean = {
            key: value for key, value in changes.items()
            if key in allowed and (value is not None or key == "expires_at")
        }
        if clean.get("scope") == "global":
            clean["trip_id"] = None
        if not clean:
            return await self.get(user_id, memory_id)
        async with self._tx() as cur:
            if any(key in clean for key in ("scope", "trip_id", "status")):
                await cur.execute(
                    "SELECT scope, trip_id, status, updated_at, expires_at, evidence "
                    "FROM memory_items WHERE id=%s AND user_id=%s",
                    (memory_id, user_id),
                )
                row = await cur.fetchone()
                if row is None:
                    raise NotFound("记忆不存在")
                previous_status = str(row.get("status") or "")
                final_status = str(clean.get("status", previous_status))
                status_changed = (
                    "status" in clean and final_status != previous_status
                )
                if (
                    final_status == "active"
                    and previous_status != "active"
                    and "evidence" not in clean
                ):
                    evidence = _json(row.get("evidence")) or {}
                    if isinstance(evidence, dict) and "forgotten" in evidence:
                        evidence = {k: v for k, v in evidence.items() if k != "forgotten"}
                        clean["evidence"] = evidence
                final_scope = str(clean.get("scope", row.get("scope")) or "trip")
                final_trip = (
                    clean.get("trip_id", row.get("trip_id"))
                    if final_scope == "trip" else None
                )
                scope_changed = (
                    "scope" in clean
                    and str(clean.get("scope")) != str(row.get("scope"))
                )
                trip_changed = (
                    "trip_id" in clean
                    and clean.get("trip_id") != row.get("trip_id")
                )
                if (
                    final_status == "active"
                    and (status_changed or scope_changed or trip_changed)
                    and "expires_at" not in clean
                ):
                    lifecycles = await load_trip_lifecycles(cur, user_id)
                    lifecycle = (
                        lifecycles.get(str(final_trip), (None, None))[1]
                        if final_trip else None
                    )
                    clean["expires_at"] = desired_expiry(
                        scope=final_scope,
                        status="active",
                        trip_id=final_trip,
                        updated_at=utcnow(),
                        lifecycle=lifecycle,
                    )
            columns = []
            values = []
            for key, value in clean.items():
                if key in {"value", "evidence"}:
                    value = _dumps(value)
                columns.append(f"{key}=%s")
                values.append(value)
            columns.extend(["version=version+1", "updated_at=CURRENT_TIMESTAMP(3)"])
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

    async def suppressed_categories(self, user_id: str) -> set[str]:
        async with self._tx() as cur:
            await cur.execute(
                "SELECT category FROM memory_suppressions WHERE user_id=%s",
                (user_id,),
            )
            return {str(row["category"]) for row in await cur.fetchall()}

    async def list_suppressions(self, user_id: str) -> list[dict[str, Any]]:
        async with self._tx() as cur:
            await cur.execute(
                "SELECT category, created_at FROM memory_suppressions "
                "WHERE user_id=%s ORDER BY created_at, category",
                (user_id,),
            )
            return [
                {
                    "category": str(row["category"]),
                    "created_at": _timestamp(row.get("created_at")),
                }
                for row in await cur.fetchall()
            ]

    async def unsuppress_category(self, user_id: str, category: str) -> bool:
        async with self._tx() as cur:
            await cur.execute(
                "DELETE FROM memory_suppressions WHERE user_id=%s AND category=%s",
                (user_id, normalize_category(category)),
            )
            return cur.rowcount == 1

    async def purge(self, user_id: str, memory_id: str) -> None:
        """Hard-delete one owned row and enqueue its ES delete atomically."""
        async with self._tx() as cur:
            await cur.execute(
                "DELETE FROM memory_items WHERE id=%s AND user_id=%s",
                (memory_id, user_id),
            )
            if cur.rowcount != 1:
                raise NotFound("记忆不存在")
            await self.enqueue(cur, "memory_items", memory_id, "delete", {})

    async def purge_archived(self, user_id: str) -> int:
        """Hard-delete all archived rows of one user and enqueue deletes."""
        async with self._tx() as cur:
            await cur.execute(
                "SELECT id FROM memory_items WHERE user_id=%s AND status='archived'",
                (user_id,),
            )
            ids = [str(row["id"]) for row in await cur.fetchall()]
            if not ids:
                return 0
            await cur.execute(
                "DELETE FROM memory_items WHERE user_id=%s AND status='archived'",
                (user_id,),
            )
            for memory_id in ids:
                await self.enqueue(cur, "memory_items", memory_id, "delete", {})
            return len(ids)

    async def apply_forget_requests(
        self, user_id: str, text: str, *, now: datetime | None = None,
    ) -> ForgetOutcome:
        """Archive forget-request categories and record never-record suppressions."""
        outcome = ForgetOutcome()
        requests = forget_requests(text)
        unsuppress = unsuppress_categories(text)
        if not requests and not unsuppress:
            return outcome
        now = now or utcnow()
        async with self._tx() as cur:
            if unsuppress:
                placeholders = ",".join(["%s"] * len(unsuppress))
                await cur.execute(
                    f"DELETE FROM memory_suppressions WHERE user_id=%s "
                    f"AND category IN ({placeholders})",
                    (user_id, *unsuppress),
                )
                outcome.unsuppressed_categories = tuple(unsuppress)

            requested: list[str] = []
            never: list[str] = []
            for request in requests:
                for category in request.categories:
                    if category not in requested:
                        requested.append(category)
                    if request.intent == "never" and category not in never:
                        never.append(category)
            outcome.categories = tuple(requested)
            outcome.never_categories = tuple(never)
            archived_by_category: dict[str, int] = {}
            if requested:
                placeholders = ",".join(["%s"] * len(requested))
                await cur.execute(
                    f"SELECT id, category, evidence FROM memory_items "
                    f"WHERE user_id=%s AND status IN ('active','proposed') "
                    f"AND category IN ({placeholders}) FOR UPDATE",
                    (user_id, *requested),
                )
                rows = [dict(row) for row in await cur.fetchall()]
                for row in rows:
                    category = str(row["category"])
                    evidence = _json(row.get("evidence")) or {}
                    if not isinstance(evidence, dict):
                        evidence = {}
                    evidence["forgotten"] = {
                        "reason": "user_requested",
                        "at": now.isoformat(sep=" ", timespec="seconds"),
                    }
                    await cur.execute(
                        "UPDATE memory_items SET status='archived', evidence=%s, "
                        "version=version+1, updated_at=CURRENT_TIMESTAMP(3) "
                        "WHERE id=%s AND user_id=%s",
                        (_dumps(evidence), row["id"], user_id),
                    )
                    await self.enqueue(
                        cur, "memory_items", str(row["id"]), "upsert",
                        {"reason": "user_forget"},
                    )
                    outcome.archived_ids.append(str(row["id"]))
                    archived_by_category[category] = (
                        archived_by_category.get(category, 0) + 1
                    )
                outcome.archived_count = len(outcome.archived_ids)

            if never:
                for category in never:
                    await cur.execute(
                        "INSERT IGNORE INTO memory_suppressions "
                        "(user_id, category, created_at) VALUES (%s,%s,%s)",
                        (user_id, category, now),
                    )

        labels = {
            "diet": "饮食", "mobility": "行动能力", "home": "常住地",
            "companion": "同行", "pace": "节奏", "interest": "兴趣",
        }
        suffix = '可以在"我的偏好"的已归档里恢复或彻底删除。'
        for request in requests:
            names = "、".join(labels.get(category, category)
                             for category in request.categories)
            count = sum(archived_by_category.get(category, 0)
                        for category in request.categories)
            if request.intent == "never":
                note = f"已按你的要求不再记录 {names}，共归档 {count} 条。"
            else:
                note = f"已归档 {count} 条 {names} 记忆。"
            outcome.notes.append(note + suffix)
        return outcome

    async def claim_open_merge_question(
        self, user_id: str, *, now: datetime | None = None,
    ) -> dict[str, Any] | None:
        return await claim_merge_question(
            self.pool, user_id, now=now or utcnow(),
        )

    async def release_merge_question(self, user_id: str, question_id: str) -> None:
        await release_merge_question(self.pool, user_id, question_id)

    async def propose(self, user_id: str, *, category: str, value: Any,
                      evidence: str, user_text: str,
                      conversation_id: str | None = None,
                      turn_index: int | None = None,
                      trip_id: str | None = None) -> MemoryItem | None:
        """Strict typed proposal retained for non-dialogue callers only.

        The main agent no longer has a proposal tool.  This compatibility
        method can only create an inferred ``proposed`` row after the same
        closed-shape validation as the semantic write service.
        """
        try:
            preference = canonicalize_preference(category, value)[0]
        except (TypeError, ValueError):
            return None
        category, value = preference.category, preference.value
        if category in await self.suppressed_categories(user_id):
            return None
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

    async def find_similar(self, user_id: str, category: str, text: str,
                           k: int = 3, *, scope: str | None = None,
                           trip_id: str | None = None,
                           ) -> list[tuple[MemoryItem, float]] | None:
        """Nearest active items of this category/scope for a canonical phrase.

        Returns ``None`` when vectors are unavailable (provider disabled, index
        down, or embedding failure), which makes write-time matching fall back
        to the deterministic rows 1-5/7 without similarity.
        """
        search = self.search
        if search is None or not (text or "").strip():
            return None
        scope = scope or default_scope(category)
        effective_trip = trip_id if scope == "trip" else None
        try:
            hits = await search.find_similar_memory(
                user_id, text, category=category, scope=scope,
                trip_id=effective_trip, k=k,
            )
        except Exception as exc:  # noqa: BLE001 - vectors are an enhancement
            logger.info(
                "[memory] find_similar unavailable: %s", type(exc).__name__,
            )
            return None
        if hits is None:
            return None
        items = await self.list_items(
            user_id, status="active", scope=scope, trip_id=effective_trip,
        )
        by_id = {item.id: item for item in items if item.category == category}
        result: list[tuple[MemoryItem, float]] = []
        for memory_id, similarity in hits:
            item = by_id.get(str(memory_id))
            if item is not None:
                result.append((item, float(similarity)))
        return result[:k]

    async def _append_quote(self, user_id: str, item: MemoryItem, quote: str,
                            *, conversation_id: str | None = None,
                            turn_index: int | None = None) -> MemoryItem:
        evidence = _merged_evidence(
            item.evidence, quote,
            conversation_id=conversation_id, turn_index=turn_index,
        )
        return await self.update(user_id, item.id, {"evidence": evidence})

    async def apply_explicit_detailed(
        self, user_id: str, text: str, *,
        conversation_id: str | None = None,
        turn_index: int | None = None,
        trip_id: str | None = None,
        allow_questions: bool = True,
        blocked_categories: set[str] | None = None,
        parsed_statements: list[Any] | None = None,
        llm: Any = None,
        semantic: dict[str, Any] | None = None,
    ) -> ExplicitWriteOutcome:
        """Persist explicit statements and plan write-time questions (2A/2B)."""
        outcome = ExplicitWriteOutcome()
        statements = list(explicit_memories(text))
        if parsed_statements:
            seen = {
                (
                    item.category,
                    canonical_key(item.category, item.value)
                    or canonical_value(item.value),
                )
                for item in statements
            }
            for item in parsed_statements:
                marker = (
                    item.category,
                    canonical_key(item.category, item.value)
                    or canonical_value(item.value),
                )
                if marker in seen:
                    continue
                seen.add(marker)
                statements.append(item)
        try:
            suppressed = await self.suppressed_categories(user_id)
        except Exception:  # noqa: BLE001 - missing table must not break writes
            suppressed = set()
        blocked = {str(category) for category in (blocked_categories or set())}
        kept: list[Any] = []
        for statement in statements:
            if statement.category in suppressed:
                if statement.category not in outcome.suppressed_categories:
                    outcome.suppressed_categories.append(statement.category)
                outcome.trace.append({
                    "category": statement.category,
                    "relation": "suppressed",
                    "action": "skip_write",
                    "reason": "category_suppressed",
                    "status": "SKIPPED",
                })
                continue
            if statement.category in blocked:
                if statement.category not in outcome.blocked_categories:
                    outcome.blocked_categories.append(statement.category)
                outcome.trace.append({
                    "category": statement.category,
                    "relation": "blocked",
                    "action": "skip_write",
                    "reason": "same_turn_forget",
                    "status": "SKIPPED",
                })
                continue
            kept.append(statement)
        statements = kept
        if not statements:
            if has_correction_cue(text):
                outcome.unresolved_correction = True
                outcome.trace.append({
                    "relation": "conflict",
                    "action": "no_archive",
                    "reason": "correction_cue_without_target",
                    "status": "SKIPPED",
                })
            return outcome

        thresholds = semantic_config(
            self.semantic if semantic is None else semantic,
        )
        for statement in statements:
            scope = default_scope(statement.category)
            effective_trip = trip_id if scope == "trip" else None
            active = await self.list_items(
                user_id, status="active", scope=scope, trip_id=effective_trip,
            )
            if scope == "trip" and effective_trip is None:
                # A trip-scoped statement without a trip must only compare
                # against other trip-scoped rows that also have no trip_id;
                # list_items(trip_id=None) returns every trip's rows.
                active = [item for item in active if item.trip_id is None]
            same_category = [
                item for item in active if item.category == statement.category
            ]
            phrase = canonical_phrase(statement.category, statement.value) \
                or statement.evidence
            similar = await self.find_similar(
                user_id, statement.category, phrase, k=3,
                scope=scope, trip_id=effective_trip,
            )
            similarities = {
                item.id: similarity for item, similarity in (similar or [])
            }
            existing = [
                ExistingMemory.from_item(item, similarities.get(item.id))
                for item in same_category
            ]
            plan = decide_write(
                existing,
                category=statement.category,
                value=statement.value,
                correction=statement.correction,
                same_threshold=thresholds["same"],
            )
            classifier = "rules"
            new_key = canonical_key(statement.category, statement.value)
            band_candidates = [
                item for item in existing
                if item.similarity is not None
                and item.similarity >= float(thresholds["near"])
                and item.key != new_key
            ]
            if (
                bool(thresholds.get("llm_relation"))
                and llm is not None
                and statement.category in MULTI_VALUED_CATEGORIES
                and not statement.correction
                and plan.relation in {"same?", "compatible"}
                and band_candidates
            ):
                ranked = sorted(
                    band_candidates,
                    key=lambda item: (
                        item.similarity if item.similarity is not None else -1.0,
                        item.updated_at or "",
                    ),
                    reverse=True,
                )[:3]
                new_payload = {
                    "category": statement.category,
                    "value": human_value(statement.category, statement.value),
                    "canonical": canonical_phrase(
                        statement.category, statement.value,
                    ) or "",
                    "polarity": value_polarity(
                        statement.category, statement.value,
                    ),
                    "quote": statement.evidence,
                }
                existing_payload = [
                    {
                        "id": item.id,
                        "category": item.category,
                        "value": human_value(item.category, item.value),
                        "canonical": canonical_phrase(
                            item.category, item.value,
                        ) or "",
                        "polarity": item.polarity,
                        "quote": item.quote,
                    }
                    for item in ranked
                ]
                relation_map = await classify_relations_with_llm(
                    llm, new_payload, existing_payload,
                )
                classifier = "llm_relation"
                if relation_map is None:
                    plan = WritePlan(
                        "compatible",
                        create=True,
                        reason="row7_llm_relation_fallback",
                    )
                else:
                    chosen = next(
                        (
                            (item, relation_map.get(item.id))
                            for item in ranked
                            if relation_map.get(item.id) in {"same", "conflict"}
                        ),
                        None,
                    )
                    if chosen is None:
                        plan = WritePlan(
                            "compatible",
                            create=True,
                            reason="row7_llm_relation_compatible",
                        )
                    else:
                        chosen_item, relation = chosen
                        if relation == "same":
                            plan = WritePlan(
                                "same?",
                                create=True,
                                question_kind="same",
                                question_against=chosen_item.id,
                                reason="row6_llm_relation_same",
                            )
                        else:
                            plan = WritePlan(
                                "conflict",
                                create=True,
                                question_kind="conflict",
                                question_against=chosen_item.id,
                                reason="row6_llm_relation_conflict",
                            )
            outcome.trace.append({
                "category": statement.category,
                "relation": plan.relation,
                "action": (
                    "append" if plan.append_to else
                    "archive_create" if plan.archive_ids else
                    "create" if plan.create else "none"
                ),
                "question": plan.question_kind or "",
                "reason": plan.reason,
                "classifier": classifier,
                "status": "OK",
            })

            if plan.append_to is not None:
                existing_item = next(
                    item for item in same_category if item.id == plan.append_to
                )
                outcome.applied.append(await self._append_quote(
                    user_id, existing_item, statement.evidence,
                    conversation_id=conversation_id, turn_index=turn_index,
                ))
                continue

            for archive_id in plan.archive_ids:
                await self.archive(user_id, archive_id)
                outcome.archived.append(archive_id)

            evidence = _merged_evidence(
                {}, statement.evidence,
                conversation_id=conversation_id, turn_index=turn_index,
            )
            new_item = await self.create(
                user_id, category=statement.category, value=statement.value,
                source="user_explicit", status="active", scope=scope,
                trip_id=effective_trip, evidence=evidence,
            )
            outcome.applied.append(new_item)

            if (
                allow_questions
                and plan.question_kind is not None
                and plan.question_against is not None
            ):
                existing_item = next(
                    (item for item in same_category
                     if item.id == plan.question_against),
                    None,
                )
                if existing_item is not None:
                    outcome.questions.append(build_question(
                        plan.question_kind,
                        existing_item=existing_item,
                        new_item=new_item,
                        new_quote=statement.evidence,
                    ))
        return outcome

    async def apply_semantic_preferences(
        self,
        user_id: str,
        candidates: list[Any],
        *,
        user_text: str,
        conversation_id: str | None = None,
        turn_index: int | None = None,
        trip_id: str | None = None,
        blocked_categories: set[str] | None = None,
        llm: Any = None,
    ) -> ExplicitWriteOutcome:
        """Persist validated ``SemanticTurnPlan.preference_candidates``.

        This is the only conversational preference write path.  It contains no
        natural-language matching: evidence and scope are checked here, strict
        canonical values come from :mod:`src.memory.preferences`, and all
        candidates in one turn commit in one transaction.
        """
        outcome = ExplicitWriteOutcome()
        expanded: list[tuple[CanonicalPreference, PreferenceCandidate, bool]] = []
        seen: set[tuple[str, str, str]] = set()
        for raw in candidates:
            try:
                candidate = (
                    raw if isinstance(raw, PreferenceCandidate)
                    else PreferenceCandidate.model_validate(raw)
                )
                values = canonicalize_preference(candidate.category, candidate.value)
            except (TypeError, ValueError):
                outcome.trace.append({
                    "relation": "invalid", "action": "skip_write",
                    "reason": "typed_preference_validation_failed",
                    "status": "SKIPPED",
                })
                continue
            quote = candidate.evidence.quote
            if candidate.evidence.source != "user" or not evidence_quotes_user(
                quote, user_text,
            ):
                outcome.trace.append({
                    "category": candidate.category,
                    "relation": "ungrounded", "action": "skip_write",
                    "reason": "evidence_not_from_user_message",
                    "status": "SKIPPED",
                })
                continue
            explicit = bool(candidate.explicit and candidate.confidence >= 0.8)
            for preference in values:
                # An inferred duplicate is never promoted and an explicit
                # duplicate is never inserted twice.
                marker = (preference.category, preference.key, preference.scope)
                if marker in seen:
                    outcome.trace.append({
                        "category": preference.category,
                        "relation": "duplicate", "action": "skip_write",
                        "reason": "same_turn_canonical_duplicate", "status": "SKIPPED",
                    })
                    continue
                seen.add(marker)
                expanded.append((preference, candidate, explicit))

        if not expanded:
            return outcome

        select_sql = (
            "SELECT id, user_id, scope, trip_id, category, value, source, status, "
            "evidence, updated_at, expires_at, version FROM memory_items "
            "WHERE user_id=%s AND status IN ('active','proposed') FOR UPDATE"
        )
        async with self._tx() as cur:
            await cur.execute(
                "INSERT IGNORE INTO users (user_id) VALUES (%s)", (user_id,),
            )
            await cur.execute(
                "SELECT user_id FROM users WHERE user_id=%s FOR UPDATE", (user_id,),
            )
            await cur.execute(
                "SELECT category FROM memory_suppressions WHERE user_id=%s",
                (user_id,),
            )
            suppressed = {str(row["category"]) for row in await cur.fetchall()}
            await cur.execute(select_sql, (user_id,))
            stored_rows = [dict(row) for row in await cur.fetchall()]
            for row in stored_rows:
                row["value"] = _json(row.get("value"))
                row["evidence"] = _json(row.get("evidence")) or {}

            blocked = {str(category) for category in (blocked_categories or set())}
            thresholds = semantic_config(self.semantic)
            for preference, candidate, explicit in expanded:
                category, scope = preference.category, preference.scope
                if category in suppressed or category in blocked:
                    skipped = (
                        outcome.suppressed_categories
                        if category in suppressed else outcome.blocked_categories
                    )
                    if category not in skipped:
                        skipped.append(category)
                    outcome.trace.append({
                        "category": category,
                        "relation": "suppressed" if category in suppressed else "blocked",
                        "action": "skip_write",
                        "reason": (
                            "category_suppressed"
                            if category in suppressed else "same_turn_forget"
                        ),
                        "status": "SKIPPED",
                    })
                    continue

                effective_trip = trip_id if scope == "trip" else None
                in_scope = [
                    row for row in stored_rows
                    if row["category"] == category and row["scope"] == scope
                    and (
                        scope == "global"
                        or (effective_trip is None and row.get("trip_id") is None)
                        or str(row.get("trip_id")) == str(effective_trip)
                    )
                ]

                def key_of(row: dict[str, Any]) -> str | None:
                    legacy_key = canonical_key(category, row["value"])
                    if legacy_key is not None:
                        return legacy_key
                    try:
                        return canonicalize_preference(category, row["value"])[0].key
                    except (TypeError, ValueError):
                        return None

                same = [row for row in in_scope if key_of(row) == preference.key]
                active_same = [row for row in same if row["status"] == "active"]
                proposed_same = [row for row in same if row["status"] == "proposed"]
                quote = candidate.evidence.quote
                if active_same:
                    existing = active_same[0]
                    if explicit:
                        evidence = _merged_evidence(
                            existing["evidence"], quote,
                            conversation_id=conversation_id, turn_index=turn_index,
                        )
                        await cur.execute(
                            "UPDATE memory_items SET evidence=%s, "
                            "version=version+1, updated_at=CURRENT_TIMESTAMP(3) "
                            "WHERE id=%s AND user_id=%s",
                            (_dumps(evidence), existing["id"], user_id),
                        )
                        existing["evidence"] = evidence
                        outcome.applied.append(self._item(existing))
                        outcome.trace.append({
                            "category": category, "relation": "same",
                            "action": "append", "reason": "canonical_duplicate",
                            "status": "OK",
                        })
                    else:
                        outcome.trace.append({
                            "category": category, "relation": "duplicate",
                            "action": "none", "reason": "inferred_already_active",
                            "status": "SKIPPED",
                        })
                    continue

                pending_existing = proposed_same[0] if proposed_same else None
                if pending_existing is not None and not explicit:
                    outcome.trace.append({
                        "category": category, "relation": "duplicate",
                        "action": "none", "reason": "proposed_already_exists",
                        "status": "SKIPPED",
                    })
                    continue

                active = [row for row in in_scope if row["status"] == "active"]
                similar = (
                    await self.find_similar(
                        user_id,
                        category,
                        canonical_phrase(category, preference.value) or preference.human_value,
                        k=3,
                        scope=scope,
                        trip_id=effective_trip,
                    )
                    if active else None
                )
                similarities = {
                    item.id: similarity for item, similarity in (similar or [])
                }
                existing_memories = [
                    ExistingMemory.from_item(
                        self._item(row),
                        similarities.get(str(row["id"])),
                    )
                    for row in active
                ]
                plan = decide_write(
                    existing_memories,
                    category=category,
                    value=preference.value,
                    correction=bool(explicit and candidate.correction),
                    same_threshold=thresholds["same"],
                ) if active else WritePlan("create", create=True, reason="no_existing")

                classifier = "semantic_typed"
                band_candidates = [
                    item for item in existing_memories
                    if item.similarity is not None
                    and item.similarity >= float(thresholds["near"])
                    and item.key != preference.key
                ]
                if (
                    explicit
                    and bool(thresholds.get("llm_relation"))
                    and llm is not None
                    and category in MULTI_VALUED_CATEGORIES
                    and not candidate.correction
                    and plan.relation in {"same?", "compatible"}
                    and band_candidates
                ):
                    ranked = sorted(
                        band_candidates,
                        key=lambda item: (
                            item.similarity
                            if item.similarity is not None else -1.0,
                            item.updated_at or "",
                        ),
                        reverse=True,
                    )[:3]
                    new_payload = {
                        "category": category,
                        "value": preference.human_value,
                        "canonical": (
                            canonical_phrase(category, preference.value)
                            or preference.human_value
                        ),
                        "polarity": value_polarity(category, preference.value),
                        "quote": quote,
                    }
                    existing_payload = [
                        {
                            "id": item.id,
                            "category": item.category,
                            "value": human_value(item.category, item.value),
                            "canonical": (
                                canonical_phrase(item.category, item.value) or ""
                            ),
                            "polarity": item.polarity,
                            "quote": item.quote,
                        }
                        for item in ranked
                    ]
                    relation_map = await classify_relations_with_llm(
                        llm, new_payload, existing_payload,
                    )
                    classifier = "llm_relation"
                    plan = WritePlan(
                        "compatible",
                        create=True,
                        reason="row7_llm_relation_fallback",
                    )
                    if relation_map is not None:
                        chosen = next(
                            (
                                (item, relation_map.get(item.id))
                                for item in ranked
                                if relation_map.get(item.id) in {"same", "conflict"}
                            ),
                            None,
                        )
                        if chosen is None:
                            plan.reason = "row7_llm_relation_compatible"
                        else:
                            chosen_item, relation = chosen
                            plan = WritePlan(
                                (
                                    "same?"
                                    if relation == "same" else "conflict"
                                ),
                                create=True,
                                question_kind=(
                                    "same" if relation == "same" else "conflict"
                                ),
                                question_against=chosen_item.id,
                                reason=(
                                    "row6_llm_relation_same"
                                    if relation == "same"
                                    else "row6_llm_relation_conflict"
                                ),
                            )

                # Inferred or low-confidence output is never allowed to replace
                # or reinterpret a confirmed preference.  It only adds a
                # pending suggestion (and identical suggestions are deduped).
                if not explicit:
                    plan = WritePlan(
                        "propose", create=True,
                        reason="model_inferred_or_low_confidence",
                    )

                for archive_id in plan.archive_ids:
                    await cur.execute(
                        "SELECT * FROM memory_items WHERE id=%s AND user_id=%s FOR UPDATE",
                        (archive_id, user_id),
                    )
                    target = await cur.fetchone()
                    if target is None:
                        continue
                    target_dict = dict(target)
                    evidence = _json(target_dict.get("evidence")) or {}
                    if isinstance(evidence, dict):
                        evidence["forgotten"] = {
                            "reason": "corrected",
                            "at": utcnow().isoformat(sep=" ", timespec="seconds"),
                        }
                    await cur.execute(
                        "UPDATE memory_items SET status='archived', evidence=%s, "
                        "version=version+1, updated_at=CURRENT_TIMESTAMP(3) "
                        "WHERE id=%s AND user_id=%s",
                        (_dumps(evidence), archive_id, user_id),
                    )
                    await self.enqueue(
                        cur, "memory_items", str(archive_id), "upsert",
                        {
                            "category": category,
                            "status": "archived",
                            "reason": "semantic_correction",
                        },
                    )
                    for row in stored_rows:
                        if row["id"] == archive_id:
                            row["status"] = "archived"
                            row["evidence"] = evidence
                    outcome.archived.append(str(archive_id))

                status = "active" if explicit else "proposed"
                source = "user_explicit" if explicit else "inferred"
                evidence = _merged_evidence(
                    {}, quote,
                    conversation_id=conversation_id, turn_index=turn_index,
                )
                evidence["source"] = "user"
                if pending_existing is not None:
                    memory_id = str(pending_existing["id"])
                    pending_evidence = _merged_evidence(
                        pending_existing["evidence"], quote,
                        conversation_id=conversation_id, turn_index=turn_index,
                    )
                    pending_evidence["source"] = "user"
                    await cur.execute(
                        "UPDATE memory_items SET status='active', source='user_explicit', "
                        "evidence=%s, expires_at=NULL, version=version+1, "
                        "updated_at=CURRENT_TIMESTAMP(3) WHERE id=%s AND user_id=%s",
                        (_dumps(pending_evidence), memory_id, user_id),
                    )
                    await self.enqueue(
                        cur, "memory_items", memory_id, "upsert",
                        {
                            "category": category, "status": "active",
                            "source": "user_explicit",
                        },
                    )
                    pending_existing.update({
                        "status": "active", "source": "user_explicit",
                        "value": preference.value,
                        "evidence": pending_evidence, "expires_at": None,
                    })
                    created = self._item(pending_existing)
                    created_row = pending_existing
                else:
                    memory_id = str(uuid.uuid4())
                    expires_at = (
                        utcnow() + timedelta(days=14)
                        if status == "proposed" else None
                    )
                    await cur.execute(
                        "INSERT INTO memory_items "
                        "(id, user_id, scope, trip_id, category, value, source, status, "
                        "evidence, expires_at, version) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1)",
                        (
                            memory_id, user_id, scope, effective_trip, category,
                            _dumps(preference.value), source, status,
                            _dumps(evidence), expires_at,
                        ),
                    )
                    await self.enqueue(
                        cur, "memory_items", memory_id, "upsert",
                        {
                            "category": category, "status": status,
                            "source": source,
                        },
                    )
                    await cur.execute(
                        "SELECT id, user_id, scope, trip_id, category, value, source, "
                        "status, evidence, updated_at, expires_at, version "
                        "FROM memory_items WHERE id=%s AND user_id=%s",
                        (memory_id, user_id),
                    )
                    created_row = dict(await cur.fetchone())
                    created = self._item(created_row)
                    created_row["value"] = preference.value
                    created_row["evidence"] = evidence
                    stored_rows.append(created_row)
                if explicit:
                    outcome.applied.append(created)
                if (
                    explicit and plan.question_kind is not None
                    and plan.question_against is not None
                ):
                    old_row = next(
                        (row for row in active if row["id"] == plan.question_against),
                        None,
                    )
                    if old_row is not None:
                        outcome.questions.append(build_question(
                            plan.question_kind,
                            existing_item=self._item(old_row),
                            new_item=created,
                            new_quote=quote,
                        ))
                outcome.trace.append({
                    "category": category,
                    "relation": plan.relation,
                    "action": (
                        "confirm_proposed" if pending_existing is not None
                        and explicit and plan.question_kind is None
                        else "create" if explicit else "propose"
                    ),
                    "question": plan.question_kind or "",
                    "reason": (
                        "explicit_user_statement"
                        if pending_existing is not None
                        and explicit and plan.question_kind is None
                        else plan.reason
                    ),
                    "classifier": classifier,
                    "status": "OK",
                })
        return outcome

    async def apply_explicit(self, user_id: str, text: str, *,
                             conversation_id: str | None = None,
                             turn_index: int | None = None,
                             trip_id: str | None = None,
                             blocked_categories: set[str] | None = None,
                             parsed_statements: list[Any] | None = None,
                             llm: Any = None,
                             semantic: dict[str, Any] | None = None,
                             ) -> list[MemoryItem]:
        """Persist only explicit statements; this is the active-write rule."""
        outcome = await self.apply_explicit_detailed(
            user_id, text, conversation_id=conversation_id,
            turn_index=turn_index, trip_id=trip_id,
            blocked_categories=blocked_categories,
            parsed_statements=parsed_statements, llm=llm, semantic=semantic,
        )
        return outcome.applied

    async def resolve_memory_choice(
        self, user_id: str, question: dict[str, Any], message: str,
    ) -> MemoryChoiceResult:
        """Apply a user's answer to a memory question; no model call."""
        choice = match_answer(question, message)
        if choice is None:
            return MemoryChoiceResult(answered=False)
        if str(question.get("relation") or "").startswith("merge_"):
            resolved = await resolve_merge_answer(
                self.pool, user_id, question, choice, now=utcnow(),
            )
            return MemoryChoiceResult(
                answered=bool(resolved.get("answered")),
                choice=str(resolved.get("choice") or choice),
                confirmation=str(resolved.get("confirmation") or ""),
                archived=list(resolved.get("archived") or []),
                updated=None,
            )
        existing_id = str(question.get("existing_id") or "")
        new_id = str(question.get("new_id") or "")
        if choice == "两条都留":
            return MemoryChoiceResult(
                answered=True, choice=choice, confirmation="好的，两条都保留。",
            )
        if choice == "改成新的":
            archived: list[str] = []
            if existing_id:
                try:
                    await self.archive(user_id, existing_id)
                    archived.append(existing_id)
                except NotFound:
                    pass
            new_text = str(question.get("new_text") or "").strip()
            confirmation = (
                f"好的，已改成新的：{new_text}。" if new_text else "好的，已改成新的。"
            )
            return MemoryChoiceResult(
                answered=True, choice=choice, confirmation=confirmation,
                archived=archived,
            )
        if choice == "同一个意思":
            archived = []
            if new_id:
                try:
                    await self.archive(user_id, new_id)
                    archived.append(new_id)
                except NotFound:
                    pass
            updated: MemoryItem | None = None
            if existing_id:
                try:
                    existing = await self.get(user_id, existing_id)
                    quote = str(question.get("new_quote") or "")
                    updated = await self._append_quote(
                        user_id, existing, quote,
                        conversation_id=question.get("conversation_id"),
                        turn_index=question.get("turn_index"),
                    )
                except NotFound:
                    pass
            return MemoryChoiceResult(
                answered=True, choice=choice,
                confirmation="好的，已按同一个意思合并。",
                archived=archived, updated=updated,
            )
        return MemoryChoiceResult(answered=False)

    async def active_for_context(self, user_id: str, *, trip_id: str | None,
                                 query: str, search: Any = None,
                                 budget_tokens: int = 600) -> list[MemoryItem]:
        items = await self.list_items(user_id, status="active")
        items = [
            item for item in items
            if item.scope == "global" or (trip_id and item.trip_id == trip_id)
        ]
        def fit(candidates: list[MemoryItem]) -> list[MemoryItem]:
            selected: list[MemoryItem] = []
            for item in candidates:
                cost = render_memory_context([*selected, item])[1]
                if selected and cost > budget_tokens:
                    break
                selected.append(item)
            return selected

        if render_memory_context(items)[1] <= budget_tokens:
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
                and _same_memory_value(candidate.category, item.value, candidate.value)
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
