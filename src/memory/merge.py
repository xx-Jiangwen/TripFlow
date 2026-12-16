"""Stage 5: semantic merge candidate finding, questions and answers."""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from src.memory.rules import (
    MULTI_VALUED_CATEGORIES,
    canonical_key,
    canonical_phrase,
    human_value,
    polarity as value_polarity,
)
from src.memory.semantic_llm import classify_relations_with_llm

logger = logging.getLogger("tripflow")

MERGE_SAME_OPTIONS = ("同一个意思", "两条都留")
MERGE_CONFLICT_OPTIONS = ("保留旧的", "保留新的", "两条都留")
MERGE_COOLDOWN = timedelta(days=30)
IMPLEMENTED_MERGE_STATUSES = {"open", "asked", "resolved", "dismissed", "stale"}


def _get(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


def _json_obj(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, (str, bytes, bytearray)):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _json_value(value: Any) -> Any:
    if isinstance(value, (str, bytes, bytearray)):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return value
    return value


def _quote(item: Any) -> str:
    evidence = _json_obj(_get(item, "evidence", {}))
    quotes = evidence.get("quotes")
    if isinstance(quotes, list) and quotes:
        return str(quotes[-1] or "")
    return str(evidence.get("quote") or "")


def _quotes(item: Any) -> list[str]:
    evidence = _json_obj(_get(item, "evidence", {}))
    quotes = evidence.get("quotes")
    if isinstance(quotes, list):
        return [str(quote) for quote in quotes if quote]
    quote = evidence.get("quote")
    return [str(quote)] if quote else []


def _updated_text(item: Any) -> str:
    value = _get(item, "updated_at", None)
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value or "")


def _item_payload(item: Any, *, with_id: bool = False) -> dict[str, Any]:
    category = str(_get(item, "category", "") or "")
    value = _json_value(_get(item, "value"))
    payload: dict[str, Any] = {
        "category": category,
        "value": human_value(category, value),
        "canonical": canonical_phrase(category, value) or "",
        "polarity": value_polarity(category, value),
        "quote": _quote(item),
    }
    if with_id:
        payload = {"id": str(_get(item, "id")), **payload}
    return payload


@dataclass
class MergeCandidate:
    item_a: Any
    item_b: Any
    category: str
    similarity: float
    neighbours: list[tuple[Any, float]]

    def as_dict(self) -> dict[str, Any]:
        return {
            "item_a": str(_get(self.item_a, "id")),
            "item_b": str(_get(self.item_b, "id")),
            "category": self.category,
            "similarity": round(float(self.similarity), 4),
            "a_text": human_value(
                self.category, _json_value(_get(self.item_a, "value")),
            ),
            "b_text": human_value(
                self.category, _json_value(_get(self.item_b, "value")),
            ),
        }


def _pair_marker(left: str, right: str) -> tuple[str, str]:
    return (left, right) if left <= right else (right, left)


