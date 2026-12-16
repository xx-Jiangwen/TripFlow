"""Memory compression and forgetting slices 1-4."""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from typing import Any

import httpx
import pytest
import pytest_asyncio

from src.agent.resolver import _heuristic_params, _parse_slot, parse_date_value
from src.agent.store import MySQLConversationStore
from src.agent.travel_state import parse_day_range
from src.api import app
from src.memory.context import render_memory_context
from src.memory.expiry import (
    PROPOSAL_TTL,
    TRIPLESS_TTL,
    desired_expiry,
    expiry_for_ended_trip,
    utcnow,
)
from src.memory.maintenance import reconcile_memory_index, run_maintenance
from src.memory.models import MemoryItem
from src.memory.search import OutboxWorker
from src.memory.store import MemoryStore
from src.trips.errors import NotFound
from src.trips.lifecycle import trip_lifecycle
from src.trips.service import TripService
from src.trips.store import TripStore
from tests.agent_fakes import parse_sse

HEADERS = {"X-Requested-With": "XMLHttpRequest"}


async def _sql(pool, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
    async with pool.acquire() as conn:
        try:
            async with conn.cursor() as cur:
                await cur.execute(sql, args)
                try:
                    rows = [dict(row) for row in await cur.fetchall()]
                except Exception:
                    rows = []
            await conn.commit()
            return rows
        finally:
            await conn.rollback()


async def _seed_trip(
    pool, user_id: str, trip_id: str, *,
    start_date: date | None = None, end_date: date | None = None,
    status: str = "active", archived_at: datetime | None = None,
    updated_at: datetime | None = None, title: str = "trip",
) -> None:
    await _sql(pool, "INSERT IGNORE INTO users (user_id) VALUES (%s)", (user_id,))
    await _sql(
        pool,
        "INSERT INTO trips (trip_id,user_id,title,destinations,start_date,end_date,"
        "status,archived_at,updated_at,origin,version) "
        "VALUES (%s,%s,%s,'[]',%s,%s,%s,%s,%s,'saved',1)",
        (
            trip_id, user_id, title, start_date, end_date, status, archived_at,
            updated_at or utcnow(),
        ),
    )


async def _item_row(pool, memory_id: str) -> dict[str, Any]:
    rows = await _sql(
        pool,
        "SELECT id,status,evidence,updated_at,expires_at,version FROM memory_items "
        "WHERE id=%s",
        (memory_id,),
    )
    row = rows[0]
    row["evidence"] = json.loads(row["evidence"]) if isinstance(row["evidence"], str) else row["evidence"]
    return row


# ---------------------------------------------------------------------------
# Slice 1: migration, lifecycle, ranges, expiry, read filter, maintenance
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_migration_011_adds_expires_at_and_index(trip_pool):
    columns = await _sql(
        trip_pool,
        "SHOW COLUMNS FROM memory_items LIKE 'expires_at'",
    )
    assert columns and columns[0]["Field"] == "expires_at"
    indexes = await _sql(trip_pool, "SHOW INDEX FROM memory_items")
    expiry_index = [row for row in indexes if row["Key_name"] == "idx_memory_expiry"]
    assert [row["Column_name"] for row in expiry_index] == [
        "user_id", "status", "expires_at",
    ]


def test_trip_lifecycle_one_case_per_rule_relative_to_today():
    today = date(2026, 12, 16)
    archived = trip_lifecycle({
        "archived_at": datetime(2026, 12, 1, 10),
        "status": "ended", "end_date": date(2026, 1, 1),
    }, today)
    assert (archived.state, archived.ended_on, archived.reason) == (
        "ended", date(2026, 12, 1), "trip_deleted",
    )

    marked = trip_lifecycle({
        "status": "ended", "updated_at": datetime(2026, 12, 10, 9),
        "end_date": date(2027, 1, 1),
    }, today)
    assert (marked.state, marked.ended_on, marked.reason) == (
        "ended", date(2026, 12, 10), "user_marked",
    )

    passed = trip_lifecycle({
        "start_date": today - timedelta(days=10),
        "end_date": today - timedelta(days=2),
    }, today)
    assert (passed.state, passed.ended_on, passed.reason) == (
        "ended", today - timedelta(days=2), "end_date_passed",
    )

    start_only = trip_lifecycle({
        "start_date": today - timedelta(days=20), "end_date": None,
    }, today)
    assert (start_only.state, start_only.ended_on, start_only.reason) == (
        "ended", today - timedelta(days=6), "start_date_passed",
    )
    with_plan = trip_lifecycle({
        "start_date": today - timedelta(days=20), "end_date": None,
    }, today, last_planned_day=today - timedelta(days=1))
    assert (with_plan.reason, with_plan.ended_on) == (
        "start_date_passed", today - timedelta(days=1),
    )

    inactive = trip_lifecycle({
        "start_date": None, "end_date": None,
        "updated_at": datetime(2026, 1, 1, 0),
    }, today)
    assert (inactive.state, inactive.ended_on, inactive.reason) == (
        "ended", date(2026, 1, 1) + timedelta(days=180), "inactive",
    )

    ongoing = trip_lifecycle({
        "start_date": today - timedelta(days=1),
        "end_date": today + timedelta(days=2),
    }, today)
    assert (ongoing.state, ongoing.ended_on, ongoing.reason) == ("ongoing", None, "")
    ongoing_open = trip_lifecycle({
        "start_date": today, "end_date": None,
    }, today)
    assert ongoing_open.state == "ongoing"

    planning = trip_lifecycle({
        "start_date": today + timedelta(days=3), "end_date": None,
    }, today)
    assert (planning.state, planning.ended_on, planning.reason) == ("planning", None, "")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("东京3至5天", (3, 5)),
        ("东京3到5天", (3, 5)),
        ("东京3-5天", (3, 5)),
        ("东京三到五天", (3, 5)),
        ("三天到五天", (3, 5)),
        ("3天到5天", (3, 5)),
        ("玩4天", (4, 4)),
        ("东京玩5天", (5, 5)),
    ],
)
def test_day_range_parsing(text, expected):
    assert parse_day_range_from_text_for_test(text) == expected


