"""Memory maintenance: expiry, forgetting, restoration, merge and shrink.

Expiry, restoration, deterministic merge and shrink never call a model.  Only
the semantic merge stage of a real (non-dry-run) run invokes the relation
classifier, and only when ``memory.semantic.llm_relation`` is enabled and an
LLM is configured; ``--dry-run`` never calls a model.  Tests can call
``run_maintenance`` directly against the test database; the CLI must never
target development data from automated tests.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import uuid
from datetime import date, datetime, timedelta
from typing import Any

from src.expiry import as_datetime, desired_expiry, load_trip_lifecycles, utcnow
from src.memory.merge import (
    classify_merge_candidate,
    find_merge_candidates,
    insert_merge_question,
    mark_stale_questions,
)
from src.memory.rules import canonical_key
from src.memory.semantic import semantic_config
from src.memory.store import MemoryStore

logger = logging.getLogger("tripflow")

_RESTORE_REASONS = {
    "end_date_passed", "start_date_passed", "inactive", "user_marked",
}
ARCHIVE_PURGE_AFTER = timedelta(days=90)
EVIDENCE_SHRINK_AFTER = timedelta(days=60)
LOCK_KEY = "tripflow:memory:maintenance"
LOCK_TTL_SECONDS = 3600
LOOP_INTERVAL_S = 24 * 3600
_loop_task: asyncio.Task | None = None


def empty_counts(*, dry_run: bool = False) -> dict[str, Any]:
    return {
        "dry_run": dry_run,
        "users": 0,
        "refreshed": 0,
        "archived": 0,
        "restored": 0,
        "purged": 0,
        "merged_groups": 0,
        "merged_items": 0,
        "shrunk": 0,
        "merge_candidates": 0,
        "merge_questions": 0,
        "merge_question_stale": 0,
        "candidate_pairs": [],
    }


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
            return None
    return value


def _evidence_quotes(evidence: dict[str, Any]) -> list[str]:
    quotes = evidence.get("quotes")
    if isinstance(quotes, list):
        return [str(item) for item in quotes if item]
    quote = evidence.get("quote")
    return [str(quote)] if quote else []


def _merge_evidence(
    keeper_evidence: dict[str, Any],
    others: list[dict[str, Any]],
) -> dict[str, Any]:
    quotes = _evidence_quotes(keeper_evidence)
    for other in others:
        quotes.extend(_evidence_quotes(other["evidence"]))
    merged = dict(keeper_evidence)
    if quotes:
        merged["quotes"] = quotes[-5:]
        if "quote" in merged:
            merged["quote"] = quotes[-5:][0]
    return merged


async def _update_item(
    cur: Any,
    user_id: str,
    item: dict[str, Any],
    *,
    sets: dict[str, Any],
    reason: str,
    touch_updated_at: bool = True,
) -> None:
    columns: list[str] = []
    values: list[Any] = []
    for key, value in sets.items():
        if key == "evidence":
            value = json.dumps(value, ensure_ascii=False, sort_keys=True)
        columns.append(f"{key}=%s")
        values.append(value)
    columns.append("version=version+1")
    if touch_updated_at:
        columns.append("updated_at=CURRENT_TIMESTAMP(3)")
    await cur.execute(
        "UPDATE memory_items SET " + ", ".join(columns)
        + " WHERE id=%s AND user_id=%s",
        (*values, item["id"], user_id),
    )
    await MemoryStore.enqueue(
        cur, "memory_items", str(item["id"]), "upsert",
        {"reason": reason},
    )


async def _process_user(
    conn: Any,
    user_id: str,
    *,
    dry_run: bool,
    now: datetime,
    today: date,
    counts: dict[str, Any],
) -> None:
    async with conn.cursor() as cur:
        lifecycles = await load_trip_lifecycles(cur, user_id, today=today)
        await cur.execute(
            "SELECT id, user_id, scope, trip_id, category, value, source, status, "
            "evidence, updated_at, expires_at, version FROM memory_items "
            "WHERE user_id=%s",
            (user_id,),
        )
        items: dict[str, dict[str, Any]] = {}
        for row in await cur.fetchall():
            item = dict(row)
            item["value"] = _json_value(item.get("value"))
            item["evidence"] = _json_obj(item.get("evidence"))
            item["updated_at_dt"] = as_datetime(item.get("updated_at"))
            item["expires_at_dt"] = as_datetime(item.get("expires_at"))
            items[str(item["id"])] = item

        # 1. refresh expires_at for active/proposed rows.
        for item in items.values():
            if item["status"] not in {"active", "proposed"}:
                continue
            found = lifecycles.get(str(item.get("trip_id"))) if item.get("trip_id") else None
            lifecycle = found[1] if found else None
            desired = desired_expiry(
                scope=item["scope"],
                status=item["status"],
                trip_id=item.get("trip_id"),
                updated_at=item.get("updated_at"),
                lifecycle=lifecycle,
                now=now,
            )
            current = item.get("expires_at_dt")
            if desired == current:
                continue
            counts["refreshed"] += 1
            item["expires_at_dt"] = desired
            if not dry_run:
                await cur.execute(
                    "UPDATE memory_items SET expires_at=%s WHERE id=%s AND user_id=%s",
                    (desired, item["id"], user_id),
                )

        # 2. archive expired active/proposed rows with forgotten evidence.
        for item in items.values():
            if item["status"] not in {"active", "proposed"}:
                continue
            expiry = item.get("expires_at_dt")
            if expiry is None or expiry > now:
                continue
            found = lifecycles.get(str(item.get("trip_id"))) if item.get("trip_id") else None
            lifecycle = found[1] if found else None
            if item["status"] == "proposed":
                reason = "proposal_expired"
            elif item["scope"] == "trip" and lifecycle is not None \
                    and lifecycle.state == "ended":
                reason = lifecycle.reason
            elif item["scope"] == "trip":
                reason = "inactive"
            else:
                reason = "expired"
            evidence = dict(item["evidence"])
            evidence["forgotten"] = {
                "reason": reason,
                "at": now.isoformat(sep=" ", timespec="seconds"),
                "trip_id": item.get("trip_id"),
            }
            item["status"] = "archived"
            item["evidence"] = evidence
            item["updated_at_dt"] = now
            counts["archived"] += 1
            if not dry_run:
                await _update_item(
                    cur, user_id, item,
                    sets={"status": "archived", "evidence": evidence},
                    reason="maintenance_forget",
                )

        # 3. restore rows whose trip is no longer ended.
        for item in items.values():
            if item["status"] != "archived":
                continue
            forgotten = item["evidence"].get("forgotten")
            if not isinstance(forgotten, dict):
                continue
            if forgotten.get("reason") not in _RESTORE_REASONS:
                continue
            trip_id = item.get("trip_id")
            found = lifecycles.get(str(trip_id)) if trip_id else None
            if found is None or found[1].state == "ended":
                continue
            evidence = {
                key: value for key, value in item["evidence"].items()
                if key != "forgotten"
            }
            item["status"] = "active"
            item["evidence"] = evidence
            item["expires_at_dt"] = None
            item["updated_at_dt"] = now
            counts["restored"] += 1
            if not dry_run:
                await _update_item(
                    cur, user_id, item,
                    sets={"status": "active", "evidence": evidence, "expires_at": None},
                    reason="maintenance_restore",
                )

        # 4a. purge archived rows older than 90 days.
        purge_cutoff = now - ARCHIVE_PURGE_AFTER
        for item_id, item in list(items.items()):
            if item["status"] != "archived":
                continue
            updated = item.get("updated_at_dt")
            if updated is not None and updated < purge_cutoff:
                counts["purged"] += 1
                if not dry_run:
                    await cur.execute(
                        "DELETE FROM memory_items WHERE id=%s AND user_id=%s",
                        (item["id"], user_id),
                    )
                    await MemoryStore.enqueue(
                        cur, "memory_items", str(item["id"]), "delete",
                        {"reason": "maintenance_purge"},
                    )
                items.pop(item_id, None)

        # 4b. exact merge of active items with the same canonical key.
        groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
        for item in items.values():
            if item["status"] != "active":
                continue
            key = canonical_key(item["category"], item["value"])
            if key is None:
                continue
            if item["scope"] == "global":
                group_key = (item["category"], key, "global", None)
            else:
                group_key = (item["category"], key, "trip", item.get("trip_id"))
            groups.setdefault(group_key, []).append(item)

        for group in groups.values():
            if len(group) < 2:
                continue
            order = sorted(
                group,
                key=lambda item: (
                    0 if item.get("source") == "user_explicit" else 1,
                    item.get("updated_at_dt") or now,
                    str(item["id"]),
                ),
            )
            keeper, others = order[0], order[1:]
            keeper_evidence = _merge_evidence(keeper["evidence"], others)
            counts["merged_groups"] += 1
            counts["merged_items"] += len(others)
            if not dry_run and keeper_evidence != keeper["evidence"]:
                await _update_item(
                    cur, user_id, keeper,
                    sets={"evidence": keeper_evidence},
                    reason="maintenance_merge_keeper",
                )
            keeper["evidence"] = keeper_evidence
            keeper["updated_at_dt"] = now
            for other in others:
                evidence = dict(other["evidence"])
                evidence["merged_into"] = keeper["id"]
                other["status"] = "archived"
                other["evidence"] = evidence
                other["updated_at_dt"] = now
                if not dry_run:
                    await _update_item(
                        cur, user_id, other,
                        sets={"status": "archived", "evidence": evidence},
                        reason="maintenance_merge_archive",
                    )

        # 4c. shrink old evidence lists to their last two quotes.
        shrink_cutoff = now - EVIDENCE_SHRINK_AFTER
        for item in items.values():
            updated = item.get("updated_at_dt")
            if updated is None or updated >= shrink_cutoff:
                continue
            evidence = item["evidence"]
            quotes = _evidence_quotes(evidence)
            if len(quotes) <= 2:
                continue
            reduced = dict(evidence)
            reduced["quotes"] = quotes[-2:]
            if "quote" in reduced:
                reduced["quote"] = quotes[-2]
            item["evidence"] = reduced
            counts["shrunk"] += 1
            if not dry_run:
                await _update_item(
                    cur, user_id, item,
                    sets={"evidence": reduced},
                    reason="maintenance_evidence_shrink",
                    touch_updated_at=False,
                )

        if not dry_run:
            counts["merge_question_stale"] += await mark_stale_questions(cur, user_id)


async def run_maintenance(
    pool: Any,
    *,
    dry_run: bool = False,
    user_id: str | None = None,
    now: datetime | None = None,
    today: date | None = None,
    search: Any = None,
    llm: Any = None,
    semantic: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run the deterministic per-user maintenance job and return counts."""
    now = now or utcnow()
    today = today or now.date()
    counts = empty_counts(dry_run=dry_run)
    async with pool.acquire() as conn:
        try:
            async with conn.cursor() as cur:
                if user_id:
                    users = [user_id]
                else:
                    await cur.execute(
                        "SELECT DISTINCT user_id FROM memory_items ORDER BY user_id",
                    )
                    users = [str(row["user_id"]) for row in await cur.fetchall()]
            counts["users"] = len(users)
            for uid in users:
                await _process_user(
                    conn, uid, dry_run=dry_run, now=now, today=today, counts=counts,
                )
            if dry_run:
                await conn.rollback()
            else:
                await conn.commit()
        except BaseException:
            await conn.rollback()
            raise
    cfg = semantic_config(semantic)
    if search is not None and users:
        if not dry_run and (not cfg.get("llm_relation") or llm is None):
            return counts
        for uid in users:
            await _run_semantic_merge(
                pool, uid, search=search, llm=llm, dry_run=dry_run,
                now=now, near=float(cfg["near"]),
                limit=int(cfg.get("merge_pairs_per_run", 5)),
                counts=counts,
            )
    return counts


