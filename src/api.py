"""TripFlow FastAPI 后端 — 工作区、认证、Agent、插件与记忆 API。"""

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from src.knowledge.paths import xhs_available, xhs_dir

logger = logging.getLogger("tripflow")
from src.errors import NotFound, TripError, ValidationFailed
from src.auth.deps import get_principal


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """应用生命周期：起工作区资源，退出时收干净。

    用 lifespan 而不是 ``@app.on_event``：后者已被 FastAPI 标为 deprecated，
    安装运行时会持续输出告警。这类"每次启动都刷一遍"的告警会训练人忽略告警，
    连带把真正的告警一起淹没——新增代码不该继续欠这笔债。

    **启动失败不阻断进程**：工作区只占 MySQL 这条线，同一个进程还在提供生成
    接口。MySQL 短时不可用应当只让 ``/api/trips`` 返回 503，而不是把整个后端
    连带拖死（否则"模型服务是好的"这件事也会一起失效）。因此启动函数把池
    显式置为 None 后继续，由 router 的 get_service 翻成 503。

    两个启动函数在下方定义，这里按名引用——它们在**调用时**解析，
    所以定义顺序无关。
    """
    if not xhs_available() and os.getenv("TRIPFLOW_ALLOW_MISSING_XHS") != "1":
        path = xhs_dir()
        raise RuntimeError(
            f"XHS 采集快照缺失: {path}。请把 TRIPFLOW_XHS_DIR 指向包含 posts.csv "
            "的快照目录；若明确接受无攻略数据启动，请设置 "
            "TRIPFLOW_ALLOW_MISSING_XHS=1。"
        )
    await _startup_trip_workspace()
    await _startup_search()
    from src.memory.maintenance import start_maintenance_loop

    await start_maintenance_loop(
        getattr(app.state, "trip_pool", None),
        search=getattr(app.state, "search_index", None),
    )
    try:
        yield
    finally:
        from src.memory.maintenance import stop_maintenance_loop

        await stop_maintenance_loop()
        await _shutdown_search()
        await _shutdown_trip_workspace()