def parse_day_range_from_text_for_test(text: str):
    from src.agent.resolver import parse_day_range_from_text

    return parse_day_range_from_text(text)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (3, (3, 3)),
        ("3至5天", (3, 5)),
        ("三到五天", (3, 5)),
        ("三天到五天", (3, 5)),
        ("3天到5天", (3, 5)),
        ([3, 5], (3, 5)),
        (["5", "3"], (3, 5)),
        ("not days", None),
        ([3], None),
        (31, None),
    ],
)
def test_host_day_range_validation_for_model_values(value, expected):
    assert parse_day_range(value) == expected


@pytest.mark.asyncio
async def test_end_date_uses_days_max_and_state_keeps_days_min_max(trip_pool):
    conversation = MySQLConversationStore(trip_pool)
    turn = await conversation.begin_turn("range-owner", None, "东京3至5天")
    start = date(2026, 12, 21)
    topic = await conversation.create_topic(
        "range-owner", turn.conversation_id, turn_index=turn.turn_index,
        title="东京旅行", destination="东京", start_date=start.isoformat(),
    )
    params = _heuristic_params("东京3至5天", start)
    assert params["days"] == 5 and params["days_min"] == 3 and params["days_max"] == 5
    await conversation.apply_topic_state(
        "range-owner", turn.conversation_id, topic["topic_id"],
        params=params, turn_index=turn.turn_index + 1, source="test",
    )
    rows = await _sql(
        trip_pool, "SELECT start_date,end_date,travel_state FROM trips WHERE trip_id=%s",
        (topic["trip_id"],),
    )
    row = rows[0]
    assert row["start_date"] == start
    assert row["end_date"] == start + timedelta(days=4)
    state = json.loads(row["travel_state"]) if isinstance(row["travel_state"], str) else row["travel_state"]
    assert state["days"]["value"] == 5
    assert state["days_min"]["value"] == 3
    assert state["days_max"]["value"] == 5

    # A model-style string/list days value is normalized by the host, never raw.
    for raw_days, expected in (("3至5天", (3, 5)), ([3, 5], (3, 5))):
        applied, rejected, state_out = await conversation.apply_topic_state(
            "range-owner", turn.conversation_id, topic["topic_id"],
            params={"days": raw_days}, turn_index=turn.turn_index + 2,
            source="model-like", explicit_fields={"days"},
        )
        assert "days" in applied
        assert state_out["days"]["value"] == expected[1]
        assert state_out["days_min"]["value"] == expected[0]
        assert state_out["days_max"]["value"] == expected[1]
    applied_bad, rejected_bad, state_bad = await conversation.apply_topic_state(
        "range-owner", turn.conversation_id, topic["topic_id"],
        params={"days": "many"}, turn_index=turn.turn_index + 3,
        source="model-like", explicit_fields={"days"},
    )
    assert "days" in rejected_bad
    assert state_bad["days_max"]["value"] == 5