async def _run_semantic_merge(
    pool: Any,
    user_id: str,
    *,
    search: Any,
    llm: Any,
    dry_run: bool,
    now: datetime,
    near: float,
    limit: int,
    counts: dict[str, Any],
) -> None:
    store = MemoryStore(pool)
    items = await store.list_items(user_id, status="active")
    async with pool.acquire() as conn:
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT item_a,item_b FROM memory_merge_questions WHERE user_id=%s",
                    (user_id,),
                )
                existing_pairs = {
                    (str(row["item_a"]), str(row["item_b"]))
                    for row in await cur.fetchall()
                }
        finally:
            await conn.rollback()
    candidates = await find_merge_candidates(
        user_id, items, search=search, near=near,
        existing_pairs=existing_pairs, limit=limit,
    )
    counts["merge_candidates"] += len(candidates)
    counts["candidate_pairs"].extend(
        candidate.as_dict() for candidate in candidates
    )
    if dry_run:
        return
    for candidate in candidates:
        relation = await classify_merge_candidate(llm, candidate)
        if relation not in {"same", "conflict"}:
            continue
        async with pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    created = await insert_merge_question(
                        cur, user_id, relation, candidate.item_a,
                        candidate.item_b, now=now,
                    )
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
        if created is not None:
            counts["merge_questions"] += 1


