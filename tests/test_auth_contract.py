"""Authentication API contracts."""
import uuid

import pytest
from fastapi.testclient import TestClient
from types import SimpleNamespace
from contextlib import contextmanager


@contextmanager
def _client_on_test_db(app, monkeypatch, dsn):
    """TestClient whose lifespan pool points at the test database.

    ``with TestClient(app)`` runs the lifespan, which builds its own pool from
    ``resolve_dsn()`` -- the *dev* database unless overridden. Assigning the
    fixture's pool to ``app.state`` beforehand is silently undone (and that
    pool lives on another event loop anyway), so the tests used to write
    straight into the dev DB. Override the DSN instead.
    """
    monkeypatch.setenv("TRIPFLOW_MYSQL_DSN", dsn)
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def test_production_mode_ignores_user_header(monkeypatch):
    from src.api import app

    monkeypatch.delenv("TRIPFLOW_ENV", raising=False)
    previous = getattr(app.state, "trip_pool", None)
    app.state.trip_pool = None
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            app.state.trip_pool = None
            response = client.get("/api/trips", headers={"X-User-Id": "forged"})
            assert response.status_code == 401
            assert response.json()["error"]["code"] == "unauthenticated"
            chat = client.post("/api/chat", json={"query": "hello"}, headers={"X-User-Id": "forged"})
            assert chat.status_code == 401
            assert chat.json()["error"]["code"] == "unauthenticated"
            protected = (
                ("post", "/api/plan", {"raw_query": "hello"}),
                ("post", "/api/chat/stream", {"query": "hello"}),
                ("get", "/api/progress/r1", None),
            )
            for method, path, payload in protected:
                result = client.request(method, path, json=payload,
                                        headers={"X-User-Id": "forged"})
                assert result.status_code == 401, f"{path}: {result.text}"
            assert client.get("/api/health").status_code == 200
    finally:
        app.state.trip_pool = previous


@pytest.mark.asyncio
async def test_api_hides_another_users_trip(trip_pool, trip_dsn, monkeypatch):
    from src.api import app

    monkeypatch.setenv("TRIPFLOW_ENV", "dev")
    with _client_on_test_db(app, monkeypatch, trip_dsn) as client:
        headers = {"X-Requested-With": "XMLHttpRequest"}
        user_b = {**headers, "X-User-Id": "user-b"}
        user_a = {**headers, "X-User-Id": "user-a"}
        created = client.post("/api/trips", json={"title": "private trip"}, headers=user_b)
        assert created.status_code == 201, created.text
        trip_id = created.json()["trip_id"]
        response = client.get(f"/api/trips/{trip_id}", headers=user_a)
        assert response.status_code == 404, response.text


@pytest.mark.asyncio
async def test_process_local_rate_limit_counts_failed_login_attempts(monkeypatch):
    from src.auth import router as auth

    class DownRedis:
        async def get(self, *_): raise ConnectionError("redis down")
        async def incr(self, *_): raise ConnectionError("redis down")

    # A None client would lazily connect to whatever Redis is running locally,
    # so the fallback path is only exercised with a client that fails.
    monkeypatch.setattr(auth, "_redis", DownRedis())
    auth._attempts.clear()
    for _ in range(5):
        await auth._record_failed_login("person@example.com", "192.0.2.1")
    assert await auth._rate_limited("person@example.com", "192.0.2.1")
    assert not await auth._rate_limited("person@example.com", "192.0.2.2")


@pytest.mark.asyncio
async def test_me_rejects_session_for_missing_user():
    from starlette.requests import Request
    from src.auth.router import me
    from src.trips.errors import Unauthorized

    class Cursor:
        async def __aenter__(self): return self
        async def __aexit__(self, *_): return None
        async def execute(self, *_): return None
        async def fetchone(self): return None

    class Connection:
        async def __aenter__(self): return self
        async def __aexit__(self, *_): return None
        def cursor(self): return Cursor()
        async def commit(self): return None

    class Pool:
        def acquire(self): return Connection()

    app = SimpleNamespace(state=SimpleNamespace(trip_pool=Pool()))
    request = Request({"type": "http", "app": app, "headers": []})
    with pytest.raises(Unauthorized):
        await me(request, "deleted-user")


@pytest.mark.asyncio
async def test_register_login_me_logout_and_hash(trip_pool, trip_dsn, monkeypatch):
    from src.api import app

    monkeypatch.delenv("TRIPFLOW_ENV", raising=False)
    # TestClient speaks plain http, so a Secure cookie would never be sent
    # back; production keeps Secure on (see _cookie_secure).
    monkeypatch.setenv("TRIPFLOW_COOKIE_SECURE", "0")
    with _client_on_test_db(app, monkeypatch, trip_dsn) as client:
        headers = {"X-Requested-With": "XMLHttpRequest"}
        payload = {
            "email": f"auth-contract-{uuid.uuid4()}@example.invalid",
            "password": "correct horse battery",
        }
        registered = client.post("/api/auth/register", json=payload, headers=headers)
        assert registered.status_code == 201, registered.text
        user_id = registered.json()["user_id"]
        token = client.cookies.get("tripflow_session")
        assert token
        me = client.get("/api/auth/me")
        assert me.status_code == 200 and me.json()["user_id"] == user_id
        async with trip_pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT password_hash FROM users WHERE user_id=%s", (user_id,))
                password_hash = (await cur.fetchone())["password_hash"]
                await cur.execute("SELECT token_hash FROM auth_sessions WHERE user_id=%s", (user_id,))
                token_hash = (await cur.fetchone())["token_hash"]
            await conn.commit()
        assert password_hash.startswith("$argon2id$")
        assert token not in token_hash
        logged_out = client.post("/api/auth/logout", headers=headers)
        assert logged_out.status_code == 204
        assert client.get("/api/auth/me").status_code == 401
        bad = client.post("/api/auth/login", json={"email": payload["email"], "password": "wrong password"}, headers=headers)
        assert bad.status_code == 401
        assert bad.json()["error"]["message"] == "邮箱或密码错误"
