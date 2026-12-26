"""Trip 工作区业务层：事务边界、归属校验、跨资源规则。

技术稿 §3 的责任划分：

- Router：解析请求、调 Service、返回状态码。
- **Service（本模块）**：校验业务规则、控制事务、检查父子关系。
- Store：执行 SQL 与行映射，不承载 HTTP 逻辑。

本层不 import FastAPI，也不产生 HTTPException——错误用 ``src.errors``
里的语义错误表达，由 Router 翻成状态码。这样同一套业务规则可以从 CLI、
后台任务或测试直接调用。
"""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime
from typing import Any

from src.trips import schemas
from src.errors import Conflict, NotFound, ValidationFailed
from src.trips.store import TripStore
from src.lifecycle import trip_lifecycle

logger = logging.getLogger("tripflow")


def _new_id() -> str:
    return str(uuid.uuid4())


# 允许客户端 PATCH 的列。**白名单而不是黑名单**：黑名单（"排除 trip_id/version"）
# 在新增列时会默认放行，而白名单默认拒绝——安全属性相反。列名直接拼进 SQL，
# 因此这层白名单是防注入的关键一环，不只是防误改。
_TRIP_COLS = {"title", "destinations", "start_date", "end_date", "notes"}
_DAY_COLS = {"day_date", "notes"}
_ITEM_COLS = {
    "title", "item_type", "start_time", "end_time", "duration_min",
    "place_name", "address", "lat", "lng", "notes",
}
_DOC_COLS = {
    "title", "category", "day_id", "item_id", "event_start", "event_end",
    "address", "url", "confirmation_code", "notes",
}


def _pick(model, allowed: set[str]) -> dict:
    """从 Pydantic 模型里挑出**显式传入**的、且在允许集合内的字段。

    ``model_fields_set`` 是关键：它区分"没传这个字段"（不改）与"显式传了
    null"（清空）。只看 ``model_dump(exclude_none=True)`` 会把后者也当成
    前者，于是用户永远清不掉一个备注或日期。
    """
    out: dict[str, Any] = {}
    for name in model.model_fields_set:
        if name in allowed:
            out[name] = getattr(model, name)
    return out


