"""Cookie backed authentication endpoints."""
from __future__ import annotations

import hashlib
import logging
import os
import secrets
import time
import uuid
from datetime import datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError
from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel, Field, field_validator

from src.trips.errors import Forbidden, RateLimited, ServiceUnavailable, TripError, Unauthorized
from src.trips.router import get_principal

router = APIRouter(prefix="/api/auth", tags=["auth"])
logger = logging.getLogger("tripflow.auth")
_hasher = PasswordHasher()
_attempts: dict[tuple[str, str], list[float]] = {}
_window, _limit = 900, 5
_COOKIE = "tripflow_session"
_TTL_DAYS = 30
_redis = None
_redis_warned = False


class AuthFailure(TripError):
    code = "unauthenticated"
    http_status = 401


class AuthConflict(TripError):
    code = "conflict"
    http_status = 409


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=8, max_length=256)

    @field_validator("email")
    @classmethod
    def valid_email(cls, value: str) -> str:
        value = value.strip().lower()
        if value.count("@") != 1 or "." not in value.rsplit("@", 1)[1]:
            raise ValueError("invalid email")
        return value


def _pool(request: Request):
    pool = getattr(request.app.state, "trip_pool", None)
    if pool is None:
        raise ServiceUnavailable("认证服务当前不可用")
    return pool


def _csrf(x_requested_with: str | None):
    if x_requested_with != "XMLHttpRequest":
        raise Forbidden("缺少请求校验头 X-Requested-With")


async def _rate_limited(email: str, ip: str) -> bool:
    """Use Redis when configured/reachable; safely fall back to a local window."""
    global _redis, _redis_warned
    try:
        if _redis is None:
            import yaml
            from pathlib import Path
            from redis.asyncio import from_url
            cfg = yaml.safe_load((Path(__file__).resolve().parents[2] / "config/config.yaml").read_text()) or {}
            redis_url = (cfg.get("memory") or {}).get("redis_url", "redis://localhost:6379/0")
            _redis = from_url(redis_url, socket_connect_timeout=0.25, socket_timeout=0.25)
        key = hashlib.sha256(f"{email}\0{ip}".encode()).hexdigest()
        redis_key = f"tripflow:auth:login:{key}"
        count = int(await _redis.get(redis_key) or 0)
        return count >= _limit
    except Exception as exc:
        if not _redis_warned:
            logger.warning("[auth] Redis rate limiter unavailable; using process-local limits (%s)", type(exc).__name__)
            _redis_warned = True
        key = (email, ip)
        now = time.monotonic()
        attempts = [t for t in _attempts.get(key, []) if now - t < _window]
        _attempts[key] = attempts
        return len(attempts) >= _limit


async def _record_failed_login(email: str, ip: str) -> None:
    if _redis is not None:
        try:
            key = hashlib.sha256(f"{email}\0{ip}".encode()).hexdigest()
            redis_key = f"tripflow:auth:login:{key}"
            count = await _redis.incr(redis_key)
            if count == 1:
                await _redis.expire(redis_key, _window)
            return
        except Exception as exc:
            global _redis_warned
            if not _redis_warned:
                logger.warning("[auth] Redis rate limiter unavailable; using process-local limits (%s)", type(exc).__name__)
                _redis_warned = True
    _attempts.setdefault((email, ip), []).append(time.monotonic())


def _cookie_secure() -> bool:
    secure_setting = os.getenv("TRIPFLOW_COOKIE_SECURE")
    return (secure_setting.lower() in {"1", "true", "yes"}) if secure_setting is not None else os.getenv("TRIPFLOW_ENV", "").lower() != "dev"


def _set_cookie(response: Response, token: str):
    response.set_cookie(_COOKIE, token, httponly=True,
        secure=_cookie_secure(),
        samesite="lax", max_age=_TTL_DAYS * 86400, path="/")


async def _new_session(request: Request, response: Response, user_id: str):
    raw = secrets.token_urlsafe(32)
    digest = hashlib.sha256(raw.encode()).hexdigest()
    session_id = str(uuid.uuid4())
    expiry = datetime.utcnow() + timedelta(days=_TTL_DAYS)
    agent = (request.headers.get("user-agent") or "")[:512]
    pool = _pool(request)
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("INSERT INTO auth_sessions(id,user_id,token_hash,expires_at,user_agent) VALUES(%s,%s,%s,%s,%s)", (session_id,user_id,digest,expiry,agent))
        await conn.commit()
    _set_cookie(response, raw)


async def _user_by_email(pool, email: str):
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT user_id,password_hash FROM users WHERE email=%s", (email,))
            row = await cur.fetchone()
        await conn.commit()
    return row


@router.post("/register", status_code=201)
async def register(payload: Credentials, request: Request, response: Response,
                   x_requested_with: str | None = Header(default=None)):
    _csrf(x_requested_with)
    email = str(payload.email).strip().lower()
    pool = _pool(request)
    if await _user_by_email(pool, email):
        raise AuthConflict("该邮箱已注册")
    user_id = str(uuid.uuid4())
    hashed = _hasher.hash(payload.password)
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("INSERT INTO users(user_id,email,password_hash,nickname) VALUES(%s,%s,%s,%s)", (user_id,email,hashed,email.split("@",1)[0][:64]))
        await conn.commit()
    await _new_session(request, response, user_id)
    return {"user_id": user_id, "email": email}


@router.post("/login")
async def login(payload: Credentials, request: Request, response: Response,
                x_requested_with: str | None = Header(default=None)):
    _csrf(x_requested_with)
    email = str(payload.email).strip().lower()
    ip = request.client.host if request.client else "unknown"
    key = (email, ip)
    now = time.monotonic()
    if await _rate_limited(email, ip):
        raise RateLimited("登录尝试过多，请稍后重试")
    pool = _pool(request)
    row = await _user_by_email(pool, email)
    encoded = row["password_hash"] if isinstance(row, dict) else (row[1] if row else None)
    ok = False
    if encoded:
        try:
            ok = _hasher.verify(encoded, payload.password)
        except (VerifyMismatchError, VerificationError):
            pass
    if not ok:
        await _record_failed_login(email, ip)
        raise AuthFailure("邮箱或密码错误")
    _attempts.pop(key, None)
    if _redis is not None:
        key_hash = hashlib.sha256(f"{email}\0{ip}".encode()).hexdigest()
        await _redis.delete(f"tripflow:auth:login:{key_hash}")
    user_id = row["user_id"] if isinstance(row, dict) else row[0]
    await _new_session(request, response, user_id)
    return {"user_id": user_id, "email": email}


@router.post("/logout", status_code=204)
async def logout(request: Request, response: Response,
                 x_requested_with: str | None = Header(default=None)):
    _csrf(x_requested_with)
    token = request.cookies.get(_COOKIE)
    if token:
        digest = hashlib.sha256(token.encode()).hexdigest()
        async with _pool(request).acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute("UPDATE auth_sessions SET revoked_at=UTC_TIMESTAMP() WHERE token_hash=%s AND revoked_at IS NULL", (digest,))
            await conn.commit()
    response.delete_cookie(_COOKIE, path="/", httponly=True, secure=_cookie_secure(), samesite="lax")


@router.get("/me")
async def me(request: Request, user_id: str = Depends(get_principal)):
    pool = _pool(request)
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT email FROM users WHERE user_id=%s", (user_id,))
            row = await cur.fetchone()
        await conn.commit()
    if not row:
        raise Unauthorized("请先登录")
    email = row["email"] if isinstance(row, dict) else row[0]
    return {"user_id": user_id, "email": email}
