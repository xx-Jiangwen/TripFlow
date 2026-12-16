"""Trip 工作区的 HTTP 路由。

技术稿 §5 的契约实现。本模块只做三件事：解析请求、调 Service、翻成状态码，
不含业务规则（在 Service）与 SQL（在 Store）。

**错误统一形状**（技术稿 §5.4）：

```json
{"error": {"code": "version_conflict", "message": "...", "details": {}}}
```

由 ``_domain_error_handler`` 集中转换。**不把 SQL 或堆栈发给客户端**——
未预期的异常在 handler 里只记日志、对外返回一句固定文案。
"""

from __future__ import annotations

import logging
import hashlib
import os
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from src.trips import schemas
from src.trips.errors import ServiceUnavailable, TripError, Unauthorized
from src.trips.service import TripService

logger = logging.getLogger("tripflow")

router = APIRouter(prefix="/api/trips", tags=["trips"])


# ---------------------------------------------------------------------------
# 依赖：principal 与 service
# ---------------------------------------------------------------------------


async def get_principal(request: Request) -> str:
    """Return the authenticated principal, with an explicit dev-only test override."""
    if os.getenv("TRIPFLOW_ENV", "").lower() == "dev":
        uid = (request.headers.get("X-User-Id") or "").strip()
        if uid:
            return uid
    token = request.cookies.get("tripflow_session")
    pool = getattr(request.app.state, "trip_pool", None)
    if not token or pool is None:
        raise Unauthorized("请先登录")
    digest = hashlib.sha256(token.encode()).hexdigest()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT user_id FROM auth_sessions WHERE token_hash=%s AND revoked_at IS NULL AND expires_at > UTC_TIMESTAMP()", (digest,))
            row = await cur.fetchone()
            if row:
                await cur.execute("UPDATE auth_sessions SET expires_at=DATE_ADD(UTC_TIMESTAMP(), INTERVAL 30 DAY) WHERE token_hash=%s", (digest,))
        await conn.commit()
    if not row:
        raise Unauthorized("请先登录")
    return row["user_id"] if isinstance(row, dict) else row[0]


def get_service(request: Request) -> TripService:
    """从 app.state 取连接池并构造 Service。

    池由 lifespan 创建（``src/api.py``），**每个请求复用它**——
    技术稿 §12 把"每请求建池"列为已知风险。
    """
    pool = getattr(request.app.state, "trip_pool", None)
    if pool is None:
        # 池没建起来通常是 MySQL 不通。这是 503 而不是 500：它是**依赖不可用**，
        # 换个时间重试可能就好了，与"代码写错了"该有不同的处置。
        raise ServiceUnavailable("工作区存储当前不可用，请稍后重试")

    from src.trips.store import TripStore

    return TripService(TripStore(pool))


# ---------------------------------------------------------------------------
# 异常映射
# ---------------------------------------------------------------------------


def _error_response(code: str, message: str, http_status: int,
                    details: dict | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=http_status,
        content=schemas.ErrorResponse(
            error=schemas.ErrorBody(code=code, message=message,
                                    details=details or {})
        ).model_dump(mode="json"),
    )


def register_error_handlers(app) -> None:
    """把领域错误挂到 FastAPI 的异常处理器上。

    为什么用 app 级 handler 而不是在每个路由里 try/except：路由有近 20 条，
    逐条写 try 一定会漏，而**漏掉的那条会把 SQL 异常直接变成 500 明文**。
    集中注册让"所有领域错误都走同一个形状"成为结构保证。
    """

    @app.exception_handler(TripError)
    async def _domain_error_handler(_: Request, exc: TripError):
        # 5xx 才记 error：4xx 是客户端问题，按 error 记会让日志噪音淹没真故障。
        log = logger.error if exc.http_status >= 500 else logger.info
        log("[trips] %s %s: %s", exc.http_status, exc.code, exc.message)
        return _error_response(exc.code, exc.message, exc.http_status, exc.details)

    @app.exception_handler(RequestValidationError)
    async def _schema_error_handler(_: Request, exc: RequestValidationError):
        """Pydantic / 路径参数校验失败也走同一个错误形状。

        FastAPI 默认返回 ``{"detail": [...]}``，而领域错误返回
        ``{"error": {"code", "message", "details"}}``。**两套形状意味着客户端
        要写两个解析分支**，而前端一定会先遇到其中一种、上线后再撞上另一种
        （典型现场：错误提示渲染成 "[object Object]"）。

        这里把 schema 错误也折进统一形状，code 用 422 对应的
        ``validation_error``，与业务校验失败的 ``validation_failed``（400）
        区分开——"请求格式不对"和"请求合理但业务上不成立"排查方向不同。
        """
        problems = []
        for err in exc.errors():
            # loc 的第一段是 "body"/"query"/"path"，对客户端没用，去掉。
            loc = [str(p) for p in err.get("loc", ())][1:]
            problems.append({
                "field": ".".join(loc),
                "message": err.get("msg", ""),
            })
        first = problems[0] if problems else {"field": "", "message": "请求格式不正确"}
        return _error_response(
            "validation_error",
            f"{first['field']}: {first['message']}" if first["field"] else first["message"],
            # 用 422 的字面值而不是 status.HTTP_422_*：Starlette 近期把常量名
            # 改成了 HTTP_422_UNPROCESSABLE_CONTENT 并把旧名标为 deprecated，
            # 两个名字在不同版本里轮流可用。这里要的是状态码本身，写数字不会
            # 因为依赖升级而开始报警告。
            422,
            {"problems": problems},
        )


