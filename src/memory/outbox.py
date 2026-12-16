"""Read-only visibility into the MySQL-backed search outbox."""

from __future__ import annotations

from typing import Any


async def outbox_stats(pool: Any, *, max_attempts: int = 8) -> dict[str, Any]:
    """Return pending/dead counts and the oldest live pending row's age.

    Pending rows are still eligible for the worker; rows at or above
    ``max_attempts`` are counted separately as dead.
    """
    async with pool.acquire() as conn:
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT "
                    "COALESCE(SUM(CASE WHEN processed_at IS NULL AND attempts < %s "
                    "THEN 1 ELSE 0 END), 0) AS pending, "
                    "COALESCE(SUM(CASE WHEN processed_at IS NULL AND attempts >= %s "
                    "THEN 1 ELSE 0 END), 0) AS dead, "
                    "COALESCE(MAX(CASE WHEN processed_at IS NULL AND attempts < %s "
                    "THEN GREATEST(0, TIMESTAMPDIFF(MICROSECOND, created_at, "
                    "CURRENT_TIMESTAMP(6))) / 1000000.0 END), 0) "
                    "AS oldest_pending_age_s "
                    "FROM outbox",
                    (max_attempts, max_attempts, max_attempts),
                )
                row = await cur.fetchone()
            await conn.commit()
        except BaseException:
            await conn.rollback()
            raise
    row = row or {}
    return {
        "pending": int(row.get("pending") or 0),
        "dead": int(row.get("dead") or 0),
        "oldest_pending_age_s": round(float(row.get("oldest_pending_age_s") or 0.0), 3),
    }