async def find_merge_candidates(
    user_id: str,
    items: list[Any],
    *,
    search: Any,
    near: float,
    existing_pairs: set[tuple[str, str]] | None = None,
    limit: int | None = None,
    neighbours_k: int = 10,
) -> list[MergeCandidate]:
    """Find active multi-valued neighbours in the same category/scope bucket."""
    if search is None:
        return []
    eligible: dict[str, Any] = {}
    for item in items:
        status = _get(item, "status", "active")
        category = str(_get(item, "category", "") or "")
        if status != "active" or category not in MULTI_VALUED_CATEGORIES:
            continue
        value = _json_value(_get(item, "value"))
        if canonical_key(category, value) is None:
            continue
        eligible[str(_get(item, "id"))] = item

    def bucket(item: Any) -> tuple[str, str, str | None]:
        scope = str(_get(item, "scope", "trip") or "trip")
        trip_id = _get(item, "trip_id") if scope == "trip" else None
        return (str(_get(item, "category")), scope, trip_id)

    neighbours: dict[str, list[tuple[Any, float]]] = {}
    pair_scores: dict[tuple[str, str], float] = {}

    def consume(item_id: str, item: Any, hits: list[tuple[str, float]]) -> None:
        if not hits:
            return
        category = str(_get(item, "category"))
        value = _json_value(_get(item, "value"))
        own_key = canonical_key(category, value)
        seen: dict[str, float] = {}
        for neighbour_id, similarity in hits:
            neighbour_id = str(neighbour_id)
            if neighbour_id == item_id or neighbour_id not in eligible:
                continue
            neighbour = eligible[neighbour_id]
            if bucket(neighbour) != bucket(item):
                continue
            if canonical_key(
                str(_get(neighbour, "category")),
                _json_value(_get(neighbour, "value")),
            ) == own_key:
                continue
            score = float(similarity)
            if score < near:
                continue
            seen[neighbour_id] = max(seen.get(neighbour_id, -2.0), score)
            marker = _pair_marker(item_id, neighbour_id)
            pair_scores[marker] = max(pair_scores.get(marker, -2.0), score)
        neighbours[item_id] = sorted(
            ((eligible[nid], score) for nid, score in seen.items()),
            key=lambda pair: (-pair[1], str(_get(pair[0], "id"))),
        )

    buckets: dict[tuple[str, str, str | None], list[tuple[str, Any, str]]] = {}
    for item_id, item in eligible.items():
        category = str(_get(item, "category"))
        phrase = canonical_phrase(category, _json_value(_get(item, "value")))
        if phrase:
            buckets.setdefault(bucket(item), []).append((item_id, item, phrase))
    for bucket_key, entries in buckets.items():
        category, scope, trip_id = bucket_key
        phrases = list(dict.fromkeys(phrase for _, _, phrase in entries))
        batch_search = getattr(search, "find_similar_memory_batch", None)
        if callable(batch_search):
            try:
                hit_map = await batch_search(
                    user_id, phrases, category=category, scope=scope,
                    trip_id=trip_id, k=neighbours_k,
                )
            except Exception as exc:  # noqa: BLE001 - vectors are optional
                logger.info(
                    "[memory] merge candidate batch search failed: %s",
                    type(exc).__name__,
                )
                continue
            if not hit_map:
                continue
            for item_id, item, phrase in entries:
                consume(item_id, item, list(hit_map.get(phrase) or []))
            continue
        # Lightweight fakes may only implement the single-phrase path.
        for item_id, item, phrase in entries:
            try:
                hits = await search.find_similar_memory(
                    user_id, phrase, category=category, scope=scope,
                    trip_id=trip_id, k=neighbours_k,
                )
            except Exception as exc:  # noqa: BLE001
                logger.info(
                    "[memory] merge candidate search failed: %s",
                    type(exc).__name__,
                )
                continue
            consume(item_id, item, list(hits or []))

    existing = {
        _pair_marker(str(left), str(right))
        for left, right in (existing_pairs or set())
    }
    candidates: list[MergeCandidate] = []
    for marker, similarity in pair_scores.items():
        if marker in existing:
            continue
        left, right = eligible[marker[0]], eligible[marker[1]]
        if (_updated_text(left), str(_get(left, "id"))) <= (
            _updated_text(right), str(_get(right, "id")),
        ):
            older, newer = left, right
        else:
            older, newer = right, left
        pair_neighbours = list(neighbours.get(str(_get(older, "id")), []))
        newer_id = str(_get(newer, "id"))
        if not any(str(_get(item, "id")) == newer_id for item, _ in pair_neighbours):
            pair_neighbours.append((newer, similarity))
        pair_neighbours.sort(
            key=lambda pair: (-pair[1], str(_get(pair[0], "id"))),
        )
        candidates.append(MergeCandidate(
            item_a=older,
            item_b=newer,
            category=str(_get(older, "category")),
            similarity=similarity,
            neighbours=pair_neighbours[:3],
        ))
    candidates.sort(
        key=lambda candidate: (
            -candidate.similarity,
            str(_get(candidate.item_a, "id")),
            str(_get(candidate.item_b, "id")),
        ),
    )
    return candidates[:limit] if limit is not None else candidates


async def classify_merge_candidate(
    llm: Any,
    candidate: MergeCandidate,
) -> str | None:
    """Classify the newer item against the older statement (up to 3 neighbours)."""
    if llm is None:
        return None
    statement = _item_payload(candidate.item_a)
    existing = [
        _item_payload(item, with_id=True)
        for item, _ in candidate.neighbours[:3]
    ]
    newer_id = str(_get(candidate.item_b, "id"))
    if not any(payload["id"] == newer_id for payload in existing):
        newer_payload = _item_payload(candidate.item_b, with_id=True)
        existing = [*existing[:2], newer_payload]
    relation_map = await classify_relations_with_llm(llm, statement, existing)
    if relation_map is None:
        return None
    return relation_map.get(newer_id)


def merge_question(kind: str, item_a: Any, item_b: Any) -> tuple[str, tuple[str, ...]]:
    old_text = human_value(
        str(_get(item_a, "category")),
        _json_value(_get(item_a, "value")),
    )
    new_text = human_value(
        str(_get(item_b, "category")),
        _json_value(_get(item_b, "value")),
    )
    if kind == "same":
        return (
            f"你之前记的是『{old_text}』，还记了『{new_text}』。这两条是同一个意思吗？",
            MERGE_SAME_OPTIONS,
        )
    return (
        f"你之前记的是『{old_text}』，还记了『{new_text}』。哪一条对？",
        MERGE_CONFLICT_OPTIONS,
    )


