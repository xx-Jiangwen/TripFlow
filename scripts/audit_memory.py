#!/usr/bin/env python3
"""Audit and, only when explicitly requested, clean legacy preference rows.

The default mode is a read-only dry run.  ``--apply`` requires a new backup
path, locks the affected user rows, writes a private 0600 backup before any
UPDATE, and commits only conservative, deterministic noise decisions.
Uncertain or user-authored legacy rows are reported and never mutated.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import stat
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.memory.preferences import (  # noqa: E402
    GLOBAL_CATEGORIES,
    LONG_TERM_CATEGORIES,
    canonicalize_preference,
    human_value,
)
from src.memory.store import MemoryStore  # noqa: E402
from src.trips.db import close_pool, create_pool  # noqa: E402

BACKUP_FORMAT = "tripflow.memory-audit.v1"
MAX_BACKUP_BYTES = 50 * 1024 * 1024
COLUMNS = (
    "id", "user_id", "scope", "trip_id", "category", "value", "source",
    "status", "evidence", "updated_at", "expires_at", "version",
)
_TRIP_PARAMETER_KEYS = {
    "count", "rooms", "room_type", "roomType", "travelers", "people",
    "companions", "start_date", "end_date", "budget", "days",
}
_TRIP_PARAMETER_TEXT = re.compile(
    r"(?:同行\s*\d+\s*人|\b(?:count|rooms|room_type|travelers)\s*[:=]|"
    r"房型|房间数|预算|出发日期|结束日期)",
    re.IGNORECASE,
)
_LEGACY_TRIP_CATEGORIES = {"companion", "visited", "date", "trip_date"}


def _json_value(value: Any) -> Any:
    if isinstance(value, (str, bytes, bytearray)):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return value.decode("utf-8", "replace") if isinstance(value, bytes) else value
    return value


def _safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _raw_row(row: dict[str, Any]) -> dict[str, Any]:
    return {key: _safe(row.get(key)) for key in COLUMNS if key in row}


def _has_trip_parameter(value: Any) -> bool:
    if isinstance(value, dict):
        if _TRIP_PARAMETER_KEYS & set(value):
            return True
        return any(_has_trip_parameter(item) for item in value.values())
    if isinstance(value, list):
        return any(_has_trip_parameter(item) for item in value)
    return isinstance(value, str) and bool(_TRIP_PARAMETER_TEXT.search(value))


def analyze_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Pure audit over decoded or database rows."""
    decoded: list[dict[str, Any]] = []
    for original in rows:
        row = dict(original)
        row["value"] = _json_value(row.get("value"))
        row["evidence"] = _json_value(row.get("evidence")) or {}
        decoded.append(row)

    issues: dict[str, dict[str, Any]] = {}
    archive_safe: dict[str, bool] = {}

    def issue(row: dict[str, Any], code: str, *, safe: bool, detail: str) -> None:
        row_id = str(row["id"])
        item = issues.setdefault(row_id, {
            "id": row_id,
            "user_id": str(row["user_id"]),
            "scope": row.get("scope"),
            "trip_id": row.get("trip_id"),
            "category": row.get("category"),
            "value": row.get("value"),
            "status": row.get("status"),
            "source": row.get("source"),
            "reasons": [],
            "safe_to_archive": False,
            "details": [],
        })
        if code not in item["reasons"]:
            item["reasons"].append(code)
            item["details"].append(detail)
        # Archive eligibility is sticky and conservative: one review-only
        # reason must veto every archive-style reason on the same row.
        is_safe = archive_safe.get(row_id, True) and bool(safe)
        archive_safe[row_id] = is_safe
        item["safe_to_archive"] = is_safe

    canonical_groups: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for row in decoded:
        status = str(row.get("status") or "")
        if status == "archived":
            continue
        category = str(row.get("category") or "")
        inferred = str(row.get("source") or "") == "inferred"
        value = row.get("value")

        trip_parameter = _has_trip_parameter(value)
        if category in _LEGACY_TRIP_CATEGORIES:
            issue(
                row, "trip_parameter_category",
                safe=category == "companion" or inferred or status == "proposed",
                detail="同行/日期等本次行程参数不属于长期偏好",
            )
        elif category not in LONG_TERM_CATEGORIES:
            issue(
                row, "unknown_category",
                safe=inferred or status == "proposed",
                detail="类别不在长期偏好白名单中，需人工确认",
            )
        if trip_parameter and category not in _LEGACY_TRIP_CATEGORIES:
            issue(
                row, "trip_parameter_value",
                safe=inferred or status == "proposed",
                detail="值包含人数、房型、预算或日期等行程参数",
            )

        canonical = None
        if category in LONG_TERM_CATEGORIES:
            try:
                canonical = canonicalize_preference(category, value)[0]
            except (TypeError, ValueError):
                raw_text = isinstance(value, str)
                issue(
                    row,
                    "raw_un_normalized_value" if raw_text else "invalid_value",
                    safe=inferred or status == "proposed",
                    detail=(
                        "推断/待确认行使用未规范化旧值"
                        if inferred or status == "proposed"
                        else "有效用户偏好使用旧值格式，保留原记录供人工确认"
                    ),
                )
            else:
                canonical_groups[(
                    row.get("user_id"), category, row.get("scope"),
                    row.get("trip_id") if row.get("scope") == "trip" else None,
                    canonical.key,
                )].append(row)

        if (
            row.get("scope") == "trip"
            and category in GLOBAL_CATEGORIES
        ):
            issue(
                row, "trip_scope_noise",
                safe=inferred or status == "proposed",
                detail="全局类别被存成行程作用域；有效用户陈述仅报告",
            )
        if row.get("scope") == "trip" and not row.get("trip_id"):
            issue(
                row, "trip_scope_without_trip",
                safe=False,
                detail="行程作用域缺少 trip_id，无法安全归属",
            )

    for group in canonical_groups.values():
        proposed = [row for row in group if row.get("status") == "proposed"]
        if len(proposed) < 2:
            continue
        ordered = sorted(
            proposed,
            key=lambda row: (
                str(row.get("updated_at") or ""),
                str(row.get("id") or ""),
            ),
        )
        keeper = ordered[0]
        for duplicate in ordered[1:]:
            issue(
                duplicate, "duplicate_proposed", safe=True,
                detail=f"重复的待确认建议，保留 {keeper['id']}",
            )

    issue_list = sorted(
        issues.values(),
        key=lambda item: (
            item["safe_to_archive"], item["user_id"], item["category"], item["id"],
        ),
    )
    reason_counts: dict[str, int] = defaultdict(int)
    for item in issue_list:
        for reason in item["reasons"]:
            reason_counts[reason] += 1
    return {
        "format": BACKUP_FORMAT,
        "dry_run": True,
        "summary": {
            "scanned": len(decoded),
            "issues": len(issue_list),
            "safe_to_archive": sum(
                1 for item in issue_list if item["safe_to_archive"]
            ),
            "needs_review": sum(
                1 for item in issue_list if not item["safe_to_archive"]
            ),
            "reasons": dict(sorted(reason_counts.items())),
        },
        "issues": issue_list,
    }


