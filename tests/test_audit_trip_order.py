from __future__ import annotations

import json
from datetime import date, time

import pytest

from scripts.audit_trip_order import apply_audit, build_audit
from src.trips import schemas
from src.trips.service import TripService
from src.trips.store import TripStore


@pytest.mark.asyncio
async def test_order_audit_dry_run_apply_backup_and_idempotence(
    trip_pool, tmp_path,
):
    service = TripService(TripStore(trip_pool))
    user = "audit-order-user"
    trip = await service.create_trip(
        user, schemas.TripCreate(title="存量乱序"),
    )
    day = await service.create_day(
        trip["trip_id"], user,
        schemas.DayCreate(day_date=date(2027, 12, 21)),
    )
    flight = await service.create_item(
        trip["trip_id"], user, day["day_id"],
        schemas.ItemCreate(
            title="东航 MU6644 成都→北京",
            item_type="transport",
            start_time=time(11, 50),
            notes="confirmed:flight",
        ),
    )
    morning = await service.create_item(
        trip["trip_id"], user, day["day_id"],
        schemas.ItemCreate(
            title="天安门广场",
            item_type="poi",
            start_time=time(8, 0),
            end_time=time(9, 0),
            duration_min=60,
        ),
    )

    # Simulate the pre-fix persisted state: late flight has sort_order 0.
    async with trip_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE itinerary_items SET sort_order=sort_order+100000 WHERE day_id=%s",
                (day["day_id"],),
            )
            await cur.execute(
                "UPDATE itinerary_items SET sort_order=0 WHERE item_id=%s",
                (flight["item_id"],),
            )
            await cur.execute(
                "UPDATE itinerary_items SET sort_order=1 WHERE item_id=%s",
                (morning["item_id"],),
            )
        await conn.commit()

    before = await build_audit(trip_pool, trip_id=trip["trip_id"])
    assert before["summary"] == {
        "days_scanned": 1,
        "out_of_order_days": 1,
        "arrival_conflicts": 1,
    }
    mismatch = before["out_of_order_days"][0]
    assert [row["title"] for row in mismatch["current"]] == [
        "东航 MU6644 成都→北京", "天安门广场",
    ]
    assert [row["title"] for row in mismatch["canonical"]] == [
        "天安门广场", "东航 MU6644 成都→北京",
    ]
    assert before["arrival_conflicts"][0]["arrival_time"] is None
    assert before["arrival_conflicts"][0]["early_items"][0]["title"] == "天安门广场"

    async with trip_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT item_id, sort_order FROM itinerary_items "
                "WHERE day_id=%s ORDER BY sort_order",
                (day["day_id"],),
            )
            raw = await cur.fetchall()
        await conn.commit()
    assert [(row["item_id"], row["sort_order"]) for row in raw] == [
        (flight["item_id"], 0), (morning["item_id"], 1),
    ], "dry-run 必须完全只读"

    backup = tmp_path / "order-backup.json"
    applied = await apply_audit(trip_pool, before, backup_path=backup)
    assert (applied["applied_days"], applied["applied_items"]) == (1, 2)
    assert applied["backup_path"] == str(backup)
    snapshot = json.loads(backup.read_text(encoding="utf-8"))
    original = snapshot["days"][0]["rows"]
    assert [(row["item_id"], row["sort_order"]) for row in original] == [
        (flight["item_id"], 0), (morning["item_id"], 1),
    ]

    after = await build_audit(trip_pool, trip_id=trip["trip_id"])
    assert after["summary"]["out_of_order_days"] == 0
    assert after["summary"]["arrival_conflicts"] == 1, (
        "回填只调整顺序，到达时间未知的行程内容问题必须继续留给人工处理"
    )
    once_more = await apply_audit(
        trip_pool, after, backup_path=tmp_path / "unused.json",
    )
    assert once_more["applied_days"] == 0
    assert once_more["backup_path"] is None
    assert not (tmp_path / "unused.json").exists()

    async with trip_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT item_id, title, start_time, end_time, notes, sort_order "
                "FROM itinerary_items WHERE day_id=%s ORDER BY sort_order",
                (day["day_id"],),
            )
            rows = await cur.fetchall()
        await conn.commit()
    assert rows[0]["item_id"] == morning["item_id"]
    assert rows[1]["item_id"] == flight["item_id"]
    assert rows[0]["title"] == "天安门广场"
    assert rows[1]["notes"] == "confirmed:flight"
    assert str(rows[1]["start_time"]) == "11:50:00"
