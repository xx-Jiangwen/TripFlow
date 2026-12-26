"""Per-user plugin state and encrypted credentials (design §5.1, §13)."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from .requirements import is_required_plugin
from .settings import plugin_settings
from src.errors import RequiredPluginCannotDisable, TripError

logger = logging.getLogger("tripflow")


class CredentialStoreUnavailable(TripError):
    code = "credential_store_unavailable"
    http_status = 503


class AuthStore:
    """Credentials are encrypted before they reach MySQL and never logged."""

    def __init__(self, pool: Any):
        self.pool = pool

    @staticmethod
    def _fernet() -> Fernet:
        secret = (os.getenv("TRIPFLOW_SECRET_KEY") or "").strip()
        if not secret:
            raise CredentialStoreUnavailable("插件凭据存储未配置")
        try:
            return Fernet(secret.encode("ascii"))
        except (ValueError, UnicodeEncodeError):
            # Accept an arbitrary deployment secret while still deriving a
            # deterministic 32-byte URL-safe Fernet key.
            key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())
            return Fernet(key)

    async def get_credentials(self, user_id: str, plugin: str) -> dict[str, str] | None:
        if self.pool is None:
            raise CredentialStoreUnavailable("插件凭据存储不可用")
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT encrypted_credentials FROM plugin_credentials "
                        "WHERE user_id=%s AND plugin_id=%s",
                        (user_id, plugin),
                    )
                    row = await cur.fetchone()
                await conn.commit()
            finally:
                await conn.rollback()
        if not row:
            return None
        encrypted = row["encrypted_credentials"] if isinstance(row, dict) else row[0]
        try:
            plain = self._fernet().decrypt(
                encrypted.encode() if isinstance(encrypted, str) else encrypted
            )
            value = json.loads(plain.decode())
        except (InvalidToken, ValueError, TypeError):
            logger.error("[plugins] credential decryption failed for %s", plugin)
            return None
        return value if isinstance(value, dict) else None

    async def save_credentials(self, user_id: str, plugin: str, credentials: dict[str, str]) -> None:
        if self.pool is None:
            raise CredentialStoreUnavailable("插件凭据存储不可用")
        encrypted = self._fernet().encrypt(
            json.dumps(credentials, ensure_ascii=False).encode()
        ).decode("ascii")
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO plugin_credentials (user_id, plugin_id, encrypted_credentials) "
                        "VALUES (%s,%s,%s) ON DUPLICATE KEY UPDATE "
                        "encrypted_credentials=VALUES(encrypted_credentials), updated_at=CURRENT_TIMESTAMP(3)",
                        (user_id, plugin, encrypted),
                    )
                await conn.commit()
            finally:
                await conn.rollback()

    async def delete_credentials(self, user_id: str, plugin: str) -> None:
        if self.pool is None:
            raise CredentialStoreUnavailable("插件凭据存储不可用")
        await self._execute("DELETE FROM plugin_credentials WHERE user_id=%s AND plugin_id=%s",
                            (user_id, plugin))

    async def is_enabled(self, user_id: str | None, plugin: str) -> bool:
        # Core storage stays available even when a deployment default or a
        # stale per-user row says it was disabled by an older release.
        if is_required_plugin(plugin):
            return True
        if not user_id or self.pool is None:
            return plugin not in plugin_settings().disabled_by_default
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT enabled FROM plugin_user_state WHERE user_id=%s AND plugin_id=%s",
                        (user_id, plugin),
                    )
                    row = await cur.fetchone()
                await conn.commit()
            finally:
                await conn.rollback()
        if not row:
            return plugin not in plugin_settings().disabled_by_default
        return bool(row["enabled"] if isinstance(row, dict) else row[0])

    async def has_user_installation(self, user_id: str | None, plugin: str) -> bool:
        """Whether the user explicitly installed or connected this plugin."""
        if not user_id or self.pool is None:
            return False
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT 1 FROM plugin_user_state "
                        "WHERE user_id=%s AND plugin_id=%s "
                        "UNION ALL "
                        "SELECT 1 FROM plugin_credentials "
                        "WHERE user_id=%s AND plugin_id=%s LIMIT 1",
                        (user_id, plugin, user_id, plugin),
                    )
                    row = await cur.fetchone()
                await conn.commit()
            finally:
                await conn.rollback()
        return row is not None

    async def set_enabled(self, user_id: str, plugin: str, enabled: bool) -> None:
        if is_required_plugin(plugin) and not enabled:
            raise RequiredPluginCannotDisable("旅行工作区是必需功能，不能停用")
        if self.pool is None:
            raise CredentialStoreUnavailable("插件状态存储不可用")
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO plugin_user_state (user_id, plugin_id, enabled) VALUES (%s,%s,%s) "
                        "ON DUPLICATE KEY UPDATE enabled=VALUES(enabled), updated_at=CURRENT_TIMESTAMP(3)",
                        (user_id, plugin, int(enabled)),
                    )
                await conn.commit()
            finally:
                await conn.rollback()

    async def _execute(self, sql: str, args: tuple) -> None:
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    await cur.execute(sql, args)
                await conn.commit()
            finally:
                await conn.rollback()