def readable_report(audit: dict[str, Any]) -> str:
    summary = audit["summary"]
    lines = [
        (
            f"偏好审计（dry-run={audit.get('dry_run', True)}）：扫描 "
            f"{summary['scanned']} 条，问题 {summary['issues']} 条，"
            f"可安全归档 {summary['safe_to_archive']} 条，"
            f"仅报告 {summary['needs_review']} 条。"
        ),
    ]
    for item in audit["issues"]:
        action = "可归档" if item["safe_to_archive"] else "仅报告"
        shown = human_value(str(item.get("category")), item.get("value"))
        lines.append(
            f"- [{action}] {item['user_id']} / {item['id']} / "
            f"{item['category']}: {shown}；"
            f"{'、'.join(item['reasons'])}"
        )
    if audit.get("archived_ids"):
        lines.append(
            f"本次已归档 {len(audit['archived_ids'])} 条；备份：{audit['backup']}"
        )
    return "\n".join(lines)


def _select_sql(lock: bool = False) -> str:
    sql = (
        "SELECT " + ", ".join(COLUMNS) + " FROM memory_items "
        "WHERE status IN ('active','proposed')"
    )
    sql += " ORDER BY updated_at, id"
    return sql + (" FOR UPDATE" if lock else "")


async def dry_run(pool: Any, *, user_id: str | None = None) -> dict[str, Any]:
    sql = _select_sql()
    args: tuple[Any, ...] = ()
    if user_id:
        sql = sql.replace(" WHERE ", " WHERE user_id=%s AND ", 1)
        args = (user_id,)
    async with pool.acquire() as conn:
        try:
            async with conn.cursor() as cur:
                await cur.execute(sql, args)
                rows = [dict(row) for row in await cur.fetchall()]
        finally:
            # A SELECT starts a transaction on an autocommit=False pool.  The
            # dry run must release its read snapshot without writing anything.
            await conn.rollback()
    audit = analyze_rows(rows)
    audit["dry_run"] = True
    audit["report"] = readable_report(audit)
    return audit


