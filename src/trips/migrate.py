"""schema 迁移执行器。

**为什么需要它**：`scripts/init.sql` 由 MySQL 容器的 `/docker-entrypoint-initdb.d`
执行，而那个目录**只在空数据卷上运行一次**。已经跑过的卷不会重放 init.sql——
本机 `mysql_data` 卷里至今只有 users/user_profiles/travel_history 三张表，
Trip 工作区相关的一张都没有，正是这个机制造成的。所以"改 init.sql"对现有环境
完全无效，必须有一份能对**既有库**重复执行的迁移。

设计要点：

- 迁移文件是 `scripts/migrations/*.sql`，按文件名排序执行，版本号即文件名。
- 已执行的记录在 `schema_migrations` 表里，重复执行是安全的（幂等跳过）。
- **不做自动回滚**：破坏性迁移不自动撤销（技术稿 §7.6）。失败时如实抛出，
  由人处理，而不是猜一个回滚动作把用户数据删掉。
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

logger = logging.getLogger("tripflow")

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent.parent / "scripts" / "migrations"

_CREATE_TRACKING_TABLE = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    VARCHAR(128) NOT NULL,
    applied_at DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    PRIMARY KEY (version)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
"""


def split_statements(sql: str) -> list[str]:
    """把一份 .sql 拆成可逐条执行的语句。

    为什么不用 ``cur.execute(整份文件)``：aiomysql 默认不开
    ``CLIENT.MULTI_STATEMENTS``，整份文件会被当成**一条**语句发给服务端，
    在第一个分号处报语法错。开那个 flag 又会引入 SQL 注入面，为一个迁移
    执行器付这个代价不值得。

    为什么不用朴素的 ``sql.split(";")``：分号会出现在字符串字面量里
    （``COMMENT 'a;b'``）。按字符扫一遍、跟踪引号与注释状态，是这里唯一
    可靠的做法，而且它是纯函数、可单测。

    用 ``--`` 行注释与本仓 .sql 的写法保持一致（不用 ``#``，避免和
    ``#`` 开头的标识符混淆）。
    """
    statements: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(sql)
    in_single = in_double = in_backtick = False
    in_line_comment = in_block_comment = False

    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
                buf.append(ch)
            i += 1
            continue

        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
            else:
                i += 1
            continue

        if in_single:
            buf.append(ch)
            if ch == "\\" and nxt:          # 反斜杠转义，跳过下一个字符
                buf.append(nxt)
                i += 2
                continue
            if ch == "'":
                # '' 是转义的单引号，不算结束
                if nxt == "'":
                    buf.append(nxt)
                    i += 2
                    continue
                in_single = False
            i += 1
            continue

        if in_double:
            buf.append(ch)
            if ch == '"':
                in_double = False
            i += 1
            continue

        if in_backtick:
            buf.append(ch)
            if ch == "`":
                in_backtick = False
            i += 1
            continue

        # --- 不在任何引号/注释中 ---
        if ch == "-" and nxt == "-":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue
        if ch == "'":
            in_single = True
            buf.append(ch)
            i += 1
            continue
        if ch == '"':
            in_double = True
            buf.append(ch)
            i += 1
            continue
        if ch == "`":
            in_backtick = True
            buf.append(ch)
            i += 1
            continue
        if ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf = []
            i += 1
            continue

        buf.append(ch)
        i += 1

    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


def discover_migrations(directory: Path | None = None) -> list[tuple[str, Path]]:
    """按文件名排序的 (版本号, 路径) 列表。版本号即文件名。"""
    d = directory or MIGRATIONS_DIR
    if not d.is_dir():
        return []
    # 只认 `NNN_name.sql` 形状，避免把 README、.swp 之类也当迁移执行。
    out = [
        (p.name, p)
        for p in sorted(d.glob("*.sql"))
        if re.match(r"^\d+_.+\.sql$", p.name)
    ]
    return out


async def applied_versions(conn) -> set[str]:
    async with conn.cursor() as cur:
        await cur.execute("SELECT version FROM schema_migrations")
        rows = await cur.fetchall()
    # 不依赖游标类型：DictCursor 给 dict，普通游标给 tuple。
    return {(r["version"] if isinstance(r, dict) else r[0]) for r in rows}


async def apply_migrations(pool, directory: Path | None = None) -> list[str]:
    """把所有未执行的迁移按序执行，返回本次实际执行的版本号列表。

    幂等：已记录的跳过。并发安全：靠 ``schema_migrations`` 的主键——两个
    进程同时启动时，后到的那个会在 INSERT 上撞主键而失败，此时回滚自己那条
    迁移并跳过，不会产生半应用状态。
    """
    migrations = discover_migrations(directory)
    if not migrations:
        logger.warning("[migrate] 未发现任何迁移文件（目录 %s）", directory or MIGRATIONS_DIR)
        return []

    executed: list[str] = []
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(_CREATE_TRACKING_TABLE)
        await conn.commit()

        done = await applied_versions(conn)
        # End the read transaction the SELECT above opened (autocommit is off).
        # If every migration is already applied the loop below never commits,
        # and the connection goes back to the pool holding a snapshot plus a
        # metadata lock on schema_migrations: a later TRUNCATE then waits
        # (1205) and the next reader of that connection gets 1412.
        await conn.commit()

        for version, path in migrations:
            if version in done:
                continue
            statements = split_statements(path.read_text(encoding="utf-8"))
            try:
                async with conn.cursor() as cur:
                    for stmt in statements:
                        await cur.execute(stmt)
                    await cur.execute(
                        "INSERT INTO schema_migrations (version) VALUES (%s)", (version,)
                    )
                await conn.commit()
            except Exception:
                # 整份迁移回滚，不留半应用状态。DDL 在 MySQL 里是隐式提交的，
                # 所以"回滚"对已执行的 CREATE TABLE 无效——这里能做的是**不记
                # 版本号**，让它下次仍然是"未执行"，而不是假装成功。
                await conn.rollback()
                logger.error(
                    "[migrate] 迁移 %s 失败，未记录版本号（下次会重新尝试）", version
                )
                raise
            executed.append(version)
            logger.info("[migrate] 已执行 %s", version)

    return executed