app = FastAPI(title="TripFlow API", lifespan=_lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class XhsImageForbidden(TripError):
    code = "xhs_image_forbidden"
    http_status = 403


@app.get("/api/knowledge/xhs-image")
async def get_xhs_image(
    path: str,
    principal: Annotated[str, Depends(get_principal)],
):
    """Serve one read-only snapshot image from an allow-listed relative path."""
    from src.agent.guide_images import XhsImageError, resolve_xhs_image_path

    try:
        resolved, media_type = resolve_xhs_image_path(path)
    except XhsImageError as exc:
        if exc.status == 404:
            raise NotFound(exc.message)
        if exc.status == 403:
            raise XhsImageForbidden(exc.message)
        raise ValidationFailed(exc.message)
    return FileResponse(
        str(resolved),
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=86400"},
    );


@app.get("/api/health")
async def health():
    return {"status": "ok"}


_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "config.yaml"
_READY_CHECK_TIMEOUT_S = 2.0
_DEFAULT_REDIS_URL = "redis://localhost:6379/0"


def _configured_redis_url() -> str:
    """Read the Redis URL used by the readiness probe."""
    import yaml

    data = yaml.safe_load(_CONFIG_PATH.read_text(encoding="utf-8")) or {}
    memory = data.get("memory") if isinstance(data, dict) else None
    configured = memory.get("redis_url") if isinstance(memory, dict) else None
    if isinstance(configured, str) and configured.strip():
        return configured.strip()
    return _DEFAULT_REDIS_URL


async def _check_mysql(pool) -> bool:
    if pool is None:
        return False
    async with pool.acquire() as conn:
        async with conn.cursor() as cursor:
            # Also verifies that migrations created the core workspace table.
            await cursor.execute("SELECT 1 FROM trips LIMIT 1")
            await cursor.fetchone()
        # Return a clean connection to the pool (autocommit is disabled).
        await conn.rollback()
    return True


async def _check_redis() -> bool:
    from redis.asyncio import from_url

    client = from_url(
        _configured_redis_url(),
        socket_connect_timeout=_READY_CHECK_TIMEOUT_S,
        socket_timeout=_READY_CHECK_TIMEOUT_S,
    )
    try:
        return bool(await client.ping())
    finally:
        await client.aclose()


async def _check_elasticsearch(index) -> bool:
    if index is None:
        return False
    return bool(await index.ping())


async def _bounded_ready_check(check) -> bool:
    try:
        return bool(await asyncio.wait_for(
            check, timeout=_READY_CHECK_TIMEOUT_S,
        ))
    except Exception:
        # Readiness is intentionally opaque: never expose URLs, credentials,
        # driver exceptions, or backend error text to an unauthenticated caller.
        return False


@app.get("/api/ready")
async def ready():
    """Readiness probe for dependencies required by the full local v1 stack."""
    results = await asyncio.gather(
        _bounded_ready_check(_check_mysql(
            getattr(app.state, "trip_pool", None),
        )),
        _bounded_ready_check(_check_redis()),
        _bounded_ready_check(_check_elasticsearch(
            getattr(app.state, "search_index", None),
        )),
    )
    checks = {
        name: ("ok" if healthy else "error")
        for name, healthy in zip(("mysql", "redis", "elasticsearch"), results)
    }
    is_ready = all(results)
    return JSONResponse(
        status_code=200 if is_ready else 503,
        content={
            "status": "ready" if is_ready else "not_ready",
            "checks": checks,
        },
    )


# --- 旅行工作区（不依赖 AI）------------------------------------------------
#
# 挂载顺序在主应用路由之后：各前缀不同，不存在遮蔽关系。
#
# **工作区不依赖 Redis / 向量库 / LLM**（技术稿 §7）：这条线只用 MySQL。
# 因此即使模型服务或 ES 挂了，用户的旅行数据依然可读可写——这也是把
# 基本管理功能与生成功能分开的直接收益。
from src.trips import router as trips_router  # noqa: E402
from src.trips.router import register_error_handlers  # noqa: E402
from src.auth.router import router as auth_router  # noqa: E402
from src.agent.router import router as agent_router  # noqa: E402
from src.plugin_host.router import router as plugin_router  # noqa: E402
from src.memory_router import router as memory_router  # noqa: E402

register_error_handlers(app)
app.include_router(trips_router.router)
app.include_router(auth_router)
app.include_router(agent_router)
app.include_router(plugin_router)
app.include_router(memory_router)


async def _startup_trip_workspace():
    """（由 ``_lifespan`` 调用）建连接池并跑迁移。**失败不阻断进程启动**。

    为什么不让失败终止启动：工作区是"抛开 AI 也能用"的那条线，但同一个
    进程还承载着生成接口。MySQL 短时不可用只该让工作区返回 503，不该把整个
    后端连带拖死——那会让"模型服务是好的"这件事也一起失效。

    失败时把 ``trip_pool`` 显式置为 None（而不是不设这个属性），
    router 的 get_service 据此返回 503 而不是 500：它是"依赖暂时不可用"，
    与"代码写错了"是两种处置方式。

    迁移在**建池之后单独 try**：迁移失败通常意味着 schema 与代码不匹配
    （比如某个迁移写错了），此时池是好的但表不可用。分开捕获能让日志直接
    指出是哪一步坏了，而不是笼统报一句"工作区初始化失败"。
    """
    from src.trips import db as trip_db
    from src.trips.migrate import apply_migrations

    app.state.trip_pool = None
    try:
        pool = await trip_db.create_pool()
    except Exception as e:
        logger.error("[trips] 连接池创建失败，工作区接口将返回 503: %s", e)
        return
    app.state.trip_pool = pool

    try:
        applied = await apply_migrations(pool)
        if applied:
            logger.info("[trips] 已执行迁移: %s", ", ".join(applied))
    except Exception as e:
        # 池留着（表可能已经建好了，读多写少的接口仍可用），只把迁移失败说清楚。
        logger.error("[trips] 迁移失败，部分工作区接口可能不可用: %s", e)


async def _shutdown_trip_workspace():
    """（由 ``_lifespan`` 调用）退出时关闭连接池。

    不关的话连接被服务端判定为异常断开，MySQL 侧留下一批 Aborted_clients——
    功能无影响，但会污染运维观测。
    """
    from src.trips import db as trip_db
    from src.plugin_host.runtime import close_remote_sessions

    await close_remote_sessions()
    pool = getattr(app.state, "trip_pool", None)
    if pool is not None:
        await trip_db.close_pool(pool)


async def _startup_search():
    """Start the ES outbox worker without making it a startup dependency."""
    from src.embedding import get_embedding_provider
    from src.memory.search import ElasticSearchIndex, OutboxWorker, index_config

    embedding_provider = get_embedding_provider()
    index = ElasticSearchIndex(embedding_provider=embedding_provider)
    app.state.search_index = index
    app.state.outbox_worker = None
    pool = getattr(app.state, "trip_pool", None)
    if pool is None:
        return
    settings = index_config()
    worker = OutboxWorker(
        pool, index,
        interval_s=float(settings["interval_s"]),
        batch_size=int(settings["batch_size"]),
        max_attempts=int(settings["max_attempts"]),
        embedding_provider=embedding_provider,
    )
    try:
        await worker.start()
    except Exception as exc:  # noqa: BLE001 - ES/DB lag must not block the API
        logger.warning("[search] outbox worker did not start: %s", type(exc).__name__)
        return
    app.state.outbox_worker = worker


async def _shutdown_search():
    from src.plugin_host.tool_router import (
        get_default_tool_router,
        reset_default_tool_router,
    )

    worker = getattr(app.state, "outbox_worker", None)
    index = getattr(app.state, "search_index", None)
    if worker is not None:
        await worker.stop()
    if index is not None:
        await index.close()
    try:
        catalog = getattr(get_default_tool_router(), "catalog", None)
        close_catalog = getattr(catalog, "close", None)
        if callable(close_catalog):
            await close_catalog()
    finally:
        reset_default_tool_router()
    app.state.outbox_worker = None
    app.state.search_index = None