# ---------------------------------------------------------------------------
# Trip
# ---------------------------------------------------------------------------


@router.post("", status_code=status.HTTP_201_CREATED,
             response_model=schemas.TripOut)
async def create_trip(payload: schemas.TripCreate,
                      user_id: Annotated[str, Depends(get_principal)],
                      svc: Annotated[TripService, Depends(get_service)]):
    return await svc.create_trip(user_id, payload)


@router.get("", response_model=list[schemas.TripOut])
async def list_trips(user_id: Annotated[str, Depends(get_principal)],
                     svc: Annotated[TripService, Depends(get_service)]):
    return await svc.list_trips(user_id)


@router.get("/{trip_id}", response_model=schemas.TripDetail)
async def get_trip(trip_id: str,
                   user_id: Annotated[str, Depends(get_principal)],
                   svc: Annotated[TripService, Depends(get_service)]):
    return await svc.get_trip_detail(trip_id, user_id)


class TripPatchBody(schemas.TripPatch):
    expected_version: int = Field(ge=1)


@router.patch("/{trip_id}", response_model=schemas.TripOut)
async def patch_trip(trip_id: str, payload: TripPatchBody,
                     user_id: Annotated[str, Depends(get_principal)],
                     svc: Annotated[TripService, Depends(get_service)]):
    return await svc.update_trip(trip_id, user_id, payload,
                                 payload.expected_version)


@router.delete("/{trip_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_trip(trip_id: str,
                      expected_version: Annotated[int, Query(ge=1)],
                      user_id: Annotated[str, Depends(get_principal)],
                      svc: Annotated[TripService, Depends(get_service)]):
    """归档（软删除）。``expected_version`` 走 query 参数——

    DELETE 带请求体在 HTTP 语义上是被允许但被广泛回避的（部分代理与客户端
    会丢弃它），因此对 DELETE 用 query 而不是 body。
    """
    await svc.delete_trip(trip_id, user_id, expected_version)


@router.post("/{trip_id}/end", response_model=schemas.TripOut)
async def mark_trip_ended(trip_id: str,
                          expected_version: Annotated[int, Query(ge=1)],
                          user_id: Annotated[str, Depends(get_principal)],
                          svc: Annotated[TripService, Depends(get_service)]):
    return await svc.mark_trip_ended(trip_id, user_id, expected_version)


@router.post("/{trip_id}/activate", response_model=schemas.TripOut)
async def mark_trip_active(trip_id: str,
                           expected_version: Annotated[int, Query(ge=1)],
                           user_id: Annotated[str, Depends(get_principal)],
                           svc: Annotated[TripService, Depends(get_service)]):
    return await svc.mark_trip_active(trip_id, user_id, expected_version)


# ---------------------------------------------------------------------------
# Day
# ---------------------------------------------------------------------------


@router.post("/{trip_id}/days", status_code=status.HTTP_201_CREATED,
             response_model=schemas.DayOut)
async def create_day(trip_id: str, payload: schemas.DayCreate,
                     user_id: Annotated[str, Depends(get_principal)],
                     svc: Annotated[TripService, Depends(get_service)]):
    return await svc.create_day(trip_id, user_id, payload)