def maintenance_enabled() -> bool:
    value = os.getenv("TRIPFLOW_MAINTENANCE", "1").strip().lower()
    return value not in {"0", "off"}


async def _redis_lock() -> tuple[Any, str] | None:
    try:
        import yaml
        from pathlib import Path
        from redis.asyncio import from_url

        config = yaml.safe_load(
            (Path(__file__).resolve().parents[2] / "config/config.yaml").read_text(
                encoding="utf-8",
            )
        ) or {}
        url = ((config.get("memory") or {}).get("redis_url")
               or "redis://localhost:6379/0")
        client = from_url(url, socket_connect_timeout=1, socket_timeout=1)
        token = uuid.uuid4().hex
        acquired = await client.set(LOCK_KEY, token, nx=True, ex=LOCK_TTL_SECONDS)
        if not acquired:
            await client.aclose()
            return None
        return client, token
    except Exception as exc:  # noqa: BLE001 - lock failure never affects a turn
        logger.warning("[memory] maintenance lock unavailable: %s", type(exc).__name__)
        return None


async def run_locked(pool: Any, *, search: Any = None,
                     llm: Any = None) -> dict[str, Any] | None:
    lock = await _redis_lock()
    if lock is None:
        return None
    client, token = lock
    try:
        return await run_maintenance(
            pool, dry_run=False, search=search, llm=llm,
        )
    finally:
        try:
            stored = await client.get(LOCK_KEY)
            if stored in (token, token.encode()):
                await client.delete(LOCK_KEY)
        except Exception:  # noqa: BLE001
            pass
        try:
            await client.aclose()
        except Exception:  # noqa: BLE001
            pass