class TripService:
    def __init__(self, store: TripStore) -> None:
        self.store = store

    # ------------------------------------------------------------------
    # Trip
    # ------------------------------------------------------------------

    async def create_trip(self, user_id: str, payload: schemas.TripCreate) -> dict:
        await self._ensure_user(user_id)
        data = payload.model_dump()
        row = await self.store.create_trip(
            trip_id=_new_id(), user_id=user_id, data=data
        )
        logger.info("[trips] 创建旅行 %s（用户 %s）", row["trip_id"], user_id)
        return row

    async def import_itinerary(
        self,
        user_id: str,
        trip_payload: schemas.TripCreate,
        days: list[tuple[schemas.DayCreate, list[schemas.ItemCreate]]],
    ) -> dict:
        """Persist a complete validated artifact in one transaction."""
        await self._ensure_user(user_id)
        trip_id = _new_id()
        day_records = []
        for day_payload, item_payloads in days:
            day_records.append({
                "day_id": _new_id(),
                "data": day_payload.model_dump(),
                "items": [{
                    "item_id": _new_id(),
                    "data": item_payload.model_dump(),
                } for item_payload in item_payloads],
            })
        await self.store.create_itinerary_bundle(
            trip_id=trip_id,
            user_id=user_id,
            trip_data=trip_payload.model_dump(),
            days=day_records,
        )
        logger.info(
            "[trips] 原子导入保存行程 %s（用户 %s，%s 天）",
            trip_id, user_id, len(day_records),
        )
        return {"trip_id": trip_id, "title": trip_payload.title}

    async def _ensure_user(self, user_id: str) -> None:
        """保证 users 行存在。

        `trips.user_id` 有指向 `users(user_id)` 的外键。开发用的 principal
        是匿名 ID，它的 users 行由会话记忆那条路惰性创建——而**工作区不该
        依赖记忆子系统被访问过**（技术稿 §7：系统的基本旅行管理功能不应
        依赖 Redis/向量检索/LLM 正常运行）。所以这里自己保证一次。
        """
        await self.store._execute(
            "INSERT IGNORE INTO users (user_id) VALUES (%s)", (user_id,)
        )

    async def list_trips(self, user_id: str) -> list[dict]:
        rows = await self.store.list_trips(user_id)
        return [await self._decorate_lifecycle(row) for row in rows]

    async def _decorate_lifecycle(self, row: dict) -> dict:
        out = dict(row)
        last_day = await self.store.last_planned_day(out["trip_id"])
        lifecycle = trip_lifecycle(out, date.today(), last_planned_day=last_day)
        out["lifecycle_state"] = lifecycle.state
        return out

    async def get_trip(self, trip_id: str, user_id: str) -> dict:
        row = await self.store.get_trip(trip_id, user_id)
        if row is None:
            raise NotFound("旅行不存在或无权访问", details={"trip_id": trip_id})
        return await self._decorate_lifecycle(row)

    async def get_trip_detail(self, trip_id: str, user_id: str) -> dict:
        """详情 = Trip + days + items + 资料计数。

        资料**只给计数不给列表**（技术稿 §5.1「避免无界返回完整资料」）——
        一趟旅行的资料可能有几十条，塞进详情响应会让详情页的首屏负载随
        资料量增长。资料有独立的分页/筛选入口。
        """
        trip = await self.get_trip(trip_id, user_id)
        trip = dict(trip)
        trip["days"] = await self.store.list_days(trip_id)
        trip["items"] = await self.store.list_items(trip_id)
        trip["document_count"] = await self.store.count_documents(trip_id)
        return trip

    async def update_trip(self, trip_id: str, user_id: str,
                          payload: schemas.TripPatch,
                          expected_version: int) -> dict:
        fields = _pick(payload, _TRIP_COLS)
        # 交叉校验必须在**合并后的结果**上做，不能只看请求里的字段：
        # PATCH 只传 end_date 时，要拿它和库里已有的 start_date 比较。
        current = await self.get_trip(trip_id, user_id)
        start = fields.get("start_date", current["start_date"])
        end = fields.get("end_date", current["end_date"])
        if start and end and end < start:
            raise ValidationFailed("end_date 不能早于 start_date",
                                   details={"start_date": str(start),
                                            "end_date": str(end)})
        if "destinations" in fields:
            # 存 JSON 列，需自行序列化（Store 只做行映射，不懂领域类型）
            import json as _json
            fields["destinations"] = _json.dumps(
                fields["destinations"], ensure_ascii=False
            )
        row = await self.store.update_trip(
            trip_id=trip_id, user_id=user_id, fields=fields,
            expected_version=expected_version,
        )
        if row is None:
            raise Conflict("该旅行已被更新，请刷新后重试",
                           details={"expected_version": expected_version})
        return row

    async def delete_trip(self, trip_id: str, user_id: str,
                          expected_version: int) -> None:
        await self.get_trip(trip_id, user_id)   # 先确认存在，否则报 404 而非 409
        ok = await self.store.archive_trip(
            trip_id=trip_id, user_id=user_id, expected_version=expected_version
        )
        if not ok:
            raise Conflict("该旅行已被更新，请刷新后重试",
                           details={"expected_version": expected_version})

    async def _set_trip_status(self, trip_id: str, user_id: str,
                               expected_version: int, status: str) -> dict:
        row = await self.store.update_trip(
            trip_id=trip_id, user_id=user_id, fields={"status": status},
            expected_version=expected_version,
        )
        if row is None:
            raise Conflict("该旅行已被更新，请刷新后重试",
                           details={"expected_version": expected_version})
        from src.expiry import refresh_trip_item_expiries

        pool = getattr(self.store, "pool", None)
        if pool is not None:
            async with pool.acquire() as conn:
                try:
                    async with conn.cursor() as cur:
                        await refresh_trip_item_expiries(cur, user_id, trip_id)
                    await conn.commit()
                except BaseException:
                    await conn.rollback()
                    raise
        return await self.get_trip(trip_id, user_id)

    async def mark_trip_ended(self, trip_id: str, user_id: str,
                              expected_version: int) -> dict:
        return await self._set_trip_status(
            trip_id, user_id, expected_version, "ended",
        )

    async def mark_trip_active(self, trip_id: str, user_id: str,
                               expected_version: int) -> dict:
        return await self._set_trip_status(
            trip_id, user_id, expected_version, "active",
        )

    # ------------------------------------------------------------------
    # Day
    # ------------------------------------------------------------------

    async def create_day(self, trip_id: str, user_id: str,
                         payload: schemas.DayCreate) -> dict:
        await self.get_trip(trip_id, user_id)
        row = await self.store.create_day(
            day_id=_new_id(), trip_id=trip_id, data=payload.model_dump()
        )
        return row

    async def update_day(self, trip_id: str, user_id: str, day_id: str,
                         payload: schemas.DayPatch) -> dict:
        await self.get_trip(trip_id, user_id)
        fields = _pick(payload, _DAY_COLS | {"day_index"})
        row = await self.store.update_day(
            day_id=day_id, trip_id=trip_id, fields=fields,
            expected_version=payload.expected_version,
        )
        if row is None:
            raise Conflict("该日期已被更新，请刷新后重试")
        return row

    async def delete_day(self, trip_id: str, user_id: str, day_id: str,
                         expected_version: int | None) -> None:
        await self.get_trip(trip_id, user_id)
        ok = await self.store.delete_day(
            day_id=day_id, trip_id=trip_id, expected_version=expected_version
        )
        if not ok:
            raise Conflict("该日期已被更新或不存在")

    # ------------------------------------------------------------------
    # Item
    # ------------------------------------------------------------------

    async def create_item(self, trip_id: str, user_id: str, day_id: str,
                          payload: schemas.ItemCreate) -> dict:
        await self.get_trip(trip_id, user_id)
        row = await self.store.create_item(
            item_id=_new_id(), trip_id=trip_id, day_id=day_id,
            data=payload.model_dump(),
        )
        if row is None:
            raise NotFound("日期不存在或不属于该旅行",
                           details={"day_id": day_id})
        return row

    async def update_item(self, trip_id: str, user_id: str, item_id: str,
                          payload: schemas.ItemPatch) -> dict:
        await self.get_trip(trip_id, user_id)
        fields = _pick(payload, _ITEM_COLS | {"sort_order"})
        row = await self.store.update_item(
            item_id=item_id, trip_id=trip_id, fields=fields,
            expected_version=payload.expected_version,
        )
        if row is None:
            raise Conflict("该项目已被更新或不存在")
        return row

    async def delete_item(self, trip_id: str, user_id: str, item_id: str,
                          expected_version: int | None) -> None:
        await self.get_trip(trip_id, user_id)
        ok = await self.store.delete_item(
            item_id=item_id, trip_id=trip_id, expected_version=expected_version
        )
        if not ok:
            raise Conflict("该项目已被更新或不存在")

    async def move_item(self, trip_id: str, user_id: str, item_id: str,
                        payload: schemas.ItemMove) -> dict:
        await self.get_trip(trip_id, user_id)
        row = await self.store.move_item(
            item_id=item_id, trip_id=trip_id,
            target_day_id=payload.target_day_id, position=payload.position,
        )
        if row is None:
            raise NotFound("项目或目标日期不存在",
                           details={"item_id": item_id,
                                    "target_day_id": payload.target_day_id})
        return row

    async def reorder_item(self, trip_id: str, user_id: str, item_id: str,
                           payload: schemas.ItemReorder) -> dict:
        """同日相邻重排；归属校验后由 Store 在单事务里交换顺序与时间锚点。"""
        await self.get_trip(trip_id, user_id)
        rows = await self.store.reorder_adjacent(
            item_id=item_id,
            trip_id=trip_id,
            direction=payload.direction,
            neighbor_item_id=payload.neighbor_item_id,
            expected_version=payload.expected_version,
            neighbor_expected_version=payload.neighbor_expected_version,
        )
        if rows is None:
            raise NotFound(
                "项目不存在或已移动到其他日期",
                details={"item_id": item_id},
            )
        return {"items": rows}

    # ------------------------------------------------------------------
    # TravelDocument
    # ------------------------------------------------------------------

    async def list_documents(self, trip_id: str, user_id: str, *,
                             category: str | None = None,
                             day_id: str | None = None) -> list[dict]:
        await self.get_trip(trip_id, user_id)
        return await self.store.list_documents(
            trip_id, category=category, day_id=day_id, mask_confirmation=True
        )

    async def get_document(self, trip_id: str, user_id: str,
                           document_id: str) -> dict:
        await self.get_trip(trip_id, user_id)
        row = await self.store.get_document(document_id, trip_id)
        if row is None:
            raise NotFound("资料不存在", details={"document_id": document_id})
        return row

    async def create_document(self, trip_id: str, user_id: str,
                              payload: schemas.DocumentCreate) -> dict:
        await self.get_trip(trip_id, user_id)
        row = await self.store.create_document(
            document_id=_new_id(), trip_id=trip_id, data=payload.model_dump()
        )
        if row is None:
            raise NotFound("关联的日期或行程项目不属于该旅行")
        return row

    async def update_document(self, trip_id: str, user_id: str, document_id: str,
                              payload: schemas.DocumentPatch,
                              expected_version: int) -> dict:
        await self.get_trip(trip_id, user_id)
        fields = _pick(payload, _DOC_COLS)
        row = await self.store.update_document(
            document_id=document_id, trip_id=trip_id, fields=fields,
            expected_version=expected_version,
        )
        if row is None:
            raise Conflict("该资料已被更新或不存在")
        return row

    async def delete_document(self, trip_id: str, user_id: str, document_id: str,
                              expected_version: int | None) -> None:
        await self.get_trip(trip_id, user_id)
        ok = await self.store.delete_document(
            document_id=document_id, trip_id=trip_id,
            expected_version=expected_version,
        )
        if not ok:
            raise Conflict("该资料已被更新或不存在")