def test_start_date_narrow_range_takes_later_date_unrelated_dates_keep_first():
    reference = date(2026, 12, 16)
    assert parse_date_value("12月20号或21号出发", reference) == date(2026, 12, 21)
    assert parse_date_value("20号到21号出发", reference) == date(2026, 12, 21)
    assert parse_date_value("20号去，21号回", reference) == date(2026, 12, 20)
    # 「到」 introducing a longer trip span keeps the legacy first date.
    assert parse_date_value("1月20号到1月25号去日本", reference) == date(2027, 1, 20)
    assert parse_date_value("20号到25号", reference) == date(2026, 12, 20)
    assert _parse_slot("days", "3至5天", reference) == {
        "days": 5, "days_min": 3, "days_max": 5,
    }


def test_expiry_values_per_row_and_updated_at_age():
    now = datetime(2026, 12, 16, 12, 0)
    updated = datetime(2026, 12, 1, 9, 0)
    ended = expiry_for_ended_trip(trip_lifecycle(
        {"end_date": date(2026, 12, 10)}, now.date(),
    ))
    assert ended == datetime(2026, 12, 10) + timedelta(days=30)
    deleted = expiry_for_ended_trip(trip_lifecycle(
        {"archived_at": datetime(2026, 12, 10, 8)}, now.date(),
    ))
    assert deleted == datetime(2026, 12, 10)

    not_ended = trip_lifecycle({"end_date": date(2027, 1, 2)}, now.date())
    assert desired_expiry(
        scope="trip", status="active", trip_id="t", updated_at=updated,
        lifecycle=not_ended, now=now,
    ) is None
    assert desired_expiry(
        scope="trip", status="active", trip_id=None, updated_at=updated,
        lifecycle=None, now=now,
    ) == updated + TRIPLESS_TTL
    assert desired_expiry(
        scope="global", status="active", trip_id=None, updated_at=updated,
        lifecycle=None, now=now,
    ) is None
    assert desired_expiry(
        scope="global", status="proposed", trip_id=None, updated_at=updated,
        lifecycle=None, now=now,
    ) == updated + PROPOSAL_TTL


@pytest.mark.asyncio
async def test_read_path_excludes_expired_active_and_proposed_without_writing(
    trip_pool,
):
    store = MemoryStore(trip_pool)
    active = await store.create(
        "expiry-reader", category="diet", value={"restriction": "海鲜"},
        source="user_explicit", status="active",
    )
    proposed = await store.propose(
        "expiry-reader", category="diet", value={"restriction": "牛肉"},
        evidence="我不吃牛肉", user_text="我不吃牛肉",
    )
    assert proposed is not None and proposed.expires_at is not None
    assert (await store.create(
        "expiry-reader", category="home", value={"description": "上海"},
        source="user_explicit", status="active",
    )).expires_at is None
    past = utcnow() - timedelta(seconds=5)
    await _sql(
        trip_pool, "UPDATE memory_items SET expires_at=%s WHERE id IN (%s,%s)",
        (past, active.id, proposed.id),
    )
    active_now = await store.list_items("expiry-reader", status="active")
    assert {item.category for item in active_now} == {"home"}
    assert await store.list_items("expiry-reader", status="proposed") == []
    # Not archived by a read.
    raw = await _sql(
        trip_pool, "SELECT status FROM memory_items WHERE id=%s", (active.id,),
    )
    assert raw[0]["status"] == "active"
    # Archived rows are not filtered.
    await store.archive("expiry-reader", active.id)
    archived = await store.list_items("expiry-reader", status="archived")
    assert [item.id for item in archived] == [active.id]