async def _loop(pool: Any, search: Any = None) -> None:
    while True:
        try:
            llm = None
            try:
                from src.llm import LLM

                llm = LLM(model_name="qwen-fast")
            except Exception:  # noqa: BLE001 - maintenance runs without a model if unavailable
                llm = None
            await run_locked(pool, search=search, llm=llm)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("[memory] maintenance failed: %s", type(exc).__name__)
        await asyncio.sleep(LOOP_INTERVAL_S)


async def start_maintenance_loop(pool: Any, *, search: Any = None) -> None:
    global _loop_task
    if not maintenance_enabled() or pool is None:
        return
    if _loop_task is None or _loop_task.done():
        _loop_task = asyncio.create_task(
            _loop(pool, search), name="tripflow-memory-maintenance",
        )


async def stop_maintenance_loop() -> None:
    global _loop_task
    if _loop_task is not None:
        _loop_task.cancel()
        try:
            await _loop_task
        except asyncio.CancelledError:
            pass
        _loop_task = None


async def reconcile_memory_index(
    pool: Any,
    index: Any,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Delete ES memory documents whose MySQL row no longer exists."""
    es_ids = await index.list_memory_ids()
    async with pool.acquire() as conn:
        try:
            async with conn.cursor() as cur:
                await cur.execute("SELECT id FROM memory_items")
                mysql_ids = {str(row["id"]) for row in await cur.fetchall()}
        finally:
            await conn.rollback()
    stale = sorted(set(es_ids) - mysql_ids)
    if not dry_run:
        for memory_id in stale:
            await index.delete("memory_items", memory_id)
        refresh = getattr(index, "refresh", None)
        if callable(refresh):
            await refresh()
    return {
        "checked": len(es_ids),
        "stale": len(stale),
        "deleted": 0 if dry_run else len(stale),
        "stale_ids": stale,
    }


async def _cli(args: argparse.Namespace) -> int:
    from src.trips import db as trip_db
    from src.trips.migrate import apply_migrations

    pool = await trip_db.create_pool()
    try:
        await apply_migrations(pool)
        if args.reconcile_index:
            from src.memory.search import ElasticSearchIndex

            index = ElasticSearchIndex(embedding_provider=None)
            try:
                result = await reconcile_memory_index(
                    pool, index, dry_run=args.dry_run,
                )
            finally:
                await index.close()
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        from src.embedding import get_embedding_provider
        from src.memory.search import ElasticSearchIndex

        index = ElasticSearchIndex(
            embedding_provider=get_embedding_provider(),
        )
        llm = None
        if not args.dry_run:
            try:
                from src.llm import LLM

                llm = LLM(model_name="qwen-fast")
            except Exception:  # noqa: BLE001 - no key/config => classification is skipped
                llm = None
        try:
            result = await run_maintenance(
                pool, dry_run=args.dry_run, user_id=args.user_id,
                search=index, llm=llm,
            )
        finally:
            await index.close()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    finally:
        await trip_db.close_pool(pool)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--user-id", default=None)
    parser.add_argument("--reconcile-index", action="store_true")
    args = parser.parse_args(argv)
    return asyncio.run(_cli(args))


if __name__ == "__main__":
    raise SystemExit(main())
