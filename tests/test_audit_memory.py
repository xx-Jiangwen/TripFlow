"""Preference-data audit script: dry run, conservative cleanup and restore."""

from __future__ import annotations

import json
import stat

import pytest

from scripts.audit_memory import (
    apply_cleanup,
    dry_run,
    restore_backup,
)
from src.memory.store import MemoryStore


async def _seed(pool) -> dict[str, str]:
    store = MemoryStore(pool)
    user = "audit-owner"
    valid = await store.create(
        user, category="diet", value={"restriction": "海鲜"},
        source="user_explicit", status="active", scope="global",
    )
    companion = await store.create(
        user, category="companion", value={"description": "老人"},
        source="user_explicit", status="active", scope="trip",
    )
    raw_inferred = await store.create(
        user, category="diet", value="海鲜",
        source="inferred", status="proposed", scope="global",
    )
    raw_explicit = await store.create(
        user, category="pace", value="慢一点",
        source="user_explicit", status="active", scope="trip",
    )
    duplicate_a = await store.create(
        user, category="interest", value={"description": "博物馆"},
        source="inferred", status="proposed", scope="trip",
    )
    duplicate_b = await store.create(
        user, category="interest", value={"description": "博物馆"},
        source="inferred", status="proposed", scope="trip",
    )
    scoped_home = await store.create(
        user, category="home", value={"description": "上海"},
        source="user_explicit", status="active", scope="trip", trip_id="trip-1",
    )
    return {
        "valid": valid.id,
        "companion": companion.id,
        "raw_inferred": raw_inferred.id,
        "raw_explicit": raw_explicit.id,
        "duplicate_a": duplicate_a.id,
        "duplicate_b": duplicate_b.id,
        "scoped_home": scoped_home.id,
    }


@pytest.mark.asyncio
async def test_dry_run_reports_only_and_never_writes(trip_pool):
    ids = await _seed(trip_pool)
    store = MemoryStore(trip_pool)
    before = {item.id: item.model_dump() for item in await store.list_items("audit-owner")}
    result = await dry_run(trip_pool, user_id="audit-owner")
    by_id = {item["id"]: item for item in result["issues"]}

    assert result["dry_run"] is True
    assert ids["valid"] not in by_id
    assert "trip_parameter_category" in by_id[ids["companion"]]["reasons"]
    assert by_id[ids["companion"]]["safe_to_archive"] is True
    assert "raw_un_normalized_value" in by_id[ids["raw_inferred"]]["reasons"]
    assert by_id[ids["raw_inferred"]]["safe_to_archive"] is True
    assert by_id[ids["raw_explicit"]]["safe_to_archive"] is False
    duplicate_ids = {ids["duplicate_a"], ids["duplicate_b"]}
    duplicates = [
        by_id[item_id] for item_id in duplicate_ids
        if "duplicate_proposed" in by_id[item_id]["reasons"]
    ]
    assert len(duplicates) == 1
    assert "duplicate_proposed" in duplicates[0]["reasons"]
    assert duplicates[0]["safe_to_archive"] is True
    assert by_id[ids["scoped_home"]]["safe_to_archive"] is False
    assert "trip_scope_noise" in by_id[ids["scoped_home"]]["reasons"]
    assert "可归档" in result["report"] and "仅报告" in result["report"]
    after = {item.id: item.model_dump() for item in await store.list_items("audit-owner")}
    assert after == before


@pytest.mark.asyncio
async def test_apply_is_private_backed_up_conservative_and_restorable(trip_pool, tmp_path):
    ids = await _seed(trip_pool)
    store = MemoryStore(trip_pool)
    before = {item.id: item.model_dump() for item in await store.list_items("audit-owner")}
    backup = tmp_path / "preference-audit-backup.json"
    result = await apply_cleanup(
        trip_pool, backup=backup, user_id="audit-owner",
    )

    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    payload = json.loads(backup.read_text())
    assert payload["format"] == "tripflow.memory-audit.v1"
    assert {row["id"] for row in payload["rows"]} == set(result["archived_ids"])
    assert ids["valid"] not in result["archived_ids"]
    assert ids["raw_explicit"] not in result["archived_ids"]
    assert ids["scoped_home"] not in result["archived_ids"]
    assert ids["companion"] in result["archived_ids"]
    assert ids["raw_inferred"] in result["archived_ids"]
    assert len({ids["duplicate_a"], ids["duplicate_b"]} & set(result["archived_ids"])) == 1
    active = {item.id for item in await store.list_items("audit-owner", status="active")}
    assert active == {ids["valid"], ids["raw_explicit"], ids["scoped_home"]}
    archived = {
        item.id for item in await store.list_items("audit-owner", status="archived")
    }
    assert archived == set(result["archived_ids"])

    restored = await restore_backup(trip_pool, backup=backup)
    assert restored["restored"] == len(result["archived_ids"])
    after = {item.id: item.model_dump() for item in await store.list_items("audit-owner")}
    assert after == before
