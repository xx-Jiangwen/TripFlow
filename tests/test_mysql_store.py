"""测试 MySQL 强事实存储"""
import pytest
from src.memory.models import UserProfile
from src.memory.mysql_store import MySQLStore


class FakeCursor:
    def __init__(self):
        self.rows = []
        self.rowcount = 0
        self.executed = []

    async def execute(self, sql, params=None):
        self.executed.append((sql, params))
        return self.rowcount

    async def fetchone(self):
        return self.rows[0] if self.rows else None

    async def fetchall(self):
        return self.rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass


class FakeConn:
    def __init__(self, cursor):
        self._cursor = cursor
        self.committed = False

    def cursor(self):
        return self._cursor

    async def commit(self):
        self.committed = True

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass


class FakePool:
    """模拟 aiomysql 连接池"""
    def __init__(self, cursor):
        self._cursor = cursor

    def acquire(self):
        return _FakePoolCtx(self._cursor)


class _FakePoolCtx:
    def __init__(self, cursor):
        self._conn = FakeConn(cursor)

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *exc):
        pass


@pytest.mark.asyncio
async def test_get_profile_empty():
    pool = FakePool(FakeCursor())
    store = MySQLStore(pool=pool)
    assert await store.get_profile("u1") is None


@pytest.mark.asyncio
async def test_get_profile_row():
    cursor = FakeCursor()
    cursor.rows = [("u1", '["不吃海鲜"]', "舒适", 5000, '["美食"]', '["成人"]', 3)]
    pool = FakePool(cursor)
    store = MySQLStore(pool=pool)
    p = await store.get_profile("u1")
    assert p is not None
    assert p.dietary_restrictions == ["不吃海鲜"]
    assert p.travel_style == "舒适"
    assert p.budget_pref_cny == 5000
    assert p.interests == ["美食"]
    assert p.version == 3


@pytest.mark.asyncio
async def test_upsert_profile_insert():
    cursor = FakeCursor()
    cursor.rowcount = 0  # 没有匹配行，触发 INSERT
    pool = FakePool(cursor)
    store = MySQLStore(pool=pool)
    p = UserProfile(user_id="u1", dietary_restrictions=["不吃海鲜"])
    ok = await store.upsert_profile(p)
    assert ok is True
    # 最后一条 SQL 应该是 INSERT
    assert "INSERT INTO user_profiles" in cursor.executed[-1][0]


@pytest.mark.asyncio
async def test_upsert_profile_update():
    cursor = FakeCursor()
    cursor.rowcount = 1  # 匹配到行，成功 UPDATE
    pool = FakePool(cursor)
    store = MySQLStore(pool=pool)
    p = UserProfile(user_id="u1", dietary_restrictions=["不吃海鲜"], version=2)
    ok = await store.upsert_profile(p)
    assert ok is True
    # 应该执行 UPDATE，且 WHERE version=2
    assert "UPDATE user_profiles" in cursor.executed[0][0]
    assert cursor.executed[0][1][-1] == 2


@pytest.mark.asyncio
async def test_upsert_profile_optimistic_lock_fail():
    cursor = FakeCursor()
    cursor.rowcount = 0  # 版本号不匹配，UPDATE 影响 0 行
    pool = FakePool(cursor)
    store = MySQLStore(pool=pool)
    p = UserProfile(user_id="u1", dietary_restrictions=["不吃海鲜"], version=5)
    ok = await store.upsert_profile(p)
    assert ok is True  # 会回退到 INSERT（upsert 语义）
    assert "INSERT INTO user_profiles" in cursor.executed[-1][0]


@pytest.mark.asyncio
async def test_get_or_create_user():
    cursor = FakeCursor()
    pool = FakePool(cursor)
    store = MySQLStore(pool=pool)
    uid = await store.get_or_create_user("u1")
    assert uid == "u1"
    assert "INSERT IGNORE INTO users" in cursor.executed[0][0]