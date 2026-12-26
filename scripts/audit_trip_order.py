#!/usr/bin/env python3
"""Audit saved itinerary order; optionally backfill canonical sort_order.

Default mode is strictly read-only. ``--apply`` locks affected days, writes a
JSON backup before updating, and changes only ``sort_order``. It never moves
items across days or changes titles, times, notes, or arrival-day content.

Usage:
    python scripts/audit_trip_order.py > order-audit.json
    python scripts/audit_trip_order.py --apply --backup order-backup.json
    python scripts/audit_trip_order.py --restore order-backup.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.trips.db import close_pool, create_pool  # noqa: E402
from src.trips.ordering import canonical_rows, time_seconds  # noqa: E402
from src.trips.store import TripStore  # noqa: E402


def _json_safe(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", "replace")
    return str(value)


def _row_backup(row: dict[str, Any]) -> dict[str, Any]:
    return {key: _json_safe(value) for key, value in row.items()}


def _order_changed(rows: list[dict[str, Any]]) -> bool:
    canonical = canonical_rows(rows)
    return (
        [row["item_id"] for row in rows]
        != [row["item_id"] for row in canonical]
        or [row["sort_order"] for row in rows] != list(range(len(rows)))
    )


def _looks_like_confirmed_flight(row: dict[str, Any]) -> bool:
    source = str(row.get("notes") or "").lower()
    title = str(row.get("title") or "")
    return (
        "confirmed:flight" in source
        or (
            row.get("item_type") == "transport"
            and "→" in title
            and any(token in title.lower() for token in ("航班", "航空", "flight"))
        )
    )


def _arrival_seconds(row: dict[str, Any]) -> tuple[int | None, str]:
    start = time_seconds(row.get("start_time"))
    end = time_seconds(row.get("end_time"))
    if end is not None:
        if start is not None and end == start:
            return None, "invalid_equal_clock"
        if start is not None and end < start:
            end += 86_400
        return end, "end_time"
    duration = row.get("duration_min")
    if (
        start is not None
        and isinstance(duration, (int, float))
        and not isinstance(duration, bool)
        and duration > 0
    ):
        return start + int(round(duration * 60)), "inferred_from_duration"
    return None, "unknown"


def _clock_text(seconds: int | None) -> str | None:
    if seconds is None:
        return None
    return f"{(seconds // 3_600) % 24:02d}:{(seconds % 3_600) // 60:02d}"


def _destination_names(value: Any) -> list[str]:
    if isinstance(value, (str, bytes, bytearray)):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return []
    if not isinstance(value, list):
        return []
    return [
        str(city).strip().removesuffix("市")
        for city in value
        if isinstance(city, str) and str(city).strip()
    ]


def _likely_departure_day(
    flight: dict[str, Any], trip_destinations: list[str],
) -> bool:
    """Best-effort detection when the DB no longer stores ``day.city``."""
    title = str(flight.get("title") or "")
    before_arrow = title.split("→", 1)[0] if "→" in title else ""
    normalized = before_arrow.replace("市", "")
    return any(city in normalized for city in trip_destinations)


def _arrival_conflicts(
    *,
    trip_id: str,
    trip_title: str,
    day_id: str,
    day_index: int | None,
    day_date: Any,
    rows: list[dict[str, Any]],
    trip_destinations: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    conflicts: list[dict[str, Any]] = []
    possible_departures: list[dict[str, Any]] = []
    flights = [row for row in rows if _looks_like_confirmed_flight(row)]
    for flight in flights:
        arrival, arrival_source = _arrival_seconds(flight)
        early: list[dict[str, Any]] = []
        for row in rows:
            if row["item_id"] == flight["item_id"]:
                continue
            start = time_seconds(row.get("start_time"))
            if start is None or row.get("item_type") in {"stay"}:
                continue
            if _looks_like_confirmed_flight(row):
                continue
            if arrival is None or start < arrival:
                early.append({
                    "item_id": row["item_id"],
                    "title": row.get("title"),
                    "start_time": _json_safe(row.get("start_time")),
                })
        if not early:
            continue
        observation = {
            "trip_id": trip_id,
            "trip_title": trip_title,
            "day_id": day_id,
            "day_index": day_index,
            "day_date": _json_safe(day_date),
            "transport_item_id": flight["item_id"],
            "transport_title": flight.get("title"),
            "arrival_time": _clock_text(arrival),
            "arrival_day_offset": (
                arrival // 86_400 if arrival is not None else None
            ),
            "arrival_source": arrival_source,
            "early_items": early,
        }
        if _likely_departure_day(flight, trip_destinations):
            possible_departures.append({
                **observation,
                "reason": (
                    "可能为出发日：标题出发城市属于行程目的地，同日早活动"
                    "可能合理；数据库未保存日期城市，需人工确认"
                ),
            })
        elif arrival is None:
            conflicts.append({
                **observation,
                "reason": "到达时间未知，同日定时活动需人工确认",
            })
        elif arrival_source == "inferred_from_duration":
            conflicts.append({
                **observation,
                "reason": (
                    "到达时间由出发时间与时长推算，同日定时活动可能早于"
                    "到达，需人工确认"
                ),
            })
        else:
            conflicts.append({
                **observation,
                "reason": "同日定时活动早于到达时间，需人工确认",
            })
    return conflicts, possible_departures


async def _load_raw_rows(pool: Any, trip_id: str | None = None) -> list[dict[str, Any]]:
    sql = (
        "SELECT i.*, d.day_index, d.day_date, d.notes AS day_notes, "
        "t.title AS trip_title, t.destinations AS trip_destinations "
        "FROM itinerary_items i "
        "JOIN itinerary_days d ON d.day_id=i.day_id "
        "JOIN trips t ON t.trip_id=i.trip_id "
        "WHERE t.archived_at IS NULL "
    )
    args: list[Any] = []
    if trip_id:
        sql += "AND i.trip_id=%s "
        args.append(trip_id)
    sql += "ORDER BY i.trip_id, d.day_index, i.sort_order, i.item_id"
    async with pool.acquire() as conn:
        try:
            async with conn.cursor() as cur:
                await cur.execute(sql, tuple(args))
                return [dict(row) for row in await cur.fetchall()]
        finally:
            await conn.rollback()


async def build_audit(pool: Any, *, trip_id: str | None = None) -> dict[str, Any]:
    """Read raw persisted rows and return a JSON-serializable dry-run report."""
    raw = await _load_raw_rows(pool, trip_id=trip_id)
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in raw:
        grouped.setdefault((row["trip_id"], row["day_id"]), []).append(row)

    mismatched: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    possible_departures: list[dict[str, Any]] = []
    for (row_trip_id, day_id), rows in grouped.items():
        first = rows[0]
        if _order_changed(rows):
            canonical = canonical_rows(rows)
            mismatched.append({
                "trip_id": row_trip_id,
                "trip_title": first.get("trip_title"),
                "day_id": day_id,
                "day_index": first.get("day_index"),
                "day_date": _json_safe(first.get("day_date")),
                "current": [{
                    "item_id": row["item_id"],
                    "title": row.get("title"),
                    "start_time": _json_safe(row.get("start_time")),
                    "sort_order": row["sort_order"],
                } for row in rows],
                "canonical": [{
                    "item_id": row["item_id"],
                    "title": row.get("title"),
                    "start_time": _json_safe(row.get("start_time")),
                    "sort_order": position,
                } for position, row in enumerate(canonical)],
            })
        day_conflicts, day_departures = _arrival_conflicts(
            trip_id=row_trip_id,
            trip_title=str(first.get("trip_title") or ""),
            day_id=day_id,
            day_index=first.get("day_index"),
            day_date=first.get("day_date"),
            rows=rows,
            trip_destinations=_destination_names(first.get("trip_destinations")),
        )
        conflicts.extend(day_conflicts)
        possible_departures.extend(day_departures)

    return {
        "mode": "dry-run",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "summary": {
            "days_scanned": len(grouped),
            "out_of_order_days": len(mismatched),
            "arrival_conflicts": len(conflicts),
            "possible_departure_days": len(possible_departures),
        },
        "out_of_order_days": mismatched,
        "arrival_conflicts": conflicts,
        "possible_departure_days": possible_departures,
    }


async def apply_audit(
    pool: Any,
    audit: dict[str, Any],
    *,
    backup_path: Path,
) -> dict[str, Any]:
    """Apply a previously reviewed audit, backing up the locked original rows."""
    store = TripStore(pool)
    backups: list[dict[str, Any]] = []
    changed_days: list[dict[str, Any]] = []
    async with pool.acquire() as conn:
        try:
            async with conn.cursor() as cur:
                pending: list[
                    tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]
                ] = []
                for planned in audit.get("out_of_order_days", []):
                    rows = await store._lock_day_rows(
                        cur, planned["day_id"], planned["trip_id"],
                    )
                    if not rows or not _order_changed(rows):
                        continue
                    canonical = canonical_rows(rows)
                    backups.append({
                        "trip_id": planned["trip_id"],
                        "day_id": planned["day_id"],
                        "rows": [_row_backup(row) for row in rows],
                    })
                    pending.append((planned, rows, canonical))
                if pending:
                    # The recoverable snapshot must exist before the first
                    # UPDATE. If writing fails, the transaction is rolled back.
                    _write_exclusive_backup(backup_path, backups)
                for planned, rows, canonical in pending:
                    await store.renormalize_day_sort(
                        cur, planned["day_id"],
                        [row["item_id"] for row in canonical],
                    )
                    changed_days.append({
                        "trip_id": planned["trip_id"],
                        "day_id": planned["day_id"],
                        "items": len(rows),
                    })
            await conn.commit()
        except BaseException:
            await conn.rollback()
            raise

    backup_written = False
    if backups:
        backup_written = True
    return {
        "mode": "apply",
        "applied_days": len(changed_days),
        "applied_items": sum(item["items"] for item in changed_days),
        "changed_days": changed_days,
        "backup_path": str(backup_path) if backup_written else None,
    }


def _write_exclusive_backup(
    backup_path: Path, backups: list[dict[str, Any]],
) -> None:
    """Create a private backup; never replace an existing file."""
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(
            backup_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
    except FileExistsError:
        raise FileExistsError(
            f"备份路径已存在，拒绝覆盖：{backup_path}；请换一个路径"
        ) from None
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            json.dump({
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "purpose": "restore itinerary_items.sort_order before audit backfill",
                "days": backups,
            }, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    except BaseException:
        if fd >= 0:
            os.close(fd)
        try:
            backup_path.unlink()
        except FileNotFoundError:
            pass
        raise


_RESTORE_SHIFT = 2_000_000
_MYSQL_INT_UNSIGNED_MAX = 4_294_967_295


async def restore_order_backup(pool: Any, backup_path: Path) -> dict[str, Any]:
    """Validate and restore original ``sort_order`` values from an apply backup."""
    payload = json.loads(backup_path.read_text(encoding="utf-8"))
    days = payload.get("days") if isinstance(payload, dict) else None
    if not isinstance(days, list):
        raise ValueError("备份缺少 days 数组")

    store = TripStore(pool)
    restored_days: list[dict[str, Any]] = []
    seen_days: set[str] = set()
    async with pool.acquire() as conn:
        try:
            async with conn.cursor() as cur:
                for entry in days:
                    if not isinstance(entry, dict):
                        raise ValueError("备份 day 条目格式非法")
                    trip_id = str(entry.get("trip_id") or "")
                    day_id = str(entry.get("day_id") or "")
                    backup_rows = entry.get("rows")
                    if not trip_id or not day_id or not isinstance(backup_rows, list):
                        raise ValueError("备份缺少 trip_id/day_id/rows")
                    if day_id in seen_days:
                        raise ValueError(f"备份重复包含 day_id={day_id}")
                    seen_days.add(day_id)
                    desired: dict[str, int] = {}
                    for row in backup_rows:
                        if not isinstance(row, dict):
                            raise ValueError("备份 item 格式非法")
                        item_id = str(row.get("item_id") or "")
                        sort_order = row.get("sort_order")
                        if (
                            not item_id
                            or not isinstance(sort_order, int)
                            or isinstance(sort_order, bool)
                            or not 0 <= sort_order < _RESTORE_SHIFT
                        ):
                            raise ValueError(
                                "备份 item_id/sort_order 非法或超出现有恢复范围"
                            )
                        if item_id in desired:
                            raise ValueError(f"备份重复包含 item_id={item_id}")
                        desired[item_id] = sort_order
                    if len(set(desired.values())) != len(desired):
                        raise ValueError("备份中同一 day 的 sort_order 不唯一")

                    current_rows = await store._lock_day_rows(cur, day_id, trip_id)
                    if not current_rows:
                        raise ValueError(f"数据库已无 day_id={day_id}")
                    current = {
                        str(row["item_id"]): int(row["sort_order"])
                        for row in current_rows
                    }
                    if set(current) != set(desired):
                        raise ValueError(
                            f"day_id={day_id} 的 item 集合已变化，拒绝按旧备份覆盖"
                        )
                    if current == desired:
                        continue
                    if max(current.values()) + _RESTORE_SHIFT > _MYSQL_INT_UNSIGNED_MAX:
                        raise ValueError(f"day_id={day_id} 当前 sort_order 无法安全平移")
                    await cur.execute(
                        "UPDATE itinerary_items SET sort_order=sort_order+%s "
                        "WHERE day_id=%s AND trip_id=%s ORDER BY sort_order DESC",
                        (_RESTORE_SHIFT, day_id, trip_id),
                    )
                    for item_id, sort_order in desired.items():
                        await cur.execute(
                            "UPDATE itinerary_items SET sort_order=%s "
                            "WHERE item_id=%s AND day_id=%s AND trip_id=%s",
                            (sort_order, item_id, day_id, trip_id),
                        )
                    restored_days.append({
                        "trip_id": trip_id,
                        "day_id": day_id,
                        "items": len(desired),
                    })
            await conn.commit()
        except BaseException:
            await conn.rollback()
            raise
    return {
        "mode": "restore",
        "restored_days": len(restored_days),
        "restored_items": sum(day["items"] for day in restored_days),
        "changed_days": restored_days,
        "backup_path": str(backup_path),
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--trip-id", help="只扫描指定行程；省略则扫描所有未归档行程",
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--apply", action="store_true",
        help="显式执行回填；默认仅只读预览",
    )
    action.add_argument(
        "--restore", type=Path,
        help="从 --apply 生成的备份 JSON 恢复原 sort_order",
    )
    parser.add_argument(
        "--backup", type=Path,
        help="--apply 时写入的备份 JSON 路径（默认 trip-order-backup.json）",
    )
    return parser


async def _main(args: argparse.Namespace) -> int:
    pool = await create_pool()
    try:
        if args.restore is not None:
            result = await restore_order_backup(pool, args.restore)
        else:
            audit = await build_audit(pool, trip_id=args.trip_id)
        if args.apply and args.restore is None:
            backup = args.backup or Path("trip-order-backup.json")
            result = await apply_audit(pool, audit, backup_path=backup)
        elif args.restore is None:
            result = audit
    finally:
        await close_pool(pool)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=_json_safe))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.restore is not None and args.backup is not None:
        parser.error("--backup 只能与 --apply 一起使用")
    if args.restore is not None and args.trip_id:
        parser.error("--restore 按备份内容恢复，不能同时指定 --trip-id")
    return asyncio.run(_main(args))


if __name__ == "__main__":
    raise SystemExit(main())