def _write_private_backup(path: Path, payload: dict[str, Any]) -> None:
    encoded = (
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    ).encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        view = memoryview(encoded)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)


async def apply_cleanup(
    pool: Any, *, backup: Path, user_id: str | None = None,
) -> dict[str, Any]:
    """Lock, classify, back up, archive and enqueue in one transaction."""
    sql = _select_sql(lock=True)
    args: tuple[Any, ...] = ()
    if user_id:
        sql = sql.replace(" WHERE ", " WHERE user_id=%s AND ", 1)
        args = (user_id,)
    async with pool.acquire() as conn:
        try:
            async with conn.cursor() as cur:
                await cur.execute(sql, args)
                rows = [dict(row) for row in await cur.fetchall()]
                audit = analyze_rows(rows)
                affected_ids = [
                    item["id"] for item in audit["issues"]
                    if item["safe_to_archive"]
                ]
                affected = [row for row in rows if str(row["id"]) in set(affected_ids)]
                # The backup is complete and fsynced before the first UPDATE.
                _write_private_backup(backup, {
                    "format": BACKUP_FORMAT,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "reason": "memory_preference_audit_cleanup",
                    "rows": [_raw_row(row) for row in affected],
                })
                for row in affected:
                    evidence = _json_value(row.get("evidence")) or {}
                    if not isinstance(evidence, dict):
                        evidence = {}
                    evidence["forgotten"] = {
                        "reason": "audit_memory_cleanup",
                        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    }
                    await cur.execute(
                        "UPDATE memory_items SET status='archived', evidence=%s, "
                        "version=version+1, updated_at=CURRENT_TIMESTAMP(3) "
                        "WHERE id=%s AND user_id=%s "
                        "AND status IN ('active','proposed')",
                        (
                            json.dumps(evidence, ensure_ascii=False, sort_keys=True),
                            row["id"], row["user_id"],
                        ),
                    )
                    if cur.rowcount != 1:
                        raise RuntimeError("受审计记忆在清理事务中被并发修改")
                    await MemoryStore.enqueue(
                        cur, "memory_items", str(row["id"]), "upsert",
                        {"reason": "audit_memory_cleanup"},
                    )
            await conn.commit()
        except BaseException:
            await conn.rollback()
            raise
    audit["dry_run"] = False
    audit["archived_ids"] = affected_ids
    audit["backup"] = str(backup)
    audit["backup_mode"] = oct(stat.S_IMODE(backup.stat().st_mode))
    audit["report"] = readable_report(audit)
    return audit


