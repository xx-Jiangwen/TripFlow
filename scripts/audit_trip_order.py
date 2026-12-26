#!/usr/bin/env python3
"""Audit saved itinerary order; optionally backfill canonical sort_order.

Default mode is strictly read-only. ``--apply`` locks affected days, writes a
JSON backup before updating, and changes only ``sort_order``. It never moves
items across days or changes titles, times, notes, or arrival-day content.

Usage:
    python scripts/audit_trip_order.py > order-audit.json
    python scripts/audit_trip_order.py --apply --backup order-backup.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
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


def _arrival_seconds(row: dict[str, Any]) -> int | None:
    start = time_seconds(row.get("start_time"))
    end = time_seconds(row.get("end_time"))
    if end is None:
        duration = row.get("duration_min")
        if (
            start is not None
            and isinstance(duration, (int, float))
            and not isinstance(duration, bool)
            and duration > 0
        ):
            end = start + int(round(duration * 60))
    elif start is not None and end <= start:
        end += 86_400
    return end


def _arrival_conflicts(
    *,
    trip_id: str,
    trip_title: str,
    day_id: str,
    day_index: int | None,
    day_date: Any,
    rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    conflicts: list[dict[str, Any]] = []
    flights = [row for row in rows if _looks_like_confirmed_flight(row)]
    for flight in flights:
        arrival = _arrival_seconds(flight)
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
        if early:
            conflicts.append({
                "trip_id": trip_id,
                "trip_title": trip_title,
                "day_id": day_id,
                "day_index": day_index,
                "day_date": _json_safe(day_date),
                "transport_item_id": flight["item_id"],
                "transport_title": flight.get("title"),
                "arrival_time": (
                    _json_safe(flight.get("end_time")) if arrival is not None else None
                ),
                "reason": (
                    "到达时间未知，同日定时活动需人工确认"
                    if arrival is None
                    else "同日定时活动早于可能的到达时间，需人工确认"
                ),
                "early_items": early,
            })
    return conflicts


async def _load_raw_rows(pool: Any, trip_id: str | None = None) -> list[dict[str, Any]]:
    sql = (
        "SELECT i.*, d.day_index, d.day_date, d.notes AS day_notes, "
        "t.title AS trip_title "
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
        conflicts.extend(_arrival_conflicts(
            trip_id=row_trip_id,
            trip_title=str(first.get("trip_title") or ""),
            day_id=day_id,
            day_index=first.get("day_index"),
            day_date=first.get("day_date"),
            rows=rows,
        ))

    return {
        "mode": "dry-run",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "summary": {
            "days_scanned": len(grouped),
            "out_of_order_days": len(mismatched),
            "arrival_conflicts": len(conflicts),
        },
        "out_of_order_days": mismatched,
        "arrival_conflicts": conflicts,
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
                    backup_path.parent.mkdir(parents=True, exist_ok=True)
                    backup_path.write_text(
                        json.dumps({
                            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                            "purpose": "restore itinerary_items.sort_order before audit backfill",
                            "days": backups,
                        }, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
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


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--trip-id", help="只扫描指定行程；省略则扫描所有未归档行程",
    )
    parser.add_argument(
        "--apply", action="store_true",
        help="显式执行回填；默认仅只读预览",
    )
    parser.add_argument(
        "--backup", type=Path,
        help="--apply 时写入的备份 JSON 路径（默认 trip-order-backup.json）",
    )
    return parser


async def _main(args: argparse.Namespace) -> int:
    pool = await create_pool()
    try:
        audit = await build_audit(pool, trip_id=args.trip_id)
        if args.apply:
            backup = args.backup or Path("trip-order-backup.json")
            result = await apply_audit(pool, audit, backup_path=backup)
        else:
            result = audit
    finally:
        await close_pool(pool)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=_json_safe))
    return 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(_main(_parser().parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
