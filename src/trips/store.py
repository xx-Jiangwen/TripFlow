"""Trip 工作区的 MySQL 持久化层（Store/Repository）。

依据 docs/technical/TripFlow_Core_Travel_Workspace_Technical_Design.md §3/§4。
本层只做 SQL 与行映射，**不含 HTTP 逻辑，也不做跨资源的业务判断**——
归属校验等放在 Service，因为它需要组合多个 Store 调用。

## 一、排序：为什么用"整组重写"而不是"区间平移"

``itinerary_items`` 上有 ``UNIQUE(day_id, sort_order)``，``itinerary_days`` 上有
``UNIQUE(trip_id, day_index)``，而插入/移动/删除都要改动一组顺序。

难点在于 **MySQL 的唯一约束是逐语句检查的**（InnoDB 没有可延迟约束），
所以"把 3 号挪到 1 号位置、其余后移"不能逐条 UPDATE：改第一条时就会撞上
第二条尚未更新的旧值。

早期写法是"算出要平移的区间、把加号版本与减号版本配对执行"，它**极易写错**：
加号必须配 ``ORDER BY ... DESC``、减号必须配 ``ASC``，配反了只在特定数据形状下
才撞唯一键，表现为偶发报错、极难归因；而且平移量要与列类型匹配——``day_index``
是 ``SMALLINT UNSIGNED``（上限 65535），拿 item 用的 2_000_000 去平移它会直接
越界报错。

现在统一走 ``renormalize_day_sort`` / ``renormalize_trip_days``：**先整组挪到
高位区，再按目标顺序逐个落位**。之所以不可能撞唯一键：落位时新值都在
``[0, n)``，而尚未落位的行都还在 ``>= _SHIFT`` 的高位区，两个区间不相交。
这个论证与数据形状无关，因此不需要"想清楚会不会撞"。

## 二、事务：每条路径都必须结束事务

连接池把连接放回池里之前**不会**替调用方结束事务。一个开着的事务会把
元数据锁（以及行锁）一直带在连接上——症状是**另一个**请求的 DDL/TRUNCATE
卡住不动，排查方向会被引到那条无辜的语句上（实测：``TRUNCATE TABLE trips``
等了 8 秒以上，而持锁的是一条 ``Sleep`` 状态的池内连接）。

所以本模块的写入方法统一是"提交成功才标记 committed，否则退出时回滚"，
读取方法也显式 rollback。见 ``_rollback_quietly``。
"""

from __future__ import annotations

import json
import logging
from datetime import time, timedelta
from typing import Any, Iterable

from src.errors import Conflict, ValidationFailed
from src.trips.ordering import (
    canonical_rows,
    default_append_index,
    is_fixed_flight,
    preserve_fixed_flight_marker,
    renumber_canonical,
    time_seconds,
)

logger = logging.getLogger("tripflow")

# 重排用的临时平移量。安全性依赖两点：
#  1. 送入的序号被 schema 限制在 schemas.MAX_SORT_ORDER 以内（且该类上界
#     由 ``tests/test_trip_service.py::test_index_bounds_stay_below_the_shift``
#     与列宽对齐——改了这里就要同步改那里）；
#  2. 平移到 2_000_000 起，仍在 INT UNSIGNED 上限（4294967295）之内且不与
#     任何合法输入值重叠，因此"整组平移"这一步不可能撞唯一约束。
_SHIFT = 2_000_000

# day_index 在 001 迁移里是 SMALLINT UNSIGNED（上限 65535），因此天的平移量
# 必须小得多。取值约束：schemas.MAX_DAY_INDEX + _DAY_SHIFT < 65535。
_DAY_SHIFT = 30_000


async def _rollback_quietly(conn) -> None:
    """结束连接上的事务（若有）。已提交的连接上是空操作。

    回滚本身的失败不向外抛：此时通常连接已经断开，而真正要报的错是调用方
    那条语句的错——用一个次生异常盖掉它只会让日志更难读。
    """
    try:
        await conn.rollback()
    except Exception as e:  # pragma: no cover - 连接已断时才会走到
        logger.debug("[trips] 回滚失败（连接可能已断开）: %s", e)


def _fetch_row(row: Any) -> dict | None:
    """行映射。``None`` 必须原样返回 ``None``。

    **不要**把它写成 ``dict(row) if row is not None else {}``：返回空字典会让
    上层的 ``if row is None: raise NotFound`` **永远不成立**，于是"不存在"
    "别人的旅行"全都变成返回一个空对象——接口不报 404，越权查别人的数据也
    不报 404，而是静默给出空结果。
    """
    return dict(row) if row is not None else None


def _trip_row(row: dict | None) -> dict | None:
    """Trip 行映射：把 JSON 列解回 Python 列表。

    写入时 ``destinations`` 由 ``json.dumps`` 序列化（Store 不懂领域类型），
    读取时必须对称地解回来。少这一步，接口返回的是字符串
    ``'["东京", "大阪"]'`` 而不是数组，而响应模型声明的是 ``list[str]``——
    校验失败或字段静默错型，客户端拿到的东西和契约不一致。
    """
    if row is None:
        return None
    out = dict(row)
    raw = out.get("destinations")
    if isinstance(raw, (str, bytes, bytearray)):
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            # 落库值不可解析说明有别的写入方绕过本层。如实降级成空列表并记日志，
            # 而不是让整个列表接口 500。
            logger.warning("[trips] destinations 不是合法 JSON，按空列表处理")
            parsed = []
        out["destinations"] = parsed if isinstance(parsed, list) else []
    return out