def _read_backup(path: Path) -> dict[str, Any]:
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BACKUP_BYTES:
            raise ValueError("备份不是大小受限的普通文件")
        raw = os.read(fd, MAX_BACKUP_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > MAX_BACKUP_BYTES:
        raise ValueError("备份文件过大")
    payload = json.loads(raw.decode("utf-8"))
    if payload.get("format") != BACKUP_FORMAT or not isinstance(payload.get("rows"), list):
        raise ValueError("不是受支持的偏好审计备份")
    return payload


async def restore_backup(pool: Any, *, backup: Path) -> dict[str, Any]:
    """Restore full affected rows only if they still carry this cleanup marker."""
    payload = _read_backup(backup)
    rows = payload["rows"]
    ids: list[str] = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("id") or not row.get("user_id"):
            raise ValueError("备份行缺少 id/user_id")
        ids.append(str(row["id"]))
    if len(ids) != len(set(ids)):
        raise ValueError("备份包含重复记忆 id")
    restored: list[str] = []
    async with pool.acquire() as conn:
        try:
            async with conn.cursor() as cur:
                for row in rows:
                    await cur.execute(
                        "SELECT evidence, status FROM memory_items "
                        "WHERE id=%s AND user_id=%s FOR UPDATE",
                        (row["id"], row["user_id"]),
                    )
                    current = await cur.fetchone()
                    if current is None:
                        raise RuntimeError(f"待恢复记忆不存在：{row['id']}")
                    evidence = _json_value(current.get("evidence")) or {}
                    forgotten = (
                        evidence.get("forgotten") if isinstance(evidence, dict) else {}
                    ) or {}
                    if (
                        current.get("status") != "archived"
                        or forgotten.get("reason") != "audit_memory_cleanup"
                    ):
                        raise RuntimeError(f"记忆在清理后已变化，拒绝覆盖：{row['id']}")
                    await cur.execute(
                        "UPDATE memory_items SET scope=%s, trip_id=%s, category=%s, "
                        "value=%s, source=%s, status=%s, evidence=%s, updated_at=%s, "
                        "expires_at=%s, version=%s WHERE id=%s AND user_id=%s",
                        (
                            row["scope"], row.get("trip_id"), row["category"],
                            row["value"] if isinstance(row["value"], str)
                            else json.dumps(row["value"], ensure_ascii=False),
                            row["source"], row["status"],
                            row["evidence"] if isinstance(row["evidence"], str)
                            else json.dumps(row["evidence"], ensure_ascii=False),
                            row.get("updated_at"), row.get("expires_at"),
                            int(row.get("version") or 1), row["id"], row["user_id"],
                        ),
                    )
                    await MemoryStore.enqueue(
                        cur, "memory_items", str(row["id"]), "upsert",
                        {"reason": "audit_memory_restore"},
                    )
                    restored.append(str(row["id"]))
            await conn.commit()
        except BaseException:
            await conn.rollback()
            raise
    return {
        "format": BACKUP_FORMAT,
        "restored": len(restored),
        "ids": restored,
        "backup": str(backup),
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="显式归档可确定噪声")
    mode.add_argument("--restore", type=Path, help="从备份恢复")
    parser.add_argument("--backup", type=Path, help="--apply 必须指定的新备份路径")
    parser.add_argument("--user", dest="user_id", help="只审计一个用户")
    return parser


async def main_async(args: argparse.Namespace) -> dict[str, Any]:
    if args.apply and args.backup is None:
        raise SystemExit("--apply 必须同时显式指定 --backup <path>")
    if args.backup is not None and not args.apply:
        raise SystemExit("--backup 只与 --apply 一起使用")
    pool = await create_pool()
    try:
        if args.restore is not None:
            return await restore_backup(pool, backup=args.restore)
        if args.apply:
            return await apply_cleanup(
                pool, backup=args.backup, user_id=args.user_id,
            )
        return await dry_run(pool, user_id=args.user_id)
    finally:
        await close_pool(pool)


def main() -> None:
    args = _parser().parse_args()
    result = asyncio.run(main_async(args))
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
