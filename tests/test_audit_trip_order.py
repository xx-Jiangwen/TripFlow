from __future__ import annotations

import json
import stat
from datetime import date, time

import pytest

from scripts.audit_trip_order import (
    apply_audit,
    build_audit,
    restore_order_backup,
)
from src.trips import schemas
from src.trips.service import TripService
from src.trips.store import TripStore


@pytest.mark.asyncio
async def test_order_audit_dry_run_apply_backup_and_idempotence(
    trip_pool, tmp_path, monkeypatch,
):
    monkeypatch.chdir(tmp_path)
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
        "possible_departure_days": 0,
    }
    mismatch = before["out_of_order_days"][0]
    assert [row["title"] for row in mismatch["current"]] == [
        "东航 MU6644 成都→北京", "天安门广场",
    ]
    assert [row["title"] for row in mismatch["canonical"]] == [
        "天安门广场", "东航 MU6644 成都→北京",
    ]
    assert before["arrival_conflicts"][0]["arrival_time"] is None
    assert before["arrival_conflicts"][0]["arrival_source"] == "unknown"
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
    backup.write_text("do-not-overwrite", encoding="utf-8")
    with pytest.raises(FileExistsError, match="拒绝覆盖"):
        await apply_audit(trip_pool, before, backup_path=backup)
    assert backup.read_text(encoding="utf-8") == "do-not-overwrite"
    backup.unlink()

    relative_backup = backup.relative_to(tmp_path)
    applied = await apply_audit(trip_pool, before, backup_path=relative_backup)
    assert (applied["applied_days"], applied["applied_items"]) == (1, 2)
    assert applied["backup_path"] == "order-backup.json"
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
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

    # Restore the private backup by relative path; replay is idempotent.
    restored = await restore_order_backup(trip_pool, relative_backup)
    assert (restored["restored_days"], restored["restored_items"]) == (1, 2)
    async with trip_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT item_id, sort_order FROM itinerary_items "
                "WHERE day_id=%s ORDER BY sort_order",
                (day["day_id"],),
            )
            restored_rows = await cur.fetchall()
        await conn.commit()
    assert [(row["item_id"], row["sort_order"]) for row in restored_rows] == [
        (flight["item_id"], 0), (morning["item_id"], 1),
    ]
    replayed = await restore_order_backup(trip_pool, relative_backup)
    assert replayed["restored_days"] == 0


@pytest.mark.asyncio
async def test_audit_distinguishes_departure_day_and_inferred_arrival(trip_pool):
    service = TripService(TripStore(trip_pool))
    user = "audit-conflict-labels"
    trip = await service.create_trip(
        user,
        schemas.TripCreate(title="北京旅行", destinations=["北京"]),
    )
    day = await service.create_day(
        trip["trip_id"], user, schemas.DayCreate(day_date=date(2027, 12, 23)),
    )
    await service.create_item(
        trip["trip_id"], user, day["day_id"],
        schemas.ItemCreate(
            title="上午散步", item_type="poi", start_time=time(8, 0),
        ),
    )
    await service.create_item(
        trip["trip_id"], user, day["day_id"],
        schemas.ItemCreate(
            title="返程航班 北京 18:00 → 成都 21:00",
            item_type="transport", start_time=time(18, 0),
            end_time=time(21, 0), notes="confirmed:flight",
        ),
    )
    await service.create_item(
        trip["trip_id"], user, day["day_id"],
        schemas.ItemCreate(
            title="伪航班 北京 19:00 → 成都 22:00",
            item_type="transport", start_time=time(19, 0),
            end_time=time(22, 0), notes="notconfirmed:flight",
        ),
    )
    departure_report = await build_audit(trip_pool, trip_id=trip["trip_id"])
    assert departure_report["summary"]["arrival_conflicts"] == 0
    assert departure_report["summary"]["possible_departure_days"] == 1
    possible = departure_report["possible_departure_days"][0]
    assert possible["reason"].startswith("可能为出发日")
    assert possible["arrival_source"] == "end_time"

    inbound_trip = await service.create_trip(
        user,
        schemas.TripCreate(title="去北京", destinations=["北京"]),
    )
    inbound_day = await service.create_day(
        inbound_trip["trip_id"], user,
        schemas.DayCreate(day_date=date(2027, 12, 21)),
    )
    await service.create_item(
        inbound_trip["trip_id"], user, inbound_day["day_id"],
        schemas.ItemCreate(
            title="去程航班 成都 12:00 → 北京 到达待定",
            item_type="transport", start_time=time(12, 0),
            duration_min=60, notes="confirmed:flight",
        ),
    )
    await service.create_item(
        inbound_trip["trip_id"], user, inbound_day["day_id"],
        schemas.ItemCreate(
            title="过早活动", item_type="poi", start_time=time(12, 30),
        ),
    )
    inferred_report = await build_audit(
        trip_pool, trip_id=inbound_trip["trip_id"],
    )
    conflict = inferred_report["arrival_conflicts"][0]
    assert conflict["arrival_source"] == "inferred_from_duration"
    assert conflict["arrival_time"] == "13:00"
    assert "推算" in conflict["reason"]