@pytest.mark.asyncio
async def test_maintenance_dry_run_real_idempotent_and_restore_after_extension(
    trip_pool,
):
    user_id = "maintenance-owner"
    today = date.today()
    now = utcnow()
    await _seed_trip(
        trip_pool, user_id, "trip-ended",
        start_date=today - timedelta(days=50), end_date=today - timedelta(days=40),
    )
    await _seed_trip(
        trip_pool, user_id, "trip-future",
        start_date=today + timedelta(days=5), end_date=today + timedelta(days=8),
    )
    store = MemoryStore(trip_pool)
    expired = await store.create(
        user_id, category="interest", value={"description": "温泉"},
        source="user_explicit", status="active", scope="trip", trip_id="trip-ended",
    )
    restored_candidate = await store.create(
        user_id, category="companion", value={"description": "家人"},
        source="user_explicit", status="active", scope="trip", trip_id="trip-future",
    )
    await _sql(
        trip_pool, "UPDATE memory_items SET status='archived', expires_at=%s, evidence=%s, updated_at=%s "
        "WHERE id=%s",
        (
            None,
            json.dumps({
                "quote": "我和家人一起去旅行",
                "forgotten": {"reason": "end_date_passed", "at": "2026-11-01", "trip_id": "trip-future"},
            }, ensure_ascii=False),
            now - timedelta(days=2), restored_candidate.id,
        ),
    )
    proposed = await store.propose(
        user_id, category="diet", value={"restriction": "花生"},
        evidence="我不吃花生", user_text="我不吃花生",
    )
    assert proposed is not None
    await _sql(
        trip_pool, "UPDATE memory_items SET expires_at=%s, updated_at=%s WHERE id=%s",
        (now - timedelta(days=1), now - timedelta(days=20), proposed.id),
    )
    old_archived = await store.create(
        user_id, category="diet", value={"restriction": "奶"},
        source="user_explicit", status="archived", scope="global",
    )
    await _sql(
        trip_pool, "UPDATE memory_items SET updated_at=%s WHERE id=%s",
        (now - timedelta(days=100), old_archived.id),
    )

    dry = await run_maintenance(trip_pool, dry_run=True, user_id=user_id, now=now)
    assert dry["dry_run"] is True
    assert dry["refreshed"] == 2
    assert dry["archived"] == 2  # ended-trip item + expired proposal
    assert dry["restored"] == 1
    assert dry["purged"] == 1
    # Dry-run did not mutate the database.
    assert (await _item_row(trip_pool, expired.id))["status"] == "active"
    assert (await _item_row(trip_pool, proposed.id))["status"] == "proposed"
    assert (await _item_row(trip_pool, restored_candidate.id))["status"] == "archived"
    assert (await _item_row(trip_pool, old_archived.id))["status"] == "archived"

    real = await run_maintenance(trip_pool, user_id=user_id, now=now)
    assert real["refreshed"] == 2
    assert real["archived"] == 2
    assert real["restored"] == 1
    assert real["purged"] == 1
    expired_row = await _item_row(trip_pool, expired.id)
    assert expired_row["status"] == "archived"
    assert expired_row["evidence"]["forgotten"]["reason"] == "end_date_passed"
    assert expired_row["evidence"]["forgotten"]["trip_id"] == "trip-ended"
    assert expired_row["expires_at"] == datetime.combine(
        today - timedelta(days=40) + timedelta(days=30), time.min,
    )
    assert (await _item_row(trip_pool, proposed.id))["status"] == "archived"
    assert (await _item_row(trip_pool, proposed.id))["evidence"]["forgotten"]["reason"] == "proposal_expired"
    restored_row = await _item_row(trip_pool, restored_candidate.id)
    assert restored_row["status"] == "active"
    assert "forgotten" not in restored_row["evidence"]
    assert restored_row["expires_at"] is None
    purged = await _sql(
        trip_pool, "SELECT id FROM memory_items WHERE id=%s", (old_archived.id,),
    )
    assert purged == []

    second = await run_maintenance(trip_pool, user_id=user_id, now=now)
    assert second["refreshed"] == 0
    assert second["archived"] == second["restored"] == second["purged"] == 0
    assert second["merged_groups"] == second["shrunk"] == 0
    assert (await _item_row(trip_pool, expired.id))["status"] == "archived"

    # Extending the ended trip restores its archived memory.
    await _sql(
        trip_pool,
        "UPDATE trips SET start_date=%s, end_date=%s WHERE trip_id=%s",
        (today + timedelta(days=1), today + timedelta(days=4), "trip-ended"),
    )
    after_extend = await run_maintenance(trip_pool, user_id=user_id, now=now)
    assert after_extend["restored"] == 1
    restored_expired = await _item_row(trip_pool, expired.id)
    assert restored_expired["status"] == "active"
    assert restored_expired["expires_at"] is None


# ---------------------------------------------------------------------------
# Slice 2: purge and index reconciliation
# ---------------------------------------------------------------------------


class _DeleteRecordingIndex:
    def __init__(self, ids: list[str] | None = None):
        self.ids = ids or []
        self.deleted: list[tuple[str, str]] = []
        self.embedding_provider = None

    async def delete(self, aggregate: str, aggregate_id: str) -> None:
        self.deleted.append((aggregate, aggregate_id))

    async def list_memory_ids(self) -> list[str]:
        return list(self.ids)


@pytest.mark.asyncio
async def test_purge_removes_row_enqueues_delete_and_worker_removes_document(
    trip_pool,
):
    store = MemoryStore(trip_pool)
    item = await store.create(
        "purge-owner", category="diet", value={"restriction": "海鲜"},
        source="user_explicit", status="archived",
    )
    await store.purge("purge-owner", item.id)
    with pytest.raises(NotFound):
        await store.get("purge-owner", item.id)
    rows = await _sql(
        trip_pool,
        "SELECT aggregate,aggregate_id,op FROM outbox WHERE aggregate='memory_items' "
        "AND aggregate_id=%s ORDER BY id DESC LIMIT 1",
        (item.id,),
    )
    assert rows == [{"aggregate": "memory_items", "aggregate_id": item.id, "op": "delete"}]

    fake_index = _DeleteRecordingIndex()
    worker = OutboxWorker(trip_pool, fake_index)
    await worker.wait_until_idle()
    assert ("memory_items", item.id) in fake_index.deleted
    # A second run is a clean no-op for this outbox row.
    assert await worker.process_once() == 0