def _time_text(value: Any) -> str | None:
    """Normalize MySQL ``TIME`` values to the API's HH:MM[:SS] contract.

    aiomysql returns MySQL TIME columns as ``datetime.timedelta``. Pydantic's
    response validation rejects that value for a ``time`` field, turning a
    successful read into HTTP 500. The store owns row mapping, so normalize it
    once here instead of exposing backend-driver types to the HTTP layer.
    """
    if value is None:
        return None
    if isinstance(value, timedelta):
        total = int(value.total_seconds())
        if total < 0 or total >= 86_400:
            raise ValueError("itinerary time is outside a single day")
        hours, remainder = divmod(total, 3_600)
        minutes, seconds = divmod(remainder, 60)
    elif isinstance(value, time):
        hours, minutes, seconds = value.hour, value.minute, value.second
    elif isinstance(value, str):
        try:
            parsed = time.fromisoformat(value)
        except ValueError:
            return value
        hours, minutes, seconds = parsed.hour, parsed.minute, parsed.second
    else:
        return str(value)
    suffix = f":{seconds:02d}" if seconds else ""
    return f"{hours:02d}:{minutes:02d}{suffix}"


def _time_seconds(value: Any) -> int | None:
    """Backward-compatible local alias for the shared clock normalizer."""
    return time_seconds(value)


