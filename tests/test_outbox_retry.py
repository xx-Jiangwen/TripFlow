"""Outbox outage recovery, dead-letter behavior, and visibility."""

from __future__ import annotations

import copy
import logging
import os
import subprocess
import sys
from typing import Any

import pytest
from elasticsearch import exceptions as es_errors

from src.observability.trace import aggregate_traces
from src.memory.outbox import outbox_stats
from src.memory.search import (
    ElasticSearchIndex,
    OutboxWorker,
    classify_outbox_failure,
)
from src.memory.store import MemoryStore
from scripts.metrics_report import format_report


class _FakeStatusError(Exception):
    def __init__(self, status_code: int):
        self.status_code = status_code
        super().__init__(f"status {status_code}")


class _FakeIndices:
    def __init__(self, es: "_OutageES"):
        self.es = es

    async def exists(self, *, index: str) -> bool:
        return index in self.es.data

    async def create(self, *, index: str, **_: Any) -> None:
        self.es.data.setdefault(index, {})

    async def delete(self, *, index: str) -> None:
        self.es.data.pop(index, None)

    async def refresh(self, *, index: str) -> None:
        return None


class _OutageES:
    """Fake Elasticsearch client with an outage switch and explicit ping."""

    def __init__(self, clock: Any):
        self.clock = clock
        self.available = True
        self.reject_ids: set[str] = set()
        self.data: dict[str, dict[str, dict[str, Any]]] = {}
        self.ping_times: list[float] = []
        self.indices = _FakeIndices(self)

    async def ping(self) -> bool:
        self.ping_times.append(self.clock())
        if not self.available:
            raise ConnectionError("index offline")
        return True

    async def index(
        self,
        *,
        index: str,
        id: str,
        document: dict[str, Any],
        refresh: bool = False,
    ) -> None:
        if not self.available:
            raise es_errors.ConnectionError("index offline")
        if id in self.reject_ids:
            raise _FakeStatusError(400)
        self.data.setdefault(index, {})[id] = copy.deepcopy(document)

    async def delete(self, *, index: str, id: str, refresh: bool = False) -> None:
        self.data.get(index, {}).pop(id, None)

    async def search(self, **_: Any) -> dict[str, Any]:
        return {"hits": {"hits": []}}


async def _create_memory(pool: Any, user_id: str, value: int) -> str:
    item = await MemoryStore(pool).create(
        user_id,
        category="pace",
        value={"preference": value},
        source="user_explicit",
        status="active",
        scope="global",
        evidence={"quote": "test"},
    )
    return item.id


async def _outbox_rows(pool: Any) -> dict[str, dict[str, Any]]:
    async with pool.acquire() as conn:
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT id, aggregate_id, processed_at, attempts, last_error "
                    "FROM outbox ORDER BY id",
                )
                rows = [dict(row) for row in await cur.fetchall()]
            await conn.commit()
        except BaseException:
            await conn.rollback()
            raise
    return {row["aggregate_id"]: row for row in rows}


def test_failure_classification_is_explicit_and_ambiguous_is_unavailable():
    assert classify_outbox_failure(_FakeStatusError(400)) == "rejected"
    assert classify_outbox_failure(_FakeStatusError(500)) == "unavailable"
    assert classify_outbox_failure(es_errors.ConnectionError("down")) == "unavailable"
    assert classify_outbox_failure(es_errors.ConnectionTimeout("slow")) == "unavailable"
    assert classify_outbox_failure(es_errors.SerializationError("bad document")) == "rejected"
    assert classify_outbox_failure(ValueError("unknown aggregate")) == "rejected"
    assert classify_outbox_failure(ConnectionError("offline")) == "unavailable"
    assert classify_outbox_failure(TimeoutError("timed out")) == "unavailable"
    assert classify_outbox_failure(RuntimeError("ambiguous")) == "unavailable"


@pytest.mark.asyncio
async def test_outage_for_200_ticks_recovers_every_row_without_burning_attempts(
    trip_pool,
):
    now = [0.0]
    fake = _OutageES(lambda: now[0])
    fake.available = False
    index = ElasticSearchIndex(fake)
    worker = OutboxWorker(
        trip_pool,
        index,
        batch_size=50,
        max_attempts=8,
        clock=lambda: now[0],
    )
    ids = [await _create_memory(trip_pool, "outage-user", 0)]

    for tick in range(200):
        if tick in {10, 50, 100, 150}:
            ids.append(await _create_memory(trip_pool, "outage-user", tick))
        await worker.process_once()
        now[0] += 0.4

    assert worker.healthy is False
    rows = await _outbox_rows(trip_pool)
    assert set(ids) <= set(rows)
    assert all(rows[item_id]["attempts"] == 0 for item_id in ids)
    assert all(rows[item_id]["processed_at"] is None for item_id in ids)
    assert "ConnectionError" in rows[ids[0]]["last_error"]
    assert not set(ids) & set(fake.data.get(index.names["memory_items"], {}))

    fake.available = True
    for _ in range(200):
        await worker.process_once()
        now[0] += 0.4
        if all(row["processed_at"] is not None for row in (await _outbox_rows(trip_pool)).values()):
            break

    assert worker.healthy is True
    rows = await _outbox_rows(trip_pool)
    indexed = fake.data.get(index.names["memory_items"], {})
    assert set(ids) <= set(indexed)
    assert all(rows[item_id]["processed_at"] is not None for item_id in ids)
    assert all(rows[item_id]["attempts"] == 1 for item_id in ids)
    assert all(rows[item_id]["last_error"] is None for item_id in ids)


