"""测试共用夹具。

**Trip 工作区的夹具用独立测试库 ``tripflow_test``，不碰开发库 ``tripflow``。**
技术稿 §11 明确要求"数据库集成验证不得依赖开发者当前 MySQL 数据；
应使用专用测试 schema 或容器"——这不只是洁癖，而是因为工作区测试要频繁
建/删旅行，跑在开发库上会把用户手工建的旅行一起清掉。

隔离方式：DSN 里只换库名，其余（host/port/凭据）沿用开发配置，
因此本机 Docker 一起就能跑，不需要第二个容器。库不存在时自动创建。

**注意 fixture 必须用 ``@pytest_asyncio.fixture``（1.x 起）而不是
``@pytest.fixture``**：从 pytest-asyncio 1.0 开始，裸 ``@pytest.fixture``
装饰的 async 生成器 fixture 不会被正确 setup，报的是
"Failed: 'xxx' not found in `yield` fixtures" 这类指向夹具发现机制的错，
与实际原因（装饰器用错）无关，很容易往 `pytest_plugins`/`conftest` 位置
上去查。本仓此前没有异步夹具，因此这个坑是随本轮引入的。
"""

from __future__ import annotations

import os
import re
from urllib.parse import urlparse

# The gitignored 488 MB snapshot is optional in worktrees. Tests that require
# it skip explicitly; startup is strict outside this test environment.
os.environ["TRIPFLOW_ALLOW_MISSING_XHS"] = "1"

import pytest
import pytest_asyncio

# Legacy trip API/eval contracts intentionally exercise explicit principals.
# Dedicated auth tests override this to verify production mode has no header bypass.
os.environ["TRIPFLOW_ENV"] = "dev"
# The embedding provider loads the developer's .env at import. Tests must
# never construct the real network provider or spend real embedding requests.
os.environ["TRIPFLOW_EMBEDDING_PROVIDER"] = "none"
os.environ["TRIPFLOW_MAINTENANCE"] = "0"
os.environ.setdefault("TRIPFLOW_TOOL_ROUTING_VECTOR", "0")

from src.trips import db as trip_db
from src.trips.migrate import apply_migrations


def _require_mysql() -> None:
    """MySQL 不通就 skip 并说明起法，而不是逐个测试报连接错误。"""
    import socket

    host, port = "localhost", 3306
    dsn = os.getenv("TRIPFLOW_TEST_MYSQL_DSN") or trip_db.resolve_dsn()
    try:
        u = urlparse(dsn.replace("mysql+aiomysql://", "mysql://", 1))
        host, port = u.hostname or host, u.port or port
    except Exception:
        pass
    try:
        with socket.create_connection((host, port), timeout=1):
            return
    except OSError:
        pytest.skip(
            f"需要 MySQL（{host}:{port}）：先跑 ./scripts/dev_up.sh"
            " 或 docker compose up -d"
        )


def test_dsn() -> str:
    """测试库 DSN：优先环境变量，否则把开发 DSN 的库名换成 ``tripflow_test``。

    换库名而不是换个 host/port：少一个需要维护的配置项，也让"测试跑在哪个
    库上"这件事在代码里一眼可见（而不是藏在某处的环境变量里）。
    """
    explicit = os.getenv("TRIPFLOW_TEST_MYSQL_DSN")
    if explicit and explicit.strip():
        return explicit.strip()
    base = trip_db.resolve_dsn()
    return re.sub(r"/[^/?]+(\?|$)", "/tripflow_test\\1", base, count=1)