def _seconds_text(value: int) -> str:
    hours, remainder = divmod(value, 3_600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def _item_row(row: dict | None) -> dict | None:
    if row is None:
        return None
    out = dict(row)
    out["start_time"] = _time_text(out.get("start_time"))
    out["end_time"] = _time_text(out.get("end_time"))
    return out


class TripStore:
    """Trip 及其子资源的 SQL 访问。所有方法都是协程。

    连接池由调用方注入并负责生命周期（FastAPI lifespan 创建/关闭）。
    **不要每个请求建池**：技术稿 §12 把它列为已知风险，代价是每次请求一次
    完整的 TCP 握手 + 认证 + 服务端线程分配。
    """

    def __init__(self, pool) -> None:
        self.pool = pool

    # ------------------------------------------------------------------
    # 通用
    # ------------------------------------------------------------------

    async def _fetchone(self, sql: str, args: Iterable = ()) -> dict | None:
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    return await self._fetch_on(cur, sql, args)
            finally:
                # 读也要结束事务：池不会替你结束，留在连接上的读事务会把
                # SHARED_READ 元数据锁带回去，让无关的 DDL/TRUNCATE 卡住。
                await _rollback_quietly(conn)

    async def _fetchall(self, sql: str, args: Iterable = ()) -> list[dict]:
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    await cur.execute(sql, tuple(args))
                    return [dict(r) for r in await cur.fetchall()]
            finally:
                await _rollback_quietly(conn)

    @staticmethod
    async def _fetch_on(cur, sql: str, args: Iterable = ()) -> dict | None:
        """在**已有游标**上取一行。

        写事务内部要用它，而不是 ``_fetchone``——后者会再从池里取一条连接，
        在事务中途多占一条连接（最坏情况把池取空后自己等自己）。
        """
        await cur.execute(sql, tuple(args))
        return _fetch_row(await cur.fetchone())

    async def _execute(self, sql: str, args: Iterable = ()) -> int:
        """单语句执行，返回受影响行数。单语句本身即原子，不需要显式事务。"""
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    await cur.execute(sql, tuple(args))
                    n = cur.rowcount
                await conn.commit()
                return n
            finally:
                await _rollback_quietly(conn)

    async def create_itinerary_bundle(
        self,
        *,
        trip_id: str,
        user_id: str,
        trip_data: dict[str, Any],
        days: list[dict[str, Any]],
    ) -> bool:
        """Insert one saved itinerary atomically.

        Artifact saving used to call create_trip/day/item separately. A bad
        item halfway through then left an observable partial trip. This method
        keeps every parent and child in one transaction and writes canonical
        ``sort_order`` values directly.
        """
        committed = False
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "INSERT INTO trips (trip_id, user_id, title, destinations, "
                        "start_date, end_date, notes, origin, version) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,'saved',1)",
                        (
                            trip_id,
                            user_id,
                            trip_data["title"],
                            json.dumps(
                                trip_data.get("destinations") or [],
                                ensure_ascii=False,
                            ),
                            trip_data.get("start_date"),
                            trip_data.get("end_date"),
                            trip_data.get("notes"),
                        ),
                    )
                    for day in days:
                        day_data = day["data"]
                        day_id = day["day_id"]
                        await cur.execute(
                            "INSERT INTO itinerary_days "
                            "(day_id, trip_id, day_date, day_index, notes, version) "
                            "VALUES (%s,%s,%s,%s,%s,1)",
                            (
                                day_id,
                                trip_id,
                                day_data.get("day_date"),
                                day_data["day_index"],
                                day_data.get("notes"),
                            ),
                        )
                        by_id = {
                            item["item_id"]: item for item in day["items"]
                        }
                        ordered = canonical_rows([
                            {
                                "item_id": item["item_id"],
                                "start_time": item["data"].get("start_time"),
                            }
                            for item in day["items"]
                        ])
                        for position, ordered_row in enumerate(ordered):
                            item = by_id[ordered_row["item_id"]]
                            await self._insert_bundle_item(
                                cur, trip_id, day_id, item, position,
                            )
                await conn.commit()
                committed = True
            finally:
                if not committed:
                    await _rollback_quietly(conn)
        return True

    @staticmethod
    async def _insert_bundle_item(
        cur, trip_id: str, day_id: str, item: dict[str, Any], position: int,
    ) -> None:
        data = item["data"]
        await cur.execute(
            "INSERT INTO itinerary_items "
            "(item_id, trip_id, day_id, item_type, title, start_time, end_time, "
            "duration_min, place_name, address, lat, lng, notes, sort_order) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                item["item_id"],
                trip_id,
                day_id,
                data.get("item_type") or "note",
                data["title"],
                data.get("start_time"),
                data.get("end_time"),
                data.get("duration_min"),
                data.get("place_name"),
                data.get("address"),
                data.get("lat"),
                data.get("lng"),
                data.get("notes"),
                position,
            ),
        )

    # ------------------------------------------------------------------
    # Trip
    # ------------------------------------------------------------------

    async def create_trip(self, *, trip_id: str, user_id: str, data: dict) -> dict:
        await self._execute(
            "INSERT INTO trips (trip_id, user_id, title, destinations, "
            "start_date, end_date, notes, origin, version) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,'saved',1)",
            (
                trip_id, user_id, data["title"],
                json.dumps(data.get("destinations") or [], ensure_ascii=False),
                data.get("start_date"), data.get("end_date"),
                data.get("notes"),
            ),
        )
        return await self.get_trip(trip_id, user_id)

    async def list_trips(self, user_id: str) -> list[dict]:
        rows = await self._fetchall(
            "SELECT * FROM trips WHERE user_id=%s AND archived_at IS NULL "
            "ORDER BY updated_at DESC",
            (user_id,),
        )
        return [_trip_row(r) for r in rows]

    async def get_trip(self, trip_id: str, user_id: str) -> dict | None:
        # 归属写进 WHERE 而不是取出来再比对：让"别人的旅行"在 SQL 层就查不到，
        # 不依赖调用方记得做那次比较。
        return _trip_row(await self._fetchone(
            "SELECT * FROM trips WHERE trip_id=%s AND user_id=%s "
            "AND archived_at IS NULL",
            (trip_id, user_id),
        ))

    async def update_trip(self, *, trip_id: str, user_id: str, fields: dict,
                          expected_version: int) -> dict | None:
        """带乐观锁的部分更新。``fields`` 只含要改的列。

        版本不匹配返回 ``None``（由 Service 翻成 VersionConflict）——
        Store 不抛领域错误，它只回答"改到了没有"。
        """
        if not fields:
            # 没有任何字段要改时不能拼出 "SET " 这种非法 SQL。
            # 但**仍要校验版本**：客户端提交一个过期版本、恰巧没改任何东西，
            # 也应该收到 409 而不是 200，否则它会以为自己的基点是新的。
            row = await self._fetchone(
                "SELECT version FROM trips WHERE trip_id=%s AND user_id=%s "
                "AND archived_at IS NULL",
                (trip_id, user_id),
            )
            if row is None or row["version"] != expected_version:
                return None
            return await self.get_trip(trip_id, user_id)

        sets, args = [], []
        for col, val in fields.items():
            sets.append(f"{col}=%s")
            args.append(val)
        args.extend([trip_id, user_id, expected_version])
        n = await self._execute(
            f"UPDATE trips SET {', '.join(sets)}, version=version+1 "
            "WHERE trip_id=%s AND user_id=%s AND version=%s AND archived_at IS NULL",
            args,
        )
        if n == 0:
            return None
        return await self.get_trip(trip_id, user_id)

    async def archive_trip(self, *, trip_id: str, user_id: str,
                           expected_version: int) -> bool:
        """软删除。

        首期选软删除而非级联硬删：误删一趟旅行会连带丢掉它的全部行程与
        资料，那是不可恢复的。归档后所有读取接口都看不到它（WHERE 子句
        里统一带 ``archived_at IS NULL``）。
        """
        n = await self._execute(
            "UPDATE trips SET archived_at=CURRENT_TIMESTAMP(3), version=version+1 "
            "WHERE trip_id=%s AND user_id=%s AND version=%s AND archived_at IS NULL",
            (trip_id, user_id, expected_version),
        )
        return n > 0

    async def last_planned_day(self, trip_id: str):
        row = await self._fetchone(
            "SELECT MAX(day_date) AS last_day FROM itinerary_days WHERE trip_id=%s",
            (trip_id,),
        )
        return (row or {}).get("last_day")

    async def trip_exists(self, trip_id: str, user_id: str) -> bool:
        return await self.get_trip(trip_id, user_id) is not None

    # ------------------------------------------------------------------
    # Day
    # ------------------------------------------------------------------

    async def list_days(self, trip_id: str) -> list[dict]:
        return await self._fetchall(
            "SELECT * FROM itinerary_days WHERE trip_id=%s ORDER BY day_index ASC",
            (trip_id,),
        )

    async def get_day(self, day_id: str, trip_id: str) -> dict | None:
        return await self._fetchone(
            "SELECT * FROM itinerary_days WHERE day_id=%s AND trip_id=%s",
            (day_id, trip_id),
        )

    @staticmethod
    async def _day_ids(cur, trip_id: str) -> list[str]:
        """按当前 day_index 取有序的 day_id 列表。"""
        await cur.execute(
            "SELECT day_id FROM itinerary_days WHERE trip_id=%s ORDER BY day_index ASC",
            (trip_id,),
        )
        return [r["day_id"] for r in await cur.fetchall()]

    @staticmethod
    async def renormalize_trip_days(cur, trip_id: str,
                                    ordered_ids: list[str]) -> None:
        """把 ``ordered_ids`` 的顺序写成 day_index = 1..n。

        两阶段：先整组平移到高位区（``ORDER BY day_index DESC``，每行的新值都
        落在尚未占用的区间），再逐个落位。落位时新值在 ``1..n``、未落位的行
        都在 ``>= _DAY_SHIFT``，两个区间不相交，因此**不存在**撞
        ``UNIQUE(trip_id, day_index)`` 的可能——这个论证与数据形状无关。
        """
        if not ordered_ids:
            return
        await cur.execute(
            "UPDATE itinerary_days SET day_index=day_index+%s "
            "WHERE trip_id=%s ORDER BY day_index DESC",
            (_DAY_SHIFT, trip_id),
        )
        for pos, day_id in enumerate(ordered_ids, start=1):
            await cur.execute(
                "UPDATE itinerary_days SET day_index=%s "
                "WHERE day_id=%s AND trip_id=%s",
                (pos, day_id, trip_id),
            )

    async def create_day(self, *, day_id: str, trip_id: str, data: dict) -> dict:
        """创建一天。``day_index`` 不传则追加到末尾。"""
        committed = False
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    ids = await self._day_ids(cur, trip_id)
                    idx = data.get("day_index")
                    if idx is None:
                        idx = len(ids) + 1
                    if idx < 1 or idx > len(ids) + 1:
                        raise Conflict(
                            f"day_index {idx} 超出范围（当前 {len(ids)} 天，"
                            f"可选 1..{len(ids) + 1}）",
                            details={"max_day_index": len(ids) + 1},
                        )
                    await cur.execute(
                        "INSERT INTO itinerary_days (day_id, trip_id, day_date, "
                        "day_index, notes, version) VALUES (%s,%s,%s,%s,%s,1)",
                        # 先落在高位区，随后的 renormalize 会把整组写成 1..n。
                        # 直接插在 idx 上会与"当前占着 idx 的那天"撞唯一键。
                        (day_id, trip_id, data.get("day_date"), _DAY_SHIFT,
                         data.get("notes")),
                    )
                    ids.insert(idx - 1, day_id)
                    await self.renormalize_trip_days(cur, trip_id, ids)
                await conn.commit()
                committed = True
            finally:
                if not committed:
                    await _rollback_quietly(conn)
        return await self.get_day(day_id, trip_id)

    async def update_day(self, *, day_id: str, trip_id: str, fields: dict,
                         expected_version: int | None) -> dict | None:
        """更新日期/备注，或把这一天移动到新的 day_index。"""
        move_to = fields.pop("day_index", None)
        committed = False
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    row = await self._fetch_on(
                        cur,
                        "SELECT day_index, version FROM itinerary_days "
                        "WHERE day_id=%s AND trip_id=%s",
                        (day_id, trip_id),
                    )
                    if row is None:
                        return None
                    if expected_version is not None and row["version"] != expected_version:
                        return None

                    moved = False
                    if move_to is not None:
                        ids = await self._day_ids(cur, trip_id)
                        if day_id not in ids:
                            return None
                        cur_pos = ids.index(day_id) + 1        # 1 起的当前位置
                        if move_to < 1 or move_to > len(ids):
                            raise Conflict(
                                f"day_index {move_to} 超出范围（1..{len(ids)}）",
                                details={"max_day_index": len(ids)},
                            )
                        if move_to != cur_pos:
                            ids.remove(day_id)
                            ids.insert(move_to - 1, day_id)
                            await self.renormalize_trip_days(cur, trip_id, ids)
                            moved = True

                    # 位置变化也算一次修改（顺序是用户可见的状态），因此同样 +1；
                    # 只有位置没变且没有字段要改时才什么都不做。
                    if fields:
                        sets, args = [], []
                        for col, val in fields.items():
                            sets.append(f"{col}=%s")
                            args.append(val)
                        args.extend([day_id, trip_id])
                        await cur.execute(
                            f"UPDATE itinerary_days SET {', '.join(sets)}, "
                            "version=version+1 WHERE day_id=%s AND trip_id=%s",
                            tuple(args),
                        )
                    elif moved:
                        await cur.execute(
                            "UPDATE itinerary_days SET version=version+1 "
                            "WHERE day_id=%s AND trip_id=%s",
                            (day_id, trip_id),
                        )
                await conn.commit()
                committed = True
            finally:
                if not committed:
                    await _rollback_quietly(conn)
        return await self.get_day(day_id, trip_id)

    async def delete_day(self, *, day_id: str, trip_id: str,
                         expected_version: int | None) -> bool:
        """删除一天及其全部项目，并把其后各天的 day_index 补位。

        级联行为在 API 文档中已明确（技术稿 §5.2）：项目随日删除。
        挂在被删日之上的**资料不删**，只解除关联（见 001 迁移里
        ``fk_docs_day ON DELETE SET NULL`` 的注释）。
        """
        committed = False
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    row = await self._fetch_on(
                        cur,
                        "SELECT version FROM itinerary_days "
                        "WHERE day_id=%s AND trip_id=%s",
                        (day_id, trip_id),
                    )
                    if row is None:
                        return False
                    if expected_version is not None and row["version"] != expected_version:
                        return False
                    await cur.execute(
                        "DELETE FROM itinerary_days WHERE day_id=%s AND trip_id=%s",
                        (day_id, trip_id),
                    )
                    # 删除后重编号：留空洞会让"追加到末尾"算出偏大的序号。
                    ids = await self._day_ids(cur, trip_id)
                    await self.renormalize_trip_days(cur, trip_id, ids)
                await conn.commit()
                committed = True
            finally:
                if not committed:
                    await _rollback_quietly(conn)
        return True

    # ------------------------------------------------------------------
    # Item
    # ------------------------------------------------------------------

    async def list_items(self, trip_id: str, day_id: str | None = None) -> list[dict]:
        if day_id:
            rows = await self._fetchall(
                "SELECT * FROM itinerary_items WHERE trip_id=%s AND day_id=%s "
                "ORDER BY sort_order ASC, item_id ASC",
                (trip_id, day_id),
            )
        else:
            rows = await self._fetchall(
                "SELECT * FROM itinerary_items WHERE trip_id=%s "
                "ORDER BY day_id ASC, sort_order ASC, item_id ASC",
                (trip_id,),
            )
        by_day: dict[str, list[dict]] = {}
        for row in rows:
            mapped = _item_row(row)
            if mapped is not None:
                by_day.setdefault(mapped["day_id"], []).append(mapped)
        # Legacy rows may still be physically out of chronological order until
        # an operator runs the audited backfill. Reads expose the canonical view
        # without changing the database; canonical-aware writes persist it.
        return [
            row
            for day_rows in by_day.values()
            for row in renumber_canonical(day_rows)
        ]

    async def get_item(self, item_id: str, trip_id: str) -> dict | None:
        return _item_row(await self._fetchone(
            "SELECT * FROM itinerary_items WHERE item_id=%s AND trip_id=%s",
            (item_id, trip_id),
        ))

    @staticmethod
    async def _item_ids(cur, day_id: str) -> list[str]:
        """按当前 sort_order 取有序的 item_id 列表。"""
        await cur.execute(
            "SELECT item_id FROM itinerary_items WHERE day_id=%s "
            "ORDER BY sort_order ASC, item_id ASC",
            (day_id,),
        )
        return [r["item_id"] for r in await cur.fetchall()]

    @staticmethod
    async def _lock_day_rows(cur, day_id: str, trip_id: str) -> list[dict]:
        """Lock one day and return its current persisted order."""
        await cur.execute(
            "SELECT * FROM itinerary_items "
            "WHERE day_id=%s AND trip_id=%s "
            "ORDER BY sort_order ASC, item_id ASC FOR UPDATE",
            (day_id, trip_id),
        )
        return [dict(row) for row in await cur.fetchall()]

    @staticmethod
    async def _canonicalize_locked_day(cur, day_id: str,
                                       rows: list[dict]) -> None:
        """Persist the canonical order of a day already locked by this txn."""
        await TripStore.renormalize_day_sort(
            cur, day_id, [row["item_id"] for row in canonical_rows(rows)],
        )

    @staticmethod
    async def renormalize_day_sort(cur, day_id: str,
                                   ordered_ids: list[str]) -> None:
        """把 ``ordered_ids`` 的顺序写成 sort_order = 0..n-1。

        两阶段：先整组平移到高位区（``ORDER BY sort_order DESC``），再逐个
        落位。落位时新值在 ``[0, n)``、未落位的行都在 ``>= _SHIFT``，两个
        区间不相交，因此不可能撞 ``UNIQUE(day_id, sort_order)``。

        实现"重排"时用它，而不是"算出要平移的区间再配对加减"：后者要求
        加号配 DESC、减号配 ASC，方向配反只在特定数据形状下才报唯一键冲突，
        是最难归因的一类偶发缺陷。

        **不连带改 version**：被顺带挪动的其他项目不是用户改的那个对象，
        提升它们的 version 会让别的客户端凭旧版本号提交时莫名其妙收到 409。
        代价是"重排本身不受乐观锁保护"（顺序是当日共享状态，逐项目版本号
        本来也保护不了它），这是有意的取舍。
        """
        if not ordered_ids:
            return
        await cur.execute(
            "UPDATE itinerary_items SET sort_order=sort_order+%s "
            "WHERE day_id=%s ORDER BY sort_order DESC",
            (_SHIFT, day_id),
        )
        for pos, item_id in enumerate(ordered_ids):
            await cur.execute(
                "UPDATE itinerary_items SET sort_order=%s "
                "WHERE item_id=%s AND day_id=%s",
                (pos, item_id, day_id),
            )

    async def create_item(self, *, item_id: str, trip_id: str, day_id: str,
                          data: dict) -> dict | None:
        """Create an item and persist its canonical timeline position.

        The proposed insertion establishes the new T/U slot pattern. Timed
        items then fill T slots by clock; untimed items keep their proposed
        relative placement.
        """
        committed = False
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    # 归属校验：day 必须属于该 trip。放在事务内，避免校验与
                    # 写入之间被另一个请求删掉这一天（TOCTOU）。
                    if await self._fetch_on(
                        cur,
                        "SELECT day_id FROM itinerary_days "
                        "WHERE day_id=%s AND trip_id=%s",
                        (day_id, trip_id),
                    ) is None:
                        return None
                    rows = await self._lock_day_rows(cur, day_id, trip_id)
                    ids = [row["item_id"] for row in rows]
                    explicit_pos = data.get("sort_order")
                    if explicit_pos is not None and explicit_pos > len(ids):
                        raise Conflict(
                            f"sort_order {explicit_pos} 超出范围（当日可插入 0..{len(ids)}）",
                            details={"max_sort_order": len(ids)},
                        )
                    pos = (
                        default_append_index(rows, data.get("start_time"))
                        if explicit_pos is None
                        else explicit_pos
                    )
                    cols = ["item_id", "trip_id", "day_id", "item_type", "title",
                            "start_time", "end_time", "duration_min", "place_name",
                            "address", "lat", "lng", "notes", "sort_order"]
                    vals = [item_id, trip_id, day_id,
                            data.get("item_type") or "note", data["title"],
                            data.get("start_time"), data.get("end_time"),
                            data.get("duration_min"), data.get("place_name"),
                            data.get("address"), data.get("lat"), data.get("lng"),
                            data.get("notes"),
                            # 临时高位；落位由 renormalize_day_sort 统一做。
                            _SHIFT]
                    await cur.execute(
                        f"INSERT INTO itinerary_items ({', '.join(cols)}) "
                        f"VALUES ({', '.join(['%s'] * len(cols))})",
                        tuple(vals),
                    )
                    inserted = {
                        "item_id": item_id,
                        "start_time": data.get("start_time"),
                        "sort_order": _SHIFT,
                    }
                    intended = list(rows)
                    intended.insert(pos, inserted)
                    await self.renormalize_day_sort(
                        cur, day_id,
                        [row["item_id"] for row in canonical_rows(intended)],
                    )
                await conn.commit()
                committed = True
            finally:
                if not committed:
                    await _rollback_quietly(conn)
        return await self.get_item(item_id, trip_id)

    async def update_item(self, *, item_id: str, trip_id: str, fields: dict,
                          expected_version: int | None) -> dict | None:
        """Update fields and persist the day's canonical timeline order.

        ``sort_order`` remains accepted for older clients. It can insert an
        untimed item into any slot, but timed items still fill T slots by clock.
        """
        new_sort = fields.pop("sort_order", None)
        committed = False
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    located = await self._fetch_on(
                        cur,
                        "SELECT day_id FROM itinerary_items "
                        "WHERE item_id=%s AND trip_id=%s",
                        (item_id, trip_id),
                    )
                    if located is None:
                        return None
                    rows = await self._lock_day_rows(
                        cur, located["day_id"], trip_id,
                    )
                    row = next(
                        (entry for entry in rows if entry["item_id"] == item_id),
                        None,
                    )
                    if row is None:
                        return None
                    if new_sort is not None and is_fixed_flight(row):
                        raise ValidationFailed(
                            "固定航班不能调整顺序",
                            details={"reason": "confirmed_flight_is_fixed"},
                        )
                    if expected_version is not None and row["version"] != expected_version:
                        return None
                    if "notes" in fields and is_fixed_flight(row):
                        fields["notes"] = preserve_fixed_flight_marker(
                            row, fields["notes"],
                        )
                    old_sort = row["sort_order"]

                    if fields:
                        sets, args = [], []
                        for col, val in fields.items():
                            sets.append(f"{col}=%s")
                            args.append(val)
                        args.extend([item_id, trip_id])
                        await cur.execute(
                            f"UPDATE itinerary_items SET {', '.join(sets)}, "
                            "version=version+1 WHERE item_id=%s AND trip_id=%s",
                            tuple(args),
                        )
                    else:
                        await cur.execute(
                            "UPDATE itinerary_items SET version=version+1 "
                            "WHERE item_id=%s AND trip_id=%s",
                            (item_id, trip_id),
                        )

                    updated = dict(row)
                    updated.update(fields)
                    updated["version"] = int(row["version"]) + 1
                    ordered_rows = list(rows)
                    current_pos = next(
                        index for index, entry in enumerate(ordered_rows)
                        if entry["item_id"] == item_id
                    )
                    ordered_rows[current_pos] = updated
                    if new_sort is not None and new_sort != old_sort:
                        ordered_rows.pop(current_pos)
                        # Out-of-range positions from stale clients clamp to the
                        # end, matching the old drag-to-end compatibility rule.
                        want = min(new_sort, len(ordered_rows))
                        ordered_rows.insert(want, updated)
                    await self._canonicalize_locked_day(
                        cur, located["day_id"], ordered_rows,
                    )
                await conn.commit()
                committed = True
            finally:
                if not committed:
                    await _rollback_quietly(conn)
        return await self.get_item(item_id, trip_id)

    async def reorder_adjacent(
        self, *, item_id: str, trip_id: str, direction: str,
        neighbor_item_id: str, expected_version: int,
        neighbor_expected_version: int,
    ) -> list[dict] | None:
        """同一日内与相邻项目交换位置，并按其时间锚点执行方案 A。

        两项都有有效开始时间时，交换条目位置与开始时间槽；每个项目保留
        自身 ``duration_min``，已有 ``end_time`` 按该项目开始时间的位移作
        当日取模平移，因此区间跨度不变。两者都无时间或只有一项有时间时，
        仅交换 T/U 槽位，不修改任何时间字段。固定航班不能参与交换。

        当天全部项目按固定顺序加 ``FOR UPDATE``，让并发重排串行化；两项版本
        在同一锁内校验，因此 409 前不会留下时间或顺序的部分更新。
        """
        committed = False
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    located = await self._fetch_on(
                        cur,
                        "SELECT day_id FROM itinerary_items "
                        "WHERE item_id=%s AND trip_id=%s",
                        (item_id, trip_id),
                    )
                    if located is None:
                        return None

                    rows = await self._lock_day_rows(
                        cur, located["day_id"], trip_id,
                    )
                    ids = [row["item_id"] for row in rows]
                    if item_id not in ids:
                        # 初次定位到锁定之间，项目可能已被删除或移到其他日。
                        return None

                    current_pos = ids.index(item_id)
                    current = rows[current_pos]
                    if is_fixed_flight(current):
                        raise ValidationFailed(
                            "固定航班不能调整顺序",
                            details={"reason": "confirmed_flight_is_fixed"},
                        )
                    target_pos = current_pos - 1 if direction == "up" else current_pos + 1
                    if target_pos < 0 or target_pos >= len(rows):
                        edge = "前" if direction == "up" else "后"
                        raise ValidationFailed(
                            f"当前项目已经是当天第{edge}一项，无法继续移动"
                        )

                    neighbor = rows[target_pos]
                    if neighbor["item_id"] != neighbor_item_id:
                        raise Conflict(
                            "相邻项目已变化，请刷新后重试",
                            details={
                                "expected_neighbor_item_id": neighbor_item_id,
                                "actual_neighbor_item_id": neighbor["item_id"],
                            },
                        )
                    if is_fixed_flight(neighbor):
                        raise ValidationFailed(
                            "固定航班不能调整顺序",
                            details={"reason": "confirmed_flight_is_fixed"},
                        )
                    if (
                        current["version"] != expected_version
                        or neighbor["version"] != neighbor_expected_version
                    ):
                        raise Conflict("该项目或相邻项目已被更新，请刷新后重试")

                    current_start = _time_seconds(current.get("start_time"))
                    neighbor_start = _time_seconds(neighbor.get("start_time"))
                    ordered_rows = list(rows)
                    ordered_rows[current_pos], ordered_rows[target_pos] = (
                        ordered_rows[target_pos],
                        ordered_rows[current_pos],
                    )
                    current_time_changed = False
                    if current_start is not None and neighbor_start is not None:
                        # 两个开始时间互换；end 用各自 start 的模 24 小时位移平移。
                        current_delta = (neighbor_start - current_start) % 86_400
                        neighbor_delta = (current_start - neighbor_start) % 86_400
                        current_fields: dict[str, Any] = {
                            "start_time": _seconds_text(neighbor_start),
                        }
                        neighbor_fields: dict[str, Any] = {
                            "start_time": _seconds_text(current_start),
                        }
                        current_end = _time_seconds(current.get("end_time"))
                        neighbor_end = _time_seconds(neighbor.get("end_time"))
                        if current_end is not None:
                            current_fields["end_time"] = _seconds_text(
                                (current_end + current_delta) % 86_400
                            )
                        if neighbor_end is not None:
                            neighbor_fields["end_time"] = _seconds_text(
                                (neighbor_end + neighbor_delta) % 86_400
                            )

                        for row, fields in (
                            (current, current_fields),
                            (neighbor, neighbor_fields),
                        ):
                            changed = any(
                                _time_seconds(fields[column])
                                != _time_seconds(row.get(column))
                                for column in fields
                            )
                            if not changed:
                                continue
                            if row["item_id"] == item_id:
                                current_time_changed = True
                            position = next(
                                index for index, entry in enumerate(ordered_rows)
                                if entry["item_id"] == row["item_id"]
                            )
                            updated = dict(ordered_rows[position])
                            updated.update(fields)
                            updated["version"] = int(row["version"]) + 1
                            ordered_rows[position] = updated
                            sets = [f"{column}=%s" for column in fields]
                            args = [*fields.values(), row["item_id"], trip_id]
                            await cur.execute(
                                f"UPDATE itinerary_items SET {', '.join(sets)}, "
                                "version=version+1 WHERE item_id=%s AND trip_id=%s",
                                tuple(args),
                            )

                    # 被移动项始终因本次动作提升版本。邻居只有在时间实际变化时
                    # 才在上面的字段更新中提升；纯顺序变化沿用 renormalize 约定。
                    if not current_time_changed:
                        await cur.execute(
                            "UPDATE itinerary_items SET version=version+1 "
                            "WHERE item_id=%s AND trip_id=%s",
                            (item_id, trip_id),
                        )
                        position = next(
                            index for index, entry in enumerate(ordered_rows)
                            if entry["item_id"] == item_id
                        )
                        updated = dict(ordered_rows[position])
                        updated["version"] = int(current["version"]) + 1
                        ordered_rows[position] = updated
                    await self._canonicalize_locked_day(
                        cur, located["day_id"], ordered_rows,
                    )
                await conn.commit()
                committed = True
            finally:
                if not committed:
                    await _rollback_quietly(conn)

        updated = []
        for updated_id in (neighbor_item_id, item_id):
            row = await self.get_item(updated_id, trip_id)
            if row is not None:
                updated.append(row)
        return sorted(
            updated,
            key=lambda row: (row["sort_order"], row["item_id"]),
        )

    async def delete_item(self, *, item_id: str, trip_id: str,
                          expected_version: int | None) -> bool:
        committed = False
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    located = await self._fetch_on(
                        cur,
                        "SELECT day_id FROM itinerary_items "
                        "WHERE item_id=%s AND trip_id=%s",
                        (item_id, trip_id),
                    )
                    if located is None:
                        return False
                    rows = await self._lock_day_rows(
                        cur, located["day_id"], trip_id,
                    )
                    row = next(
                        (entry for entry in rows if entry["item_id"] == item_id),
                        None,
                    )
                    if row is None:
                        return False
                    if expected_version is not None and row["version"] != expected_version:
                        return False
                    await cur.execute(
                        "DELETE FROM itinerary_items WHERE item_id=%s AND trip_id=%s",
                        (item_id, trip_id),
                    )
                    remaining = [
                        entry for entry in rows if entry["item_id"] != item_id
                    ]
                    await self._canonicalize_locked_day(
                        cur, located["day_id"], remaining,
                    )
                await conn.commit()
                committed = True
            finally:
                if not committed:
                    await _rollback_quietly(conn)
        return True

    async def move_item(self, *, item_id: str, trip_id: str, target_day_id: str,
                        position: int | None) -> dict | None:
        """Move an item and persist canonical order on source/target days.

        ``position`` establishes the destination's proposed T/U slot pattern;
        timed items then fill T slots by clock. Fixed flights cannot move.
        """
        committed = False
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    item = await self._fetch_on(
                        cur,
                        "SELECT day_id FROM itinerary_items "
                        "WHERE item_id=%s AND trip_id=%s",
                        (item_id, trip_id),
                    )
                    if item is None:
                        return None
                    if await self._fetch_on(
                        cur,
                        "SELECT day_id FROM itinerary_days "
                        "WHERE day_id=%s AND trip_id=%s",
                        (target_day_id, trip_id),
                    ) is None:
                        return None

                    src_day = item["day_id"]
                    locked: dict[str, list[dict]] = {}
                    for day_id in sorted({src_day, target_day_id}):
                        locked[day_id] = await self._lock_day_rows(
                            cur, day_id, trip_id,
                        )
                    source_rows = locked[src_day]
                    moved_row = next(
                        (entry for entry in source_rows if entry["item_id"] == item_id),
                        None,
                    )
                    if moved_row is None:
                        return None
                    if is_fixed_flight(moved_row):
                        raise ValidationFailed(
                            "固定航班不能移动",
                            details={"reason": "confirmed_flight_is_fixed"},
                        )
                    updated = dict(moved_row)
                    updated["version"] = int(moved_row["version"]) + 1

                    if target_day_id == src_day:
                        await cur.execute(
                            "UPDATE itinerary_items SET version=version+1 "
                            "WHERE item_id=%s AND trip_id=%s",
                            (item_id, trip_id),
                        )
                        intended = list(source_rows)
                        current_pos = next(
                            index for index, entry in enumerate(intended)
                            if entry["item_id"] == item_id
                        )
                        intended[current_pos] = updated
                        intended.pop(current_pos)
                        want = (
                            default_append_index(
                                intended, updated.get("start_time"),
                            )
                            if position is None
                            else min(position, len(intended))
                        )
                        intended.insert(want, updated)
                        await self._canonicalize_locked_day(
                            cur, src_day, intended,
                        )
                    else:
                        # 跨日：先落到目标日的高位区。直接带着来源日的
                        # sort_order 换 day_id 会撞目标日已有的 0..m-1。
                        await cur.execute(
                            "UPDATE itinerary_items SET day_id=%s, sort_order=%s, "
                            "version=version+1 WHERE item_id=%s AND trip_id=%s",
                            (target_day_id, _SHIFT, item_id, trip_id),
                        )
                        updated["day_id"] = target_day_id
                        intended_target = list(locked[target_day_id])
                        want = (
                            default_append_index(
                                intended_target, updated.get("start_time"),
                            )
                            if position is None
                            else min(position, len(intended_target))
                        )
                        intended_target.insert(want, updated)
                        await self._canonicalize_locked_day(
                            cur, target_day_id, intended_target,
                        )
                        remaining_source = [
                            entry for entry in source_rows
                            if entry["item_id"] != item_id
                        ]
                        await self._canonicalize_locked_day(
                            cur, src_day, remaining_source,
                        )
                await conn.commit()
                committed = True
            finally:
                if not committed:
                    await _rollback_quietly(conn)
        return await self.get_item(item_id, trip_id)

    # ------------------------------------------------------------------
    # TravelDocument
    # ------------------------------------------------------------------

    async def list_documents(self, trip_id: str, *, category: str | None = None,
                             day_id: str | None = None,
                             mask_confirmation: bool = True) -> list[dict]:
        """按 Trip 列出资料，可按分类/日期筛选。

        ``mask_confirmation`` 默认 True：确认号是敏感字段，列表接口不回显
        （技术稿 §12「资料字段含订单确认码 → 响应仅返回必要字段」）。
        单条详情才取真实值。
        """
        sql = "SELECT * FROM travel_documents WHERE trip_id=%s"
        args: list[Any] = [trip_id]
        if category:
            sql += " AND category=%s"
            args.append(category)
        if day_id:
            sql += " AND day_id=%s"
            args.append(day_id)
        sql += " ORDER BY COALESCE(event_start, created_at) ASC, created_at ASC"
        rows = await self._fetchall(sql, args)
        if mask_confirmation:
            for r in rows:
                r["confirmation_code"] = None
        return rows

    async def get_document(self, document_id: str, trip_id: str) -> dict | None:
        return await self._fetchone(
            "SELECT * FROM travel_documents WHERE document_id=%s AND trip_id=%s",
            (document_id, trip_id),
        )

    async def count_documents(self, trip_id: str) -> int:
        row = await self._fetchone(
            "SELECT COUNT(*) AS c FROM travel_documents WHERE trip_id=%s", (trip_id,)
        )
        return int(row["c"]) if row else 0

    async def create_document(self, *, document_id: str, trip_id: str,
                              data: dict) -> dict | None:
        committed = False
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    # 可选关联的归属校验：day/item 若存在，必须属于同一个 Trip。
                    # 这是技术稿 §4.1「引用的子对象必须属于同一个 Trip」的落点。
                    if data.get("day_id") and await self._fetch_on(
                        cur,
                        "SELECT day_id FROM itinerary_days "
                        "WHERE day_id=%s AND trip_id=%s",
                        (data["day_id"], trip_id),
                    ) is None:
                        return None
                    if data.get("item_id") and await self._fetch_on(
                        cur,
                        "SELECT item_id FROM itinerary_items "
                        "WHERE item_id=%s AND trip_id=%s",
                        (data["item_id"], trip_id),
                    ) is None:
                        return None
                    cols = ["document_id", "trip_id", "day_id", "item_id", "category",
                            "title", "event_start", "event_end", "address", "url",
                            "confirmation_code", "notes"]
                    vals = [document_id, trip_id, data.get("day_id"),
                            data.get("item_id"), data.get("category") or "other",
                            data["title"], data.get("event_start"), data.get("event_end"),
                            data.get("address"), data.get("url"),
                            data.get("confirmation_code"), data.get("notes")]
                    await cur.execute(
                        f"INSERT INTO travel_documents ({', '.join(cols)}) "
                        f"VALUES ({', '.join(['%s'] * len(cols))})",
                        tuple(vals),
                    )
                await conn.commit()
                committed = True
            finally:
                if not committed:
                    await _rollback_quietly(conn)
        return await self.get_document(document_id, trip_id)

    async def update_document(self, *, document_id: str, trip_id: str, fields: dict,
                              expected_version: int) -> dict | None:
        committed = False
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    if not fields:
                        # 没有字段要改也必须校验版本，理由同 update_trip：
                        # 过期基点不能因为"这次什么都没改"而拿到 200。
                        row = await self._fetch_on(
                            cur,
                            "SELECT version FROM travel_documents "
                            "WHERE document_id=%s AND trip_id=%s",
                            (document_id, trip_id),
                        )
                        if row is None or row["version"] != expected_version:
                            return None
                        result = await self.get_document(document_id, trip_id)
                        await conn.commit()
                        committed = True
                        return result
                    # 改关联时同样要校验归属，否则可以把资料挂到别的 Trip
                    # 的日程上（跨 Trip 错误关联，技术稿 §12 列为风险）。
                    for key, table in (("day_id", "itinerary_days"),
                                       ("item_id", "itinerary_items")):
                        if fields.get(key) and await self._fetch_on(
                            cur,
                            f"SELECT {key} FROM {table} "
                            f"WHERE {key}=%s AND trip_id=%s",
                            (fields[key], trip_id),
                        ) is None:
                            return None
                    sets, args = [], []
                    for col, val in fields.items():
                        sets.append(f"{col}=%s")
                        args.append(val)
                    args.extend([document_id, trip_id, expected_version])
                    await cur.execute(
                        f"UPDATE travel_documents SET {', '.join(sets)}, "
                        "version=version+1 WHERE document_id=%s AND trip_id=%s "
                        "AND version=%s",
                        tuple(args),
                    )
                    if cur.rowcount == 0:
                        return None
                await conn.commit()
                committed = True
            finally:
                if not committed:
                    await _rollback_quietly(conn)
        return await self.get_document(document_id, trip_id)

    async def delete_document(self, *, document_id: str, trip_id: str,
                              expected_version: int | None) -> bool:
        committed = False
        async with self.pool.acquire() as conn:
            try:
                async with conn.cursor() as cur:
                    if expected_version is None:
                        await cur.execute(
                            "DELETE FROM travel_documents "
                            "WHERE document_id=%s AND trip_id=%s",
                            (document_id, trip_id),
                        )
                    else:
                        await cur.execute(
                            "DELETE FROM travel_documents WHERE document_id=%s "
                            "AND trip_id=%s AND version=%s",
                            (document_id, trip_id, expected_version),
                        )
                    n = cur.rowcount
                await conn.commit()
                committed = True
            finally:
                if not committed:
                    await _rollback_quietly(conn)
        return n > 0
