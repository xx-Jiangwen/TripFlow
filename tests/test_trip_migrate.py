"""SQL 迁移执行器的**纯函数**部分：语句切分与迁移发现。

为什么单独测切分：aiomysql 默认不开 ``CLIENT.MULTI_STATEMENTS``，整份 .sql
会被当成一条语句发给服务端并在第一个分号处报语法错。所以必须自己切。
而朴素的 ``sql.split(";")`` 会被字符串字面量里的分号骗到——本仓的建表语句里
全是 ``COMMENT '...'``，一旦哪个注释里带分号，切分就会把一条 CREATE TABLE
拦腰截断，症状是"建表失败、语法错指向莫名其妙的位置"。

这些是纯字符串处理，不需要 MySQL，因此**不 gate**——它们必须每次都跑。
"""

from pathlib import Path

import pytest

from src.trips.migrate import discover_migrations, split_statements


class TestSplitStatements:
    def test_splits_on_semicolons(self):
        assert split_statements("SELECT 1; SELECT 2;") == ["SELECT 1", "SELECT 2"]

    def test_ignores_trailing_whitespace_and_empty_tail(self):
        # 文件末尾通常有换行、可能还有多余的 ";"，不该切出空语句——
        # 执行空语句在 MySQL 上是语法错误。
        assert split_statements("SELECT 1;\n\n") == ["SELECT 1"]

    def test_semicolon_inside_single_quoted_string(self):
        """分号在字符串字面量里不是语句分隔符。

        这正是 COMMENT 'a;b' 的形状，也是本仓迁移文件的实际写法。
        """
        sql = "CREATE TABLE t (a INT COMMENT 'x;y') ; SELECT 1;"
        stmts = split_statements(sql)
        assert len(stmts) == 2, f"被注释里的分号骗到了: {stmts}"
        assert "COMMENT 'x;y'" in stmts[0]

    def test_escaped_single_quote_does_not_end_string(self):
        # '' 是 SQL 里转义的单引号，不是字符串结束
        sql = "INSERT INTO t VALUES ('it''s; fine'); SELECT 1;"
        stmts = split_statements(sql)
        assert len(stmts) == 2, f"把转义引号当成结束了: {stmts}"
        assert "'it''s; fine'" in stmts[0]

    def test_backslash_escape_inside_string(self):
        # 反斜杠转义：\' 不结束字符串
        sql = r"INSERT INTO t VALUES ('a\';b'); SELECT 1;"
        assert len(split_statements(sql)) == 2

    def test_semicolon_inside_backtick_identifier(self):
        # 反引号里的内容原样保留。列名带分号不常见，但闸门不该靠"不常见"
        # 来成立——它对引号状态的处理应是完备的。
        sql = "CREATE TABLE `we;ird` (a INT); SELECT 1;"
        assert len(split_statements(sql)) == 2

    def test_line_comment_is_stripped_not_executed(self):
        """`--` 行注释必须整行剥掉，不能留在语句里。

        留着不一定报错（服务端也认 --），但注释里若出现引号会让**后续**的
        引号状态判断全部错位——一个注释能把后面的整份文件带偏。
        """
        sql = "-- 这是一段注释，里面有个 ' 单引号\nSELECT 1;"
        stmts = split_statements(sql)
        assert stmts == ["SELECT 1"], f"注释污染了语句: {stmts}"

    def test_block_comment_is_stripped(self):
        sql = "/* 块注释里的 ; 分号 */ SELECT 1;"
        assert split_statements(sql) == ["SELECT 1"]

    def test_no_trailing_semicolon(self):
        assert split_statements("SELECT 1") == ["SELECT 1"]

    def test_real_migration_file_produces_expected_table_count(self):
        """真实迁移文件必须切出 4 条 CREATE TABLE（trips/days/items/documents）。

        这条是防回归的关键：切分一旦写坏（比如漏了引号状态跟踪），症状会是
        "少切出几条"或"多切出垃圾语句"，而它对着真实文件才看得出来。
        """
        path = (Path(__file__).resolve().parent.parent
                / "scripts" / "migrations" / "001_create_trip_workspace.sql")
        stmts = split_statements(path.read_text(encoding="utf-8"))
        creates = [s for s in stmts if "CREATE TABLE" in s.upper()]
        assert len(creates) == 4, f"应为 4 张表，实得 {len(creates)}: {stmts}"
        for name in ("trips", "itinerary_days", "itinerary_items", "travel_documents"):
            assert any(f"EXISTS {name}" in s for s in creates), f"缺表 {name}"


class TestDiscoverMigrations:
    def test_sorted_by_filename(self, tmp_path):
        for n in ("002_b.sql", "001_a.sql", "010_j.sql"):
            (tmp_path / n).write_text("SELECT 1;")
        versions = [v for v, _ in discover_migrations(tmp_path)]
        assert versions == ["001_a.sql", "002_b.sql", "010_j.sql"], (
            "必须按文件名排序，否则 010 会排在 002 前面——迁移顺序错乱会造成"
            "依赖前一个迁移的表结构不存在"
        )

    def test_ignores_non_matching_files(self, tmp_path):
        (tmp_path / "001_a.sql").write_text("SELECT 1;")
        (tmp_path / "README.md").write_text("hi")
        (tmp_path / "notes.sql").write_text("SELECT 1;")   # 无序号
        (tmp_path / "001_a.sql.bak").write_text("x")
        versions = [v for v, _ in discover_migrations(tmp_path)]
        assert versions == ["001_a.sql"], f"把非迁移文件也当成迁移了: {versions}"

    def test_missing_directory_returns_empty(self, tmp_path):
        assert discover_migrations(tmp_path / "nope") == []


