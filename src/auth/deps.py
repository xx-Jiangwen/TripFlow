"""Authentication and CSRF dependencies shared by HTTP routers."""

from __future__ import annotations

import hashlib
import os

from fastapi import Request

from src.errors import Forbidden, Unauthorized


async def get_principal(request: Request) -> str:
    """Return the authenticated principal, with an explicit dev-only override."""
    if os.getenv("TRIPFLOW_ENV", "").lower() == "dev":
        uid = (request.headers.get("X-User-Id") or "").strip()
        if uid:
            return uid
    token = request.cookies.get("tripflow_session")
    pool = getattr(request.app.state, "trip_pool", None)
    if not token or pool is None:
        raise Unauthorized("请先登录")
    digest = hashlib.sha256(token.encode()).hexdigest()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT user_id FROM auth_sessions "
                "WHERE token_hash=%s AND revoked_at IS NULL "
                "AND expires_at > UTC_TIMESTAMP()",
                (digest,),
            )
            row = await cur.fetchone()
            if row:
                await cur.execute(
                    "UPDATE auth_sessions SET expires_at="
                    "DATE_ADD(UTC_TIMESTAMP(), INTERVAL 30 DAY) "
                    "WHERE token_hash=%s",
                    (digest,),
                )
        await conn.commit()
    if not row:
        raise Unauthorized("请先登录")
    return row["user_id"] if isinstance(row, dict) else row[0]


def require_csrf(request: Request) -> None:
    if request.headers.get("X-Requested-With") != "XMLHttpRequest":
        raise Forbidden("缺少请求校验头 X-Requested-With")