@pytest.mark.asyncio
async def test_purge_requires_owner_and_purge_archived_only_empties_archived(
    trip_pool,
):
    store = MemoryStore(trip_pool)
    item = await store.create(
        "purge-a", category="home", value={"description": "上海"},
        source="user_explicit", status="archived",
    )
    with pytest.raises(NotFound):
        await store.purge("purge-b", item.id)
    assert (await store.get("purge-a", item.id)).status == "archived"

    active = await store.create(
        "purge-a", category="home", value={"description": "杭州"},
        source="user_explicit", status="active",
    )
    assert await store.purge_archived("purge-a") == 1
    assert await store.list_items("purge-a") == [active]


@pytest.mark.asyncio
async def test_memory_api_restore_purge_and_owner_check(trip_pool):
    previous = getattr(app.state, "trip_pool", None)
    app.state.trip_pool = trip_pool
    store = MemoryStore(trip_pool)
    archived = await store.create(
        "memory-api-owner", category="diet", value={"restriction": "海鲜"},
        source="user_explicit", status="archived",
        evidence={"forgotten": {"reason": "inactive", "at": "2026-12-01"}},
    )
    active = await store.create(
        "memory-api-owner", category="home", value={"description": "上海"},
        source="user_explicit", status="active",
    )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            headers = {**HEADERS, "X-User-Id": "memory-api-owner"}
            restored = await client.patch(
                f"/api/memory/{archived.id}", headers=headers,
                json={"status": "active", "expected_version": archived.version},
            )
            assert restored.status_code == 200, restored.text
            assert restored.json()["status"] == "active"
            restored_row = await store.get("memory-api-owner", archived.id)
            assert "forgotten" not in restored_row.evidence

            await store.archive("memory-api-owner", archived.id)
            forbidden = await client.delete(
                f"/api/memory/{archived.id}/purge",
                headers={**HEADERS, "X-User-Id": "someone-else"},
            )
            assert forbidden.status_code == 404
            assert (await store.get("memory-api-owner", archived.id)).status == "archived"

            purge_one = await client.delete(
                f"/api/memory/{archived.id}/purge", headers=headers,
            )
            assert purge_one.status_code == 200
            assert purge_one.json() == {"purged": True, "id": archived.id}
            with pytest.raises(NotFound):
                await store.get("memory-api-owner", archived.id)

            archived_two = await store.create(
                "memory-api-owner", category="diet", value={"restriction": "牛肉"},
                source="user_explicit", status="archived",
            )
            purge_all = await client.delete(
                "/api/memory/archived/purge", headers=headers,
            )
            assert purge_all.json() == {"purged": 1}
            with pytest.raises(NotFound):
                await store.get("memory-api-owner", archived_two.id)
            assert {item.id for item in await store.list_items("memory-api-owner")} == {active.id}
    finally:
        app.state.trip_pool = previous


@pytest.mark.asyncio
async def test_reconcile_memory_index_dry_run_then_deletes_only_missing_ids(
    trip_pool,
):
    store = MemoryStore(trip_pool)
    keep = await store.create(
        "reconcile-owner", category="diet", value={"restriction": "海鲜"},
        source="user_explicit", status="active",
    )
    fake = _DeleteRecordingIndex(["keep", "stale-1", "stale-2"])
    # Use the real id so only the two stale ids are missing from MySQL.
    fake.ids = [keep.id, "stale-1", "stale-2"]
    dry = await reconcile_memory_index(trip_pool, fake, dry_run=True)
    assert dry["checked"] == 3
    assert dry["stale"] == 2
    assert dry["deleted"] == 0
    assert fake.deleted == []
    real = await reconcile_memory_index(trip_pool, fake, dry_run=False)
    assert real["stale"] == 2 and real["deleted"] == 2
    assert fake.deleted == [
        ("memory_items", "stale-1"), ("memory_items", "stale-2"),
    ]