@pytest.mark.asyncio
async def test_rejected_document_dies_after_max_attempts_while_others_flow(
    trip_pool, caplog,
):
    now = [0.0]
    fake = _OutageES(lambda: now[0])
    index = ElasticSearchIndex(fake)
    store = MemoryStore(trip_pool)
    bad = await store.create(
        "reject-user",
        category="pace",
        value={"preference": "bad"},
        source="user_explicit",
        status="active",
        scope="global",
        evidence={"quote": "bad"},
    )
    good = await store.create(
        "reject-user",
        category="pace",
        value={"preference": "good"},
        source="user_explicit",
        status="active",
        scope="global",
        evidence={"quote": "good"},
    )
    fake.reject_ids.add(bad.id)
    worker = OutboxWorker(
        trip_pool,
        index,
        max_attempts=3,
        batch_size=50,
        clock=lambda: now[0],
    )

    with caplog.at_level(logging.ERROR, logger="tripflow"):
        for _ in range(4):
            await worker.process_once()

    rows = await _outbox_rows(trip_pool)
    assert rows[bad.id]["attempts"] == 3
    assert rows[bad.id]["processed_at"] is None
    assert "FakeStatusError" in rows[bad.id]["last_error"]
    assert rows[good.id]["processed_at"] is not None
    indexed = fake.data.get(index.names["memory_items"], {})
    assert good.id in indexed and bad.id not in indexed
    assert worker.healthy is True
    errors = [
        record for record in caplog.records
        if "outbox dead rows detected" in record.getMessage()
    ]
    assert len(errors) == 1

    later = await _create_memory(trip_pool, "reject-user", 2)
    await worker.process_once()
    assert later in fake.data.get(index.names["memory_items"], {})


@pytest.mark.asyncio
async def test_breaker_backoff_is_capped_closes_on_recovery_and_warns_once(
    trip_pool, caplog,
):
    now = [10.0]
    fake = _OutageES(lambda: now[0])
    fake.available = False
    index = ElasticSearchIndex(fake)
    item_id = await _create_memory(trip_pool, "breaker-user", 1)
    worker = OutboxWorker(
        trip_pool,
        index,
        max_attempts=8,
        clock=lambda: now[0],
    )

    with caplog.at_level(logging.WARNING, logger="tripflow"):
        await worker.process_once()  # first index failure opens at t=10
        assert worker.healthy is False
        for timestamp in (
            10.5, 10.9, 11.0, 11.5, 12.0, 12.9, 13.0, 14.0, 16.9, 17.0,
            20.0, 24.9, 25.0, 30.0, 40.9, 41.0, 50.0, 70.9, 71.0,
            80.0, 100.9, 101.0, 110.0,
        ):
            now[0] = timestamp
            await worker.process_once()

        assert fake.ping_times == pytest.approx(
            [11.0, 13.0, 17.0, 25.0, 41.0, 71.0, 101.0],
        )
        assert all(
            later - earlier >= 1.0
            for earlier, later in zip(fake.ping_times, fake.ping_times[1:])
        )
        opened = [
            record for record in caplog.records
            if "circuit opened" in record.getMessage()
        ]
        assert len(opened) == 1

        fake.available = True
        now[0] = 130.9
        await worker.process_once()
        assert worker.healthy is False
        now[0] = 131.0  # recovery check is due
        await worker.process_once()

    assert worker.healthy is True
    assert worker.last_error is None
    assert fake.ping_times[-1] == 131.0
    closed = [
        record for record in caplog.records
        if "circuit closed" in record.getMessage()
    ]
    assert len(closed) == 1
    assert item_id in fake.data.get(index.names["memory_items"], {})


@pytest.mark.asyncio
async def test_metrics_report_prints_outbox_section_from_seeded_rows(
    trip_pool, trip_dsn,
):
    async with trip_pool.acquire() as conn:
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "INSERT INTO outbox "
                    "(aggregate, aggregate_id, op, payload, created_at, attempts) VALUES "
                    "('memory_items', 'pending-row', 'upsert', '{}', "
                    " CURRENT_TIMESTAMP(3) - INTERVAL 20 SECOND, 0), "
                    "('memory_items', 'dead-row', 'upsert', '{}', "
                    " CURRENT_TIMESTAMP(3) - INTERVAL 40 SECOND, 8), "
                    "('memory_items', 'done-row', 'upsert', '{}', "
                    " CURRENT_TIMESTAMP(3) - INTERVAL 60 SECOND, 1)",
                )
                await cur.execute(
                    "UPDATE outbox SET processed_at=CURRENT_TIMESTAMP(3) "
                    "WHERE aggregate_id='done-row'",
                )
            await conn.commit()
        except BaseException:
            await conn.rollback()
            raise

    stats = await outbox_stats(trip_pool, max_attempts=8)
    assert stats["pending"] == 1
    assert stats["dead"] == 1
    assert 15.0 <= stats["oldest_pending_age_s"] <= 60.0

    report = format_report(
        aggregate_traces([]), days=7, user=None, outbox=stats,
    )
    assert "Outbox:" in report
    assert "  pending: 1" in report
    assert "  dead: 1" in report
    assert "  oldest_pending_age_s: " in report

    env = {**os.environ, "TRIPFLOW_MYSQL_DSN": trip_dsn}
    completed = subprocess.run(
        [sys.executable, "scripts/metrics_report.py", "--days", "365"],
        cwd=os.getcwd(),
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert "Outbox:" in completed.stdout
    assert "  pending: 1" in completed.stdout
    assert "  dead: 1" in completed.stdout
    assert "  oldest_pending_age_s: " in completed.stdout