@pytest.mark.asyncio
async def test_audit_and_apply_preserve_manual_untimed_interleaving(
    trip_pool, tmp_path,
):
    service = TripService(TripStore(trip_pool))
    user = "audit-interleaving"
    trip = await service.create_trip(user, schemas.TripCreate(title="酒店穿插"))
    day = await service.create_day(
        trip["trip_id"], user, schemas.DayCreate(day_date=date(2027, 12, 21)),
    )
    morning = await service.create_item(
        trip["trip_id"], user, day["day_id"],
        schemas.ItemCreate(title="早项", start_time=time(8, 0)),
    )
    evening = await service.create_item(
        trip["trip_id"], user, day["day_id"],
        schemas.ItemCreate(title="晚项", start_time=time(18, 0)),
    )
    hotel = await service.create_item(
        trip["trip_id"], user, day["day_id"],
        schemas.ItemCreate(title="酒店", item_type="stay"),
    )
    await service.reorder_item(
        trip["trip_id"], user, hotel["item_id"],
        schemas.ItemReorder(
            direction="up", neighbor_item_id=evening["item_id"],
            expected_version=hotel["version"], neighbor_expected_version=1,
        ),
    )
    detail = await service.get_trip_detail(trip["trip_id"], user)
    assert [row["title"] for row in detail["items"]] == ["早项", "酒店", "晚项"]

    report = await build_audit(trip_pool, trip_id=trip["trip_id"])
    assert report["summary"]["out_of_order_days"] == 0, (
        "T,U,T 是用户手动插入的合法槽位模式，不能误报乱序"
    )
    result = await apply_audit(
        trip_pool, report, backup_path=tmp_path / "should-not-exist.json",
    )
    assert result["applied_days"] == 0
    assert not (tmp_path / "should-not-exist.json").exists()
    after = await service.get_trip_detail(trip["trip_id"], user)
    assert [row["title"] for row in after["items"]] == ["早项", "酒店", "晚项"]
    assert after["items"][0]["item_id"] == morning["item_id"]

    # If only the timed slots are out of order, backfill fixes them without
    # moving the valid middle U slot to the end.
    async with trip_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE itinerary_items SET sort_order=sort_order+100000 "
                "WHERE day_id=%s",
                (day["day_id"],),
            )
            await cur.execute(
                "UPDATE itinerary_items SET sort_order=0 WHERE item_id=%s",
                (evening["item_id"],),
            )
            await cur.execute(
                "UPDATE itinerary_items SET sort_order=1 WHERE item_id=%s",
                (hotel["item_id"],),
            )
            await cur.execute(
                "UPDATE itinerary_items SET sort_order=2 WHERE item_id=%s",
                (morning["item_id"],),
            )
        await conn.commit()
    dirty = await build_audit(trip_pool, trip_id=trip["trip_id"])
    assert dirty["summary"]["out_of_order_days"] == 1
    assert [row["title"] for row in dirty["out_of_order_days"][0]["canonical"]] == [
        "早项", "酒店", "晚项",
    ]
    repaired = await apply_audit(
        trip_pool, dirty, backup_path=tmp_path / "interleaved-backup.json",
    )
    assert repaired["applied_days"] == 1
    fixed = await service.get_trip_detail(trip["trip_id"], user)
    assert [row["title"] for row in fixed["items"]] == ["早项", "酒店", "晚项"]
    assert [row["sort_order"] for row in fixed["items"]] == [0, 1, 2]