@router.patch("/{trip_id}/days/{day_id}", response_model=schemas.DayOut)
async def patch_day(trip_id: str, day_id: str, payload: schemas.DayPatch,
                    user_id: Annotated[str, Depends(get_principal)],
                    svc: Annotated[TripService, Depends(get_service)]):
    return await svc.update_day(trip_id, user_id, day_id, payload)


@router.delete("/{trip_id}/days/{day_id}",
               status_code=status.HTTP_204_NO_CONTENT)
async def delete_day(trip_id: str, day_id: str,
                     user_id: Annotated[str, Depends(get_principal)],
                     svc: Annotated[TripService, Depends(get_service)],
                     expected_version: int | None = Query(default=None, ge=1)):
    await svc.delete_day(trip_id, user_id, day_id, expected_version)


# ---------------------------------------------------------------------------
# Item
# ---------------------------------------------------------------------------


@router.post("/{trip_id}/days/{day_id}/items",
             status_code=status.HTTP_201_CREATED,
             response_model=schemas.ItemOut)
async def create_item(trip_id: str, day_id: str, payload: schemas.ItemCreate,
                      user_id: Annotated[str, Depends(get_principal)],
                      svc: Annotated[TripService, Depends(get_service)]):
    return await svc.create_item(trip_id, user_id, day_id, payload)


@router.patch("/{trip_id}/items/{item_id}", response_model=schemas.ItemOut)
async def patch_item(trip_id: str, item_id: str, payload: schemas.ItemPatch,
                     user_id: Annotated[str, Depends(get_principal)],
                     svc: Annotated[TripService, Depends(get_service)]):
    return await svc.update_item(trip_id, user_id, item_id, payload)


@router.delete("/{trip_id}/items/{item_id}",
               status_code=status.HTTP_204_NO_CONTENT)
async def delete_item(trip_id: str, item_id: str,
                      user_id: Annotated[str, Depends(get_principal)],
                      svc: Annotated[TripService, Depends(get_service)],
                      expected_version: int | None = Query(default=None, ge=1)):
    await svc.delete_item(trip_id, user_id, item_id, expected_version)


@router.post("/{trip_id}/items/{item_id}/move", response_model=schemas.ItemOut)
async def move_item(trip_id: str, item_id: str, payload: schemas.ItemMove,
                    user_id: Annotated[str, Depends(get_principal)],
                    svc: Annotated[TripService, Depends(get_service)]):
    return await svc.move_item(trip_id, user_id, item_id, payload)


# ---------------------------------------------------------------------------
# TravelDocument
# ---------------------------------------------------------------------------


@router.get("/{trip_id}/documents", response_model=list[schemas.DocumentOut])
async def list_documents(trip_id: str,
                         user_id: Annotated[str, Depends(get_principal)],
                         svc: Annotated[TripService, Depends(get_service)],
                         category: str | None = Query(default=None),
                         day_id: str | None = Query(default=None)):
    return await svc.list_documents(trip_id, user_id, category=category,
                                    day_id=day_id)


@router.post("/{trip_id}/documents", status_code=status.HTTP_201_CREATED,
             response_model=schemas.DocumentOut)
async def create_document(trip_id: str, payload: schemas.DocumentCreate,
                          user_id: Annotated[str, Depends(get_principal)],
                          svc: Annotated[TripService, Depends(get_service)]):
    return await svc.create_document(trip_id, user_id, payload)


@router.get("/{trip_id}/documents/{document_id}",
            response_model=schemas.DocumentOut)
async def get_document(trip_id: str, document_id: str,
                       user_id: Annotated[str, Depends(get_principal)],
                       svc: Annotated[TripService, Depends(get_service)]):
    return await svc.get_document(trip_id, user_id, document_id)


class DocumentPatchBody(schemas.DocumentPatch):
    expected_version: int = Field(ge=1)


@router.patch("/{trip_id}/documents/{document_id}",
              response_model=schemas.DocumentOut)
async def patch_document(trip_id: str, document_id: str,
                         payload: DocumentPatchBody,
                         user_id: Annotated[str, Depends(get_principal)],
                         svc: Annotated[TripService, Depends(get_service)]):
    return await svc.update_document(trip_id, user_id, document_id, payload,
                                     payload.expected_version)


@router.delete("/{trip_id}/documents/{document_id}",
               status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(trip_id: str, document_id: str,
                          user_id: Annotated[str, Depends(get_principal)],
                          svc: Annotated[TripService, Depends(get_service)],
                          expected_version: int | None = Query(default=None, ge=1)):
    await svc.delete_document(trip_id, user_id, document_id, expected_version)