@pytest.mark.asyncio
async def test_reconcile_real_es_test_prefix_dry_run_and_delete(trip_pool):
    pytest.importorskip("elasticsearch")
    from src.memory.search import ElasticSearchIndex

    name = "tripflow_test_memory_reconcile_items"
    index = ElasticSearchIndex(names={"memory_items": name}, embedding_provider=None)
    store = MemoryStore(trip_pool)
    keep = await store.create(
        "reconcile-real-owner", category="diet",
        value={"restriction": "海鲜"}, source="user_explicit", status="active",
    )
    try:
        try:
            if await index.es.indices.exists(index=name):
                await index.es.indices.delete(index=name)
            await index.ensure_indices()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"ES unavailable: {exc}")
        for memory_id in (keep.id, "stale-real-1", "stale-real-2"):
            await index.es.index(
                index=name, id=memory_id,
                document={"memory_id": memory_id, "user_id": "reconcile-real-owner"},
                refresh=True,
            )
        dry = await reconcile_memory_index(trip_pool, index, dry_run=True)
        assert dry["checked"] == 3
        assert dry["stale"] == 2
        assert dry["deleted"] == 0
        still = await index.es.search(
            index=name, query={"ids": {"values": ["stale-real-1", "stale-real-2"]}},
        )
        assert len(still["hits"]["hits"]) == 2
        real = await reconcile_memory_index(trip_pool, index, dry_run=False)
        assert real["deleted"] == 2
        remaining = await index.list_memory_ids()
        assert remaining == [keep.id]
    finally:
        try:
            if await index.es.indices.exists(index=name):
                await index.es.indices.delete(index=name)
        except Exception:  # noqa: BLE001
            pass
        await index.close()


# ---------------------------------------------------------------------------
# Slice 3: per-category digest
# ---------------------------------------------------------------------------


def _memory_item(category: str, value: Any, *, item_id: str,
                 updated_at: str) -> MemoryItem:
    return MemoryItem(
        id=item_id, user_id="u", scope="global", category=category,
        value=value, source="user_explicit", status="active",
        updated_at=updated_at,
    )


def test_digest_renders_one_line_above_five_and_keeps_polarity_and_unknown_lines():
    values = ["海鲜", "辣", "花生", "牛肉", "羊肉", "坚果"]
    items = [
        _memory_item(
            "diet", {"restriction": value}, item_id=f"d{i}",
            updated_at=f"2026-12-{10 + i:02d} 10:00:00",
        )
        for i, value in enumerate(values)
    ]
    text, tokens = render_memory_context(items)
    lines = text.splitlines()
    assert len(lines) == 1
    assert lines[0] == "- [diet] 不吃 坚果；不吃 羊肉；不吃 牛肉；不吃 花生；不吃 辣；不吃 海鲜"
    from src.agent.transcript import estimate_tokens

    assert tokens == estimate_tokens(text)

    small = items[:2] + [
        _memory_item("interest", {"description": "早起", "polarity": "negative"},
                     item_id="i1", updated_at="2026-12-12 10:00:00"),
        _memory_item("interest", {"name": "寺庙"},
                     item_id="i2", updated_at="2026-12-11 10:00:00"),
    ]
    rendered, _ = render_memory_context(small)
    assert "- [diet] 不吃辣" in rendered
    assert "- [interest] 不喜欢 早起" in rendered
    assert "- [interest] " in rendered  # unknown key keeps its own line
    assert "寺庙" in rendered


@pytest.mark.asyncio
async def test_digest_estimate_is_used_by_active_for_context_budget(trip_pool):
    store = MemoryStore(trip_pool)
    values = ["海鲜", "辣", "花生", "牛肉", "羊肉", "坚果", "奶", "蛋", "猪肉", "麸质"]
    items = []
    for value in values:
        items.append(await store.create(
            "digest-owner", category="diet", value={"restriction": value},
            source="user_explicit", status="active", scope="global",
        ))
    old_estimate = sum(
        __import__("src.agent.transcript", fromlist=["estimate_tokens"]).estimate_tokens(
            str(item.value)
        ) + 12
        for item in items
    )
    digest_text, digest_tokens = render_memory_context(items)
    assert digest_tokens < old_estimate
    assert digest_text.count("\n") == 0
    # A budget that only the digest fits returns all ten items.
    selected = await store.active_for_context(
        "digest-owner", trip_id=None, query="饮食", budget_tokens=digest_tokens,
    )
    assert len(selected) == 10
    too_small = await store.active_for_context(
        "digest-owner", trip_id=None, query="饮食", budget_tokens=digest_tokens - 1,
    )
    assert len(too_small) < 10