def _enqueue_upsert(cur: Any, memory_id: str, reason: str) -> Any:
    return cur.execute(
        "INSERT INTO outbox (aggregate, aggregate_id, op, payload) "
        "VALUES ('memory_items', %s, 'upsert', %s)",
        (str(memory_id), json.dumps({"reason": reason}, ensure_ascii=False)),
    )


async def insert_merge_question(
    cur: Any,
    user_id: str,
    kind: str,
    item_a: Any,
    item_b: Any,
    *,
    now: datetime,
) -> dict[str, Any] | None:
    question, options = merge_question(kind, item_a, item_b)
    question_id = str(uuid.uuid4())
    await cur.execute(
        "INSERT IGNORE INTO memory_merge_questions "
        "(id,user_id,kind,item_a,item_b,question,options,status,asked_at,created_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,'open',NULL,%s)",
        (
            question_id, user_id, kind, str(_get(item_a, "id")),
            str(_get(item_b, "id")), question,
            json.dumps(list(options), ensure_ascii=False), now,
        ),
    )
    if cur.rowcount != 1:
        return None
    return {
        "id": question_id,
        "kind": kind,
        "item_a": str(_get(item_a, "id")),
        "item_b": str(_get(item_b, "id")),
        "question": question,
        "options": list(options),
    }


async def mark_stale_questions(cur: Any, user_id: str) -> int:
    await cur.execute(
        "UPDATE memory_merge_questions q "
        "LEFT JOIN memory_items a ON a.id=q.item_a AND a.user_id=q.user_id "
        "AND a.status='active' "
        "LEFT JOIN memory_items b ON b.id=q.item_b AND b.user_id=q.user_id "
        "AND b.status='active' "
        "SET q.status='stale' "
        "WHERE q.user_id=%s AND q.status IN ('open','asked') "
        "AND (a.id IS NULL OR b.id IS NULL)",
        (user_id,),
    )
    return int(cur.rowcount or 0)


async def claim_open_merge_question(
    pool: Any,
    user_id: str,
    *,
    now: datetime,
) -> dict[str, Any] | None:
    """Take the oldest eligible question, mark it asked and return its payload."""
    cutoff = now - MERGE_COOLDOWN
    async with pool.acquire() as conn:
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT q.id,q.kind,q.item_a,q.item_b,q.question,q.options,q.status,"
                    "q.asked_at,q.created_at,a.category AS a_category,a.value AS a_value,"
                    "b.category AS b_category,b.value AS b_value "
                    "FROM memory_merge_questions q "
                    "JOIN memory_items a ON a.id=q.item_a AND a.user_id=q.user_id "
                    "AND a.status='active' "
                    "JOIN memory_items b ON b.id=q.item_b AND b.user_id=q.user_id "
                    "AND b.status='active' "
                    "WHERE q.user_id=%s AND (q.status='open' OR "
                    "(q.status='asked' AND q.asked_at IS NOT NULL AND q.asked_at <= %s)) "
                    "ORDER BY q.created_at ASC, q.id ASC LIMIT 1 FOR UPDATE",
                    (user_id, cutoff),
                )
                row = await cur.fetchone()
                if not row:
                    await conn.rollback()
                    return None
                await cur.execute(
                    "UPDATE memory_merge_questions SET status='asked', asked_at=%s "
                    "WHERE id=%s AND user_id=%s",
                    (now, row["id"], user_id),
                )
            await conn.commit()
        except BaseException:
            await conn.rollback()
            raise
    a_value, b_value = _json_value(row["a_value"]), _json_value(row["b_value"])
    options = row["options"]
    if isinstance(options, (str, bytes, bytearray)):
        options = json.loads(options)
    options = [str(option) for option in (options or [])]
    return {
        "kind": "memory",
        "relation": f"merge_{row['kind']}",
        "question_id": str(row["id"]),
        "existing_id": str(row["item_a"]),
        "new_id": str(row["item_b"]),
        "existing_text": human_value(str(row["a_category"]), a_value),
        "new_text": human_value(str(row["b_category"]), b_value),
        "new_quote": "",
        "question": row["question"],
        "options": options,
        "field": "memory",
        "slot": "memory",
        "category": str(row["a_category"]),
    }


async def release_merge_question(pool: Any, user_id: str, question_id: str) -> None:
    async with pool.acquire() as conn:
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "UPDATE memory_merge_questions SET status='open', asked_at=NULL "
                    "WHERE id=%s AND user_id=%s AND status='asked'",
                    (question_id, user_id),
                )
            await conn.commit()
        except BaseException:
            await conn.rollback()
            raise


