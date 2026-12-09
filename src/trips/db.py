"""Trip 工作区的数据库连接池生命周期。

技术稿 §12 把"MySQL 连接池每次请求重复创建"列为已知风险，§3 要求
"数据库连接池应复用服务级实例并在应用生命周期关闭"。本模块就是那个落点：
由 FastAPI 的 lifespan 创建一次、关闭一次。

Step 3a 的记忆表与检索 outbox 也直接复用这一个应用生命周期连接池；MySQL
是事实来源，连接必须在退出时干净释放。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from urllib.parse import urlparse

logger = logging.getLogger("tripflow")

_CONFIG = Path(__file__).resolve().parent.parent.parent / "config" / "config.yaml"

DEFAULT_DSN = "mysql+aiomysql://root:tripflow@localhost:3306/tripflow"

# 连接池规模。工作区是"一个人在自己的页面上点几下"的负载，不需要大池；
# 上限给足并发请求即可，避免空闲连接占着 MySQL 的 max_connections。
_POOL_MIN = 2
_POOL_MAX = 10


def resolve_dsn() -> str:
    """取 MySQL DSN：环境变量 > config.yaml > 默认值。

    与 `src/llm.py` 读 models.yaml 的方式保持一致（env 可覆盖配置文件，
    便于容器与 CI 注入而不改文件）。
    """
    env = os.getenv("TRIPFLOW_MYSQL_DSN") or os.getenv("MYSQL_DSN")
    if env and env.strip():
        return env.strip()
    try:
        import yaml  # 局部导入：本模块被 api 引入，尽量不扩大导入面

        data = yaml.safe_load(_CONFIG.read_text(encoding="utf-8")) or {}
        dsn = (data.get("memory") or {}).get("mysql_dsn")
        if isinstance(dsn, str) and dsn.strip():
            return dsn.strip()
    except Exception as e:  # 配置读不到就用默认值，不让它阻断启动
        logger.warning("[trips.db] 读取 config.yaml 失败，用默认 DSN: %s", e)
    return DEFAULT_DSN


def parse_dsn(dsn: str) -> dict:
    """``mysql+aiomysql://user:pw@host:port/db`` → create_pool 的关键字参数。

    **不用正则拼**：遇到密码里带 ``-``/``@`` 或主机是 IPv6 时，正则方案
    会解析失败，而且失败方式表现为"连不上"，排查方向会被带到网络上去。
    urlparse 能正确处理这些情况。
    """
    normalized = dsn.replace("mysql+aiomysql://", "mysql://", 1)
    u = urlparse(normalized)
    if not u.hostname or not (u.path or "").strip("/"):
        raise ValueError(f"MySQL DSN 缺少主机或库名: {dsn!r}")
    return {
        "host": u.hostname,
        "port": u.port or 3306,
        "user": u.username or "root",
        "password": u.password or "",
        "db": u.path.strip("/"),
    }


async def create_pool(dsn: str | None = None):
    """创建 aiomysql 连接池。调用方负责关闭（见 ``close_pool``）。"""
    import aiomysql

    kw = parse_dsn(dsn or resolve_dsn())
    pool = await aiomysql.create_pool(
        **kw,
        minsize=_POOL_MIN,
        maxsize=_POOL_MAX,
        # autocommit=False：工作区的每次写都要显式 commit。Store 里的事务语义
        # 依赖这一点——开着 autocommit 会让"半完成状态"无法回滚。
        autocommit=False,
        charset="utf8mb4",
        # 结果用 DictCursor：行映射靠列名，而不是靠 SELECT 的列顺序。
        # 按位置取值时，任何一次 SELECT 列表顺序调整都会静默错位。
        cursorclass=aiomysql.DictCursor,
    )
    logger.info("[trips.db] MySQL 连接池就绪: %s:%s/%s", kw["host"], kw["port"], kw["db"])
    return pool


async def close_pool(pool) -> None:
    if pool is None:
        return
    pool.close()
    # wait_closed 必须 await：不等它，进程退出时连接会被服务端判定为异常断开，
    # MySQL 侧留下一批 Aborted_clients。功能无影响，但会污染运维观测。
    await pool.wait_closed()
    logger.info("[trips.db] MySQL 连接池已关闭")