# ---------------------------------------------------------------------------
# Slice 4: exact merge and evidence shrink
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_exact_merge_prefers_explicit_oldest_merges_quotes_and_stays_idempotent(
    trip_pool,
):
    user_id = "merge-owner"
    store = MemoryStore(trip_pool)
    inferred_oldest = await store.create(
        user_id, category="diet", value={"restriction": "海鲜"},
        source="inferred", status="active", scope="global",
        evidence={"quotes": ["q0"], "quote": "q0"},
    )
    explicit_oldest = await store.create(
        user_id, category="diet", value={"restriction": "海鲜"},
        source="user_explicit", status="active", scope="global",
        evidence={"quotes": ["q1"], "quote": "q1"},
    )
    explicit_newer = await store.create(
        user_id, category="diet", value={"restriction": "海鲜"},
        source="user_explicit", status="active", scope="global",
        evidence={"quotes": ["q2", "q3", "q4", "q5"], "quote": "q2"},
    )
    now = utcnow()
    for item, days_ago in (
        (inferred_oldest, 30), (explicit_oldest, 20), (explicit_newer, 5),
    ):
        await _sql(
            trip_pool, "UPDATE memory_items SET updated_at=%s WHERE id=%s",
            (now - timedelta(days=days_ago), item.id),
        )

    # Trip-scoped duplicates only merge within the same trip_id.
    await _seed_trip(trip_pool, user_id, "merge-trip-a")
    await _seed_trip(trip_pool, user_id, "merge-trip-b")
    trip_a1 = await store.create(
        user_id, category="pace", value={"preference": "慢"},
        source="user_explicit", status="active", scope="trip", trip_id="merge-trip-a",
    )
    trip_a2 = await store.create(
        user_id, category="pace", value={"preference": "慢"},
        source="inferred", status="active", scope="trip", trip_id="merge-trip-a",
    )
    trip_b = await store.create(
        user_id, category="pace", value={"preference": "慢"},
        source="user_explicit", status="active", scope="trip", trip_id="merge-trip-b",
    )
    unknown1 = await store.create(
        user_id, category="interest", value={"name": "寺庙"},
        source="inferred", status="active", scope="global",
    )
    unknown2 = await store.create(
        user_id, category="interest", value={"name": "寺庙"},
        source="inferred", status="active", scope="global",
    )

    first = await run_maintenance(trip_pool, user_id=user_id, now=now)
    assert first["merged_groups"] == 2
    assert first["merged_items"] == 3
    active = {item.id: item for item in await store.list_items(user_id, status="active")}
    assert explicit_oldest.id in active
    assert inferred_oldest.id not in active
    assert explicit_newer.id not in active
    keeper = active[explicit_oldest.id]
    assert keeper.evidence["quotes"] == ["q2", "q3", "q4", "q5", "q0"]
    archived = {item.id: item for item in await store.list_items(user_id, status="archived")}
    assert archived[inferred_oldest.id].evidence["merged_into"] == explicit_oldest.id
    assert archived[explicit_newer.id].evidence["merged_into"] == explicit_oldest.id
    assert trip_a1.id in active and trip_a2.id not in active and trip_b.id in active
    assert archived[trip_a2.id].evidence["merged_into"] == trip_a1.id
    assert unknown1.id in active and unknown2.id in active
    second = await run_maintenance(trip_pool, user_id=user_id, now=now)
    assert second["merged_groups"] == second["merged_items"] == 0


@pytest.mark.asyncio
async def test_evidence_shrink_keeps_last_two_quotes_for_items_unchanged_60_days(
    trip_pool,
):
    user_id = "shrink-owner"
    store = MemoryStore(trip_pool)
    old = await store.create(
        user_id, category="diet", value={"restriction": "海鲜"},
        source="user_explicit", status="active", scope="global",
        evidence={"quotes": ["q1", "q2", "q3", "q4", "q5"], "quote": "q1"},
    )
    recent = await store.create(
        user_id, category="diet", value={"restriction": "辣"},
        source="user_explicit", status="active", scope="global",
        evidence={"quotes": ["r1", "r2", "r3"], "quote": "r1"},
    )
    now = utcnow()
    await _sql(
        trip_pool, "UPDATE memory_items SET updated_at=%s WHERE id=%s",
        (now - timedelta(days=61), old.id),
    )
    await _sql(
        trip_pool, "UPDATE memory_items SET updated_at=%s WHERE id=%s",
        (now - timedelta(days=59), recent.id),
    )
    result = await run_maintenance(trip_pool, user_id=user_id, now=now)
    assert result["shrunk"] == 1
    old_after = await store.get(user_id, old.id)
    assert old_after.evidence["quotes"] == ["q4", "q5"]
    assert old_after.evidence["quote"] == "q4"
    recent_after = await store.get(user_id, recent.id)
    assert recent_after.evidence["quotes"] == ["r1", "r2", "r3"]