def _merge_evidence_for_answer(
    item_a_evidence: dict[str, Any],
    item_b_evidence: dict[str, Any],
    item_a_id: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    quotes = _quotes({"evidence": item_a_evidence})
    quotes.extend(_quotes({"evidence": item_b_evidence}))
    merged_a = dict(item_a_evidence)
    if quotes:
        merged_a["quotes"] = quotes[-5:]
        if "quote" in merged_a:
            merged_a["quote"] = quotes[-5:][0]
    merged_b = dict(item_b_evidence)
    merged_b["merged_into"] = str(item_a_id)
    return merged_a, merged_b


async def resolve_merge_answer(
    pool: Any,
    user_id: str,
    question: dict[str, Any],
    choice: str,
    *,
    now: datetime,
) -> dict[str, Any]:
    """Apply a user's answer to a merge question; never calls a model."""
    relation = str(question.get("relation") or "")
    question_id = str(question.get("question_id") or "")
    item_a_id = str(question.get("existing_id") or "")
    item_b_id = str(question.get("new_id") or "")
    allowed = (
        {"同一个意思", "两条都留"} if relation == "merge_same"
        else {"保留旧的", "保留新的", "两条都留"}
    )
    if choice not in allowed:
        return {"answered": False, "choice": choice}
    archived: list[str] = []
    async with pool.acquire() as conn:
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT id,status FROM memory_merge_questions "
                    "WHERE id=%s AND user_id=%s FOR UPDATE",
                    (question_id, user_id),
                )
                qrow = await cur.fetchone()
                await cur.execute(
                    "SELECT id,status,evidence FROM memory_items "
                    "WHERE id IN (%s,%s) AND user_id=%s FOR UPDATE",
                    (item_a_id, item_b_id, user_id),
                )
                rows = {str(row["id"]): dict(row) for row in await cur.fetchall()}
                item_a = rows.get(item_a_id)
                item_b = rows.get(item_b_id)
                if (
                    qrow is None
                    or item_a is None
                    or item_b is None
                    or str(item_a.get("status")) != "active"
                    or str(item_b.get("status")) != "active"
                ):
                    if qrow is not None:
                        await cur.execute(
                            "UPDATE memory_merge_questions SET status='stale' "
                            "WHERE id=%s AND user_id=%s",
                            (question_id, user_id),
                        )
                    await conn.commit()
                    return {
                        "answered": True,
                        "choice": choice,
                        "confirmation": "这条记忆已变化，已关闭问题。",
                        "archived": [],
                        "updated": None,
                        "status": "stale",
                    }

                async def set_item(row: dict[str, Any], sets: dict[str, Any]) -> None:
                    columns, values = [], []
                    for key, value in sets.items():
                        if key == "evidence":
                            value = json.dumps(value, ensure_ascii=False, sort_keys=True)
                        columns.append(f"{key}=%s")
                        values.append(value)
                    columns.extend(["version=version+1", "updated_at=CURRENT_TIMESTAMP(3)"])
                    await cur.execute(
                        "UPDATE memory_items SET " + ", ".join(columns)
                        + " WHERE id=%s AND user_id=%s",
                        (*values, row["id"], user_id),
                    )
                    await _enqueue_upsert(cur, str(row["id"]), "merge_answer")

                status = "resolved"
                confirmation = "好的，两条都保留。"
                updated_id: str | None = None
                if choice == "两条都留":
                    status = "dismissed"
                    confirmation = "好的，两条都保留。"
                elif relation == "merge_same" and choice == "同一个意思":
                    a_ev = _json_obj(item_a.get("evidence"))
                    b_ev = _json_obj(item_b.get("evidence"))
                    merged_a, merged_b = _merge_evidence_for_answer(
                        a_ev, b_ev, item_a_id,
                    )
                    await set_item(item_a, {"evidence": merged_a})
                    await set_item(
                        item_b, {"status": "archived", "evidence": merged_b},
                    )
                    archived.append(item_b_id)
                    updated_id = item_a_id
                    confirmation = "好的，已合并为一条记忆。"
                elif relation == "merge_conflict" and choice == "保留旧的":
                    await set_item(item_b, {"status": "archived"})
                    archived.append(item_b_id)
                    updated_id = item_a_id
                    confirmation = "好的，已保留旧的记忆。"
                elif relation == "merge_conflict" and choice == "保留新的":
                    await set_item(item_a, {"status": "archived"})
                    archived.append(item_a_id)
                    updated_id = item_b_id
                    confirmation = "好的，已保留新的记忆。"
                await cur.execute(
                    "UPDATE memory_merge_questions SET status=%s "
                    "WHERE id=%s AND user_id=%s",
                    (status, question_id, user_id),
                )
            await conn.commit()
        except BaseException:
            await conn.rollback()
            raise
    return {
        "answered": True,
        "choice": choice,
        "confirmation": confirmation,
        "archived": archived,
        "updated": updated_id,
        "status": status,
    }