async def _ensure_database(dsn: str) -> None:
    """建测试库（若不存在）。

    连的库是**服务器级**而不是某个库，因此 DSN 的库名部分先置空。
    用 ``CREATE DATABASE IF NOT EXISTS`` 而不是先 SHOW 再建：
    两步之间可能被别的进程抢先建好，那种情况报错反而更难解释。
    """
    import aiomysql

    kw = trip_db.parse_dsn(dsn)
    dbname = kw.pop("db")
    conn = await aiomysql.connect(**kw, autocommit=True, charset="utf8mb4")
    try:
        async with conn.cursor() as cur:
            await cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{dbname}` "
                "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
            )
    finally:
        conn.close()


@pytest.fixture
def trip_dsn() -> str:
    """测试库 DSN。

    单独暴露成夹具，是因为有用例需要**自己再建一个池**（验证数据真的落在
    MySQL 里，而不是进程内存）。那种用例若沿用 ``trip_db.create_pool()``
    的默认 DSN，会连到**开发库**上去——本文件全部隔离设计的意图当场失效，
    而且它读不到测试库的数据、必然失败，失败原因还会指向"数据没持久化"，
    把排查方向带偏。
    """
    return test_dsn()


@pytest_asyncio.fixture
async def trip_pool(trip_dsn):
    """建池 + 跑迁移 + 清空工作区表；用例结束后再清一次。

    每个用例都从空表开始，而不是"跑完清理"：跑完清理的话，一条失败的用例
    会把脏数据留给下一条，于是失败会**扩散**成一个看不懂的连锁反应。
    """
    _require_mysql()
    await _ensure_database(trip_dsn)
    pool = await trip_db.create_pool(trip_dsn)
    try:
        await apply_migrations(pool)
        await _truncate(pool)
        yield pool
        await _truncate(pool)
    finally:
        await trip_db.close_pool(pool)


async def _truncate(pool) -> None:
    """清空工作区表。

    关掉外键检查再清：四张表之间有外键，DELETE 顺序稍错就会因约束失败。
    ``FOREIGN_KEY_CHECKS=0`` 是 MySQL 官方给批量清理用的开关，
    比手工排出正确删除顺序更不容易错。它**只影响本连接**。

    ``lock_wait_timeout`` 必须显式调小。TRUNCATE 要拿表级元数据锁，而**元数据
    锁的等待不受 ``innodb_lock_wait_timeout`` 约束**，走的是
    ``lock_wait_timeout``，默认值是一年（31536000 秒）——即"实际等于永久等待"。
    于是"某个连接上残留了一个未结束的事务"这种缺陷，表现出来不是报错，
    而是**测试进程无声挂死**，连一条失败信息都留不下。

    实测见过这一次：池里一条 ``Sleep`` 状态的连接拿着 ``trips`` 的
    ``SHARED_READ`` 元数据锁（因为读路径没结束事务就还池），TRUNCATE 一直等。
    调小之后同样的缺陷会变成一条 10 秒后抛出的 ``Lock wait timeout exceeded``，
    指向真正的原因。**把挂死换成报错，是这里唯一重要的收益。**
    """
    async with pool.acquire() as conn:
        try:
            async with conn.cursor() as cur:
                await cur.execute("SET SESSION lock_wait_timeout=10")
                await cur.execute("SET FOREIGN_KEY_CHECKS=0")
                for t in ("outbox", "memory_merge_questions", "memory_suppressions", "memory_items", "agent_turn_traces", "agent_tasks", "plugin_credentials", "plugin_user_state", "artifacts", "conversation_messages", "conversation_topics", "conversations", "auth_sessions", "travel_documents", "itinerary_items", "itinerary_days",
                          "trips", "users"):
                    await cur.execute(f"TRUNCATE TABLE {t}")
                await cur.execute("SET FOREIGN_KEY_CHECKS=1")
            await conn.commit()
        finally:
            # 清空失败也要把事务收干净再还池，否则下一条用例会继承这个锁。
            await conn.rollback()


@pytest_asyncio.fixture
async def svc(trip_pool):
    """挂了测试库的 TripService。"""
    from src.trips.service import TripService
    from src.trips.store import TripStore

    return TripService(TripStore(trip_pool))


USER = "u_test"


@pytest.fixture
def user_id() -> str:
    return USER
