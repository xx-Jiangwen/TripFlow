"""Contracts for the unauthenticated readiness endpoint."""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest
import redis.asyncio

from src import api

_DETAIL = "never-return-this-detail"


class _Cursor:
    def __init__(self, statements: list[str]) -> None:
        self.statements = statements

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc) -> None:
        return None

    async def execute(self, statement: str) -> None:
        self.statements.append(statement)

    async def fetchone(self):
        return None


class _Connection:
    def __init__(self, statements: list[str]) -> None:
        self.statements = statements
        self.rolled_back = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc) -> None:
        return None

    def cursor(self) -> _Cursor:
        return _Cursor(self.statements)

    async def rollback(self) -> None:
        self.rolled_back = True


class _Pool:
    def __init__(self, error: str | None = None) -> None:
        self.error = error
        self.statements: list[str] = []
        self.connection: _Connection | None = None

    def acquire(self):
        if self.error:
            raise RuntimeError(self.error)
        self.connection = _Connection(self.statements)
        return self.connection


class _RedisClient:
    def __init__(self, error: str | None = None) -> None:
        self.error = error
        self.closed = False

    async def ping(self) -> bool:
        if self.error:
            raise RuntimeError(self.error)
        return True

    async def aclose(self) -> None:
        self.closed = True


class _SearchIndex:
    def __init__(
        self,
        error: str | None = None,
        delay: float = 0,
    ) -> None:
        self.error = error
        self.delay = delay

    async def ping(self) -> bool:
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise RuntimeError(self.error)
        return True


def _install_fakes(
    monkeypatch: pytest.MonkeyPatch,
    *,
    failed: str | None = None,
) -> tuple[_Pool, _RedisClient, _SearchIndex]:
    mysql_error = (
        f"mysql+aiomysql://root:{_DETAIL}@example.invalid/tripflow"
        if failed == "mysql" else None
    )
    redis_error = (
        f"redis://:{_DETAIL}@example.invalid/0"
        if failed == "redis" else None
    )
    es_error = (
        f"http://user:{_DETAIL}@example.invalid:9200"
        if failed == "elasticsearch" else None
    )
    pool = _Pool(mysql_error)
    redis_client = _RedisClient(redis_error)
    index = _SearchIndex(es_error)

    monkeypatch.setattr(api.app.state, "trip_pool", pool, raising=False)
    monkeypatch.setattr(api.app.state, "search_index", index, raising=False)
    monkeypatch.setattr(
        api,
        "_configured_redis_url",
        lambda: "redis://example.invalid/0",
    )
    monkeypatch.setattr(
        redis.asyncio,
        "from_url",
        lambda *_args, **_kwargs: redis_client,
    )
    return pool, redis_client, index


async def _get(path: str) -> httpx.Response:
    # ASGITransport does not run lifespan, so these contract tests cannot touch
    # real MySQL, Redis, or Elasticsearch through application startup.
    transport = httpx.ASGITransport(app=api.app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as client:
        return await client.get(path)


@pytest.mark.asyncio
async def test_ready_returns_200_when_all_dependencies_are_healthy(
    monkeypatch,
):
    pool, redis_client, _index = _install_fakes(monkeypatch)

    response = await _get("/api/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "checks": {
            "mysql": "ok",
            "redis": "ok",
            "elasticsearch": "ok",
        },
    }
    assert pool.statements == ["SELECT 1 FROM trips LIMIT 1"]
    assert pool.connection is not None and pool.connection.rolled_back
    assert redis_client.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", ["mysql", "redis", "elasticsearch"])
async def test_ready_returns_503_without_leaking_dependency_details(
    monkeypatch,
    failed,
):
    _pool, redis_client, _index = _install_fakes(monkeypatch, failed=failed)

    response = await _get("/api/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "checks": {
            "mysql": "error" if failed == "mysql" else "ok",
            "redis": "error" if failed == "redis" else "ok",
            "elasticsearch": "error" if failed == "elasticsearch" else "ok",
        },
    }
    assert _DETAIL not in response.text
    assert redis_client.closed


@pytest.mark.asyncio
async def test_ready_returns_503_when_pool_or_search_index_is_missing(
    monkeypatch,
):
    _pool, _redis_client, _index = _install_fakes(monkeypatch)
    api.app.state.trip_pool = None
    api.app.state.search_index = None

    response = await _get("/api/ready")

    assert response.status_code == 503
    assert response.json()["checks"] == {
        "mysql": "error",
        "redis": "ok",
        "elasticsearch": "error",
    }


@pytest.mark.asyncio
async def test_ready_check_is_bounded(monkeypatch):
    _pool, _redis_client, _index = _install_fakes(monkeypatch)
    api.app.state.search_index = _SearchIndex(delay=1)
    monkeypatch.setattr(api, "_READY_CHECK_TIMEOUT_S", 0.02)

    started = time.perf_counter()
    response = await _get("/api/ready")
    elapsed = time.perf_counter() - started

    assert response.status_code == 503
    assert response.json()["checks"]["elasticsearch"] == "error"
    assert elapsed < 0.5


@pytest.mark.asyncio
async def test_health_remains_liveness_when_dependencies_are_unready(
    monkeypatch,
):
    _install_fakes(monkeypatch, failed="mysql")

    response = await _get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