@pytest.mark.asyncio
async def test_mark_trip_ended_sets_status_and_expiry(trip_pool):
    user_id = "trip-end-owner"
    await _seed_trip(
        trip_pool, user_id, "trip-mark",
        start_date=date.today(), end_date=date.today() + timedelta(days=3),
    )
    store = MemoryStore(trip_pool)
    item = await store.create(
        user_id, category="companion", value={"description": "家人"},
        source="user_explicit", status="active", scope="trip", trip_id="trip-mark",
    )
    service = TripService(TripStore(trip_pool))
    ended = await service.mark_trip_ended("trip-mark", user_id, 1)
    assert ended["status"] == "ended"
    assert ended["lifecycle_state"] == "ended"
    row = await _item_row(trip_pool, item.id)
    assert row["expires_at"] is not None
    assert row["expires_at"].date() == date.today() + timedelta(days=30)


@pytest.mark.asyncio
async def test_editing_active_item_scope_to_global_recomputes_expiry_to_null(
    trip_pool,
):
    user_id = "scope-expiry-owner"
    today = date.today()
    await _seed_trip(
        trip_pool, user_id, "scope-ended-trip",
        start_date=today - timedelta(days=50), end_date=today - timedelta(days=40),
    )
    store = MemoryStore(trip_pool)
    item = await store.create(
        user_id, category="interest", value={"description": "温泉"},
        source="user_explicit", status="active", scope="trip",
        trip_id="scope-ended-trip",
    )
    expired_soon = datetime.combine(today - timedelta(days=10), time.min)
    await _sql(
        trip_pool, "UPDATE memory_items SET expires_at=%s WHERE id=%s",
        (expired_soon, item.id),
    )
    previous = getattr(app.state, "trip_pool", None)
    app.state.trip_pool = trip_pool
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            response = await client.patch(
                f"/api/memory/{item.id}",
                headers={**HEADERS, "X-User-Id": user_id},
                json={"scope": "global", "expected_version": item.version},
            )
        assert response.status_code == 200, response.text
        assert response.json()["scope"] == "global"
        assert response.json()["expires_at"] is None
        row = await _item_row(trip_pool, item.id)
        assert row["expires_at"] is None
    finally:
        app.state.trip_pool = previous


@pytest.mark.asyncio
async def test_trip_endpoint_can_reactivate_and_restore_user_marked_memory(
    trip_pool,
):
    user_id = "reactivate-owner"
    today = date.today()
    await _seed_trip(
        trip_pool, user_id, "reactivate-trip",
        start_date=today + timedelta(days=1), end_date=today + timedelta(days=4),
    )
    store = MemoryStore(trip_pool)
    item = await store.create(
        user_id, category="companion", value={"description": "家人"},
        source="user_explicit", status="active", scope="trip",
        trip_id="reactivate-trip",
    )
    previous = getattr(app.state, "trip_pool", None)
    app.state.trip_pool = trip_pool
    headers = {**HEADERS, "X-User-Id": user_id}
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            ended = await client.post(
                "/api/trips/reactivate-trip/end?expected_version=1", headers=headers,
            )
            assert ended.status_code == 200, ended.text
            assert ended.json()["status"] == "ended"
            assert ended.json()["lifecycle_state"] == "ended"
            ended_row = await _item_row(trip_pool, item.id)
            assert ended_row["expires_at"] is not None

            # After the 30-day grace period the maintenance job archives it
            # with the user_marked reason.
            archived = await run_maintenance(
                trip_pool, user_id=user_id,
                now=utcnow() + timedelta(days=31),
            )
            assert archived["archived"] == 1
            archived_row = await _item_row(trip_pool, item.id)
            assert archived_row["status"] == "archived"
            assert archived_row["evidence"]["forgotten"]["reason"] == "user_marked"

            activated = await client.post(
                "/api/trips/reactivate-trip/activate?expected_version=2",
                headers=headers,
            )
            assert activated.status_code == 200, activated.text
            assert activated.json()["status"] == "active"
            assert activated.json()["lifecycle_state"] == "planning"

        restored = await run_maintenance(trip_pool, user_id=user_id)
        assert restored["restored"] == 1
        restored_row = await _item_row(trip_pool, item.id)
        assert restored_row["status"] == "active"
        assert restored_row["expires_at"] is None

        # trip_deleted stays non-restorable even though its trip is not active.
        deleted = await store.create(
            user_id, category="diet", value={"restriction": "海鲜"},
            source="user_explicit", status="archived", scope="global",
            evidence={"forgotten": {
                "reason": "trip_deleted", "at": "2026-12-01",
            }},
        )
        still = await run_maintenance(trip_pool, user_id=user_id)
        assert still["restored"] == 0
        assert (await _item_row(trip_pool, deleted.id))["status"] == "archived"
    finally:
        app.state.trip_pool = previous