@pytest.mark.asyncio
async def test_010_backfills_conversation_and_topic_trips(trip_pool):
    """The migration labels every pre-existing chat reference as a draft."""
    migration = Path(__file__).resolve().parent.parent / "scripts" / "migrations" / "010_trip_origin.sql"
    statements = split_statements(migration.read_text(encoding="utf-8"))
    assert statements[0].startswith("ALTER TABLE trips")
    backfill = statements[1]

    async with trip_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("INSERT INTO users (user_id) VALUES ('origin-user')")
            for conversation_id in ("c-conv", "c-topic", "c-message"):
                await cur.execute(
                    "INSERT INTO conversations (id, user_id) VALUES (%s, 'origin-user')",
                    (conversation_id,),
                )
            for trip_id in ("t-conv", "t-topic", "t-message", "t-saved"):
                await cur.execute(
                    "INSERT INTO trips "
                    "(trip_id, user_id, title, destinations, status, origin) "
                    "VALUES (%s, 'origin-user', %s, '[]', 'draft', 'saved')",
                    (trip_id, trip_id),
                )
            await cur.execute(
                "UPDATE conversations SET current_trip_id='t-conv' WHERE id='c-conv'"
            )
            await cur.execute(
                "INSERT INTO conversation_topics "
                "(topic_id, conversation_id, user_id, title, trip_id, status) "
                "VALUES ('topic-1', 'c-topic', 'origin-user', '东京', 't-topic', 'active')"
            )
            await cur.execute(
                "INSERT INTO conversation_messages "
                "(conversation_id, user_id, role, content, turn_index, seq, trip_id) "
                "VALUES ('c-message', 'origin-user', 'user', '东京', 1, 0, 't-message')"
            )
            await cur.execute(backfill)
            await cur.execute("SELECT trip_id, origin FROM trips ORDER BY trip_id")
            origins = {row["trip_id"]: row["origin"] for row in await cur.fetchall()}
        await conn.commit()

    assert origins == {
        "t-conv": "topic",
        "t-message": "topic",
        "t-saved": "saved",
        "t-topic": "topic",
    }


def test_index_bounds_stay_below_the_shift():
    """序号上界 + 重排平移量必须仍在列类型范围内。

    重排是"整组平移到高位区、再逐个落位"（见 store.renormalize_*）。如果
    合法序号能大到与平移后的区间重叠、或平移本身把值顶出列宽，MySQL 会报
    "Out of range value"，而那条报错指向一条内部 UPDATE，看不出与"用户把某项
    拖到了第 N 位"的关系。

    这条用例把三处**分散的**事实钉在一起：SQL 列宽（001 迁移）、schema 上界、
    Store 的平移量。它们任何一处单独改动都可能悄悄破坏这个关系，而纯靠注释
    说明是不够的——本仓真的出现过"注释里写着一个并不存在的上界"，所以这里
    选择让代码互相对账，而不是让注释互相背书。

    纯算术，不需要 MySQL，因此**不 gate**。
    """
    import re

    from src.trips import schemas
    from src.trips import store as trip_store

    # 列宽从迁移文件里读，而不是在测试里另写一份常量：
    # 抄一份的话，改了迁移而没改测试，这条用例就会替一个已经不存在的列宽背书。
    sql = (Path(__file__).resolve().parent.parent
           / "scripts" / "migrations" / "001_create_trip_workspace.sql"
           ).read_text(encoding="utf-8")

    assert re.search(r"day_index\s+SMALLINT UNSIGNED", sql), (
        "迁移里 day_index 的列类型变了，本用例的假设需重新核对"
    )
    assert re.search(r"sort_order\s+INT UNSIGNED", sql), (
        "迁移里 sort_order 的列类型变了，本用例的假设需重新核对"
    )

    day_max = 65535            # SMALLINT UNSIGNED
    sort_max = 4294967295      # INT UNSIGNED

    assert schemas.MAX_DAY_INDEX + trip_store._DAY_SHIFT < day_max, (
        f"day_index 上界 {schemas.MAX_DAY_INDEX} + 平移量 "
        f"{trip_store._DAY_SHIFT} 超出 SMALLINT UNSIGNED（{day_max}）"
    )
    assert schemas.MAX_SORT_ORDER + trip_store._SHIFT < sort_max, (
        f"sort_order 上界 {schemas.MAX_SORT_ORDER} + 平移量 "
        f"{trip_store._SHIFT} 超出 INT UNSIGNED（{sort_max}）"
    )
    # 两个区间不能重叠，否则"整组平移"可能撞上另一个合法值。
    assert schemas.MAX_SORT_ORDER < trip_store._SHIFT, (
        "合法 sort_order 与重排临时区重叠，平移可能撞唯一约束"
    )
    assert schemas.MAX_DAY_INDEX < trip_store._DAY_SHIFT, (
        "合法 day_index 与重排临时区重叠，平移可能撞唯一约束"
    )


def test_migration_files_are_idempotent_by_construction():
    """迁移必须能用 `IF NOT EXISTS` 安全重放。

    迁移记录表会挡住重复执行，但**首次执行到一半失败**时（DDL 在 MySQL 里
    隐式提交，无法回滚），版本号不会被记录，下次启动会重跑整份文件。
    那时前半部分的 CREATE TABLE 已经生效——若没写 IF NOT EXISTS，
    重跑必然在第一条上失败，而修复手段只剩"手工删表"。
    """
    path = (Path(__file__).resolve().parent.parent
            / "scripts" / "migrations" / "001_create_trip_workspace.sql")
    text = path.read_text(encoding="utf-8")
    assert text.count("CREATE TABLE IF NOT EXISTS") == text.count("CREATE TABLE"), (
        "所有 CREATE TABLE 都必须带 IF NOT EXISTS"
    )
