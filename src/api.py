"""TripFlow FastAPI 后端 — 暴露 Orchestrator 为 HTTP API"""

import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel
from src.orchestrator import Orchestrator
from src.chat_session import get_or_create_session
from src.progress import get_progress, cleanup_progress, init_progress
from src.models import IntentType
from src.llm import LLM
from src.knowledge.paths import xhs_available, xhs_dir

logger = logging.getLogger("tripflow")
from src.trips.errors import NotFound, TripError, ValidationFailed
from src.trips.router import get_principal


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


class PlanRequest(BaseModel):
    raw_query: str


class ChatRequest(BaseModel):
    query: str
    session_id: str | None = None
    user_id: str | None = None
    request_id: str | None = None


@app.post("/api/plan")
async def plan(req: PlanRequest, principal: Annotated[str, Depends(get_principal)]):
    logger.info(f"━━━ 收到请求: {req.raw_query}")
    t0 = time.time()
    orch = Orchestrator()
    result = await orch.run(req.raw_query)
    elapsed = time.time() - t0
    if result.itinerary and result.itinerary.status != "error":
        logger.info(f"━━━ 请求完成: {len(result.itinerary.days)}天, ¥{result.itinerary.total_cost_estimate:.0f}, 总耗时={elapsed:.1f}s")
        return result.itinerary.model_dump()
    logger.error(f"━━━ 请求失败: 耗时={elapsed:.1f}s, 错误={result.errors}")
    return {"error": "生成失败", "errors": result.errors}


@app.post("/api/chat")
async def chat(req: ChatRequest, principal: Annotated[str, Depends(get_principal)]):
    session = await get_or_create_session(req.session_id, principal)
    await session.add_message("user", req.query)
    logger.info(f"━━━ 收到对话请求: session={session.session_id}, query={req.query}")

    t0 = time.time()
    orch = Orchestrator()
    context = await session.get_history(limit=3)  # 取最近3轮
    result = await orch.run(
        req.query,
        context=context,
        accumulated_params=session.accumulated_params,  # 传入累积参数
        previous_itinerary=session.itinerary,
        user_id=session.user_id,
        session_id=session.session_id,
        request_id=req.request_id,
    )
    elapsed = time.time() - t0

    # 处理三种响应类型
    intent = result.intent_result
    param = result.param_result

    if intent and intent.intent == IntentType.CHITCHAT:
        # 闲聊
        await session.add_message("assistant", intent.reply)
        logger.info(f"━━━ 闲聊响应: 耗时={elapsed:.1f}s")
        return {
            "session_id": session.session_id,
            "type": "chitchat",
            "reply": intent.reply,
            "history": [m.model_dump() for m in await session.get_messages()],
        }

    if param and not param.complete:
        # 缺参数反问
        session.accumulated_params = param.params  # 保存累积参数
        reply = param.reply or "还需要一些信息，请继续~"
        await session.add_message("assistant", reply)
        logger.info(f"━━━ 缺参数反问: 已有={param.params}, 耗时={elapsed:.1f}s")
        return {
            "session_id": session.session_id,
            "type": "incomplete",
            "reply": reply,
            "accumulated_params": param.params,
            "history": [m.model_dump() for m in await session.get_messages()],
        }

    # 完整行程规划
    if result.itinerary and result.itinerary.status != "error":
        reply = f"已生成{len(result.itinerary.days)}天行程，行程内预估¥{result.itinerary.total_cost_estimate:.0f}"
        session.itinerary = result.itinerary
        session.accumulated_params = {}  # 规划完成，清空累积参数
        await session.add_message("assistant", reply)
        logger.info(f"━━━ 行程完成: {len(result.itinerary.days)}天, 耗时={elapsed:.1f}s")
        return {
            "session_id": session.session_id,
            "type": "complete",
            "reply": reply,
            "itinerary": result.itinerary.model_dump(),
            "history": [m.model_dump() for m in await session.get_messages()],
        }

    reply = "生成失败，请重试"
    await session.add_message("assistant", reply)
    return {
        "session_id": session.session_id,
        "type": "error",
        "reply": reply,
        "itinerary": None,
        "history": [m.model_dump() for m in await session.get_messages()],
    }


async def _sse_yield(event: str, data: dict):
    """产出单个 SSE 事件"""
    yield f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.post("/api/chat/stream")
async def chat_stream(req: ChatRequest, principal: Annotated[str, Depends(get_principal)]):
    """SSE 流式会话。

    - chitchat: 逐块流式输出 reply
    - incomplete: 单事件返回反问 + 累积参数
    - complete: 单事件返回行程结果
    """
    session = await get_or_create_session(req.session_id, principal)
    await session.add_message("user", req.query)
    logger.info(f"━━━ SSE 收到请求: session={session.session_id}, query={req.query}")

    orch = Orchestrator()
    context = await session.get_history(limit=3)

    # 与 `Orchestrator.run()` 对齐：那条路径会 init_progress，这条直接 ainvoke
    # 图、绕过了 run()。不补这一行，节点里的 set_step_active / set_step_done
    # 全部因 `request_id not in _store` 静默变成 no-op，
    # /api/progress/{id} 永远返回 {"steps": []} —— 而"没有进度"和"进度从未被记录"
    # 返回的是同一个空列表，无法区分。前端据空列表渲染出的是一副静止的空壳。
    rid = req.request_id or f"req_{int(time.time()*1000)}"
    init_progress(rid)

    async def event_gen():
        try:
            # 用 ainvoke 一次性跑完，拿到完整状态
            #
            # ⚠️ 代价：**首个 SSE 事件要等整图跑完才发出**。闲聊约 3s，
            # 一次三天行程实测 129s（planner 占 ~117s），期间前端只能显示"生成中"。
            # 路由叫 /chat/stream，但规划路径实际上是"憋完再说"。
            # 要真正边跑边推，得改用 astream 并在每个节点后推一次 /api/progress 快照。
            state = await orch.graph.ainvoke({
                "request_id": rid,
                "raw_query": req.query,
                "context": context,
                "accumulated_params": session.accumulated_params,
                "previous_itinerary": session.itinerary,
                "user_id": session.user_id,
                "session_id": session.session_id,
            })

            intent = state.get("intent_result")
            param = state.get("param_result")

            # 1) 闲聊 → 流式
            if intent and intent.intent == IntentType.CHITCHAT:
                # 生成一个流式回复
                llm = LLM()
                system = "你是 TripFlow 的旅游助手。请用简洁自然的中文回答用户。"
                full = ""
                async for chunk in llm.chat_stream(system, req.query):
                    full += chunk
                    yield f"event: chunk\ndata: {json.dumps({'delta': chunk}, ensure_ascii=False)}\n\n"
                session_id = req.session_id or state.get("session_id", "unknown")
                yield f"event: done\ndata: {json.dumps({'type': 'chitchat', 'reply': full, 'session_id': session_id}, ensure_ascii=False)}\n\n"
                await session.add_message("assistant", full)
                return

            # 2) 缺参数反问
            if param and not param.complete:
                session.accumulated_params = param.params
                reply = param.reply or "还需要一些信息，请继续~"
                yield f"event: done\ndata: {json.dumps({'type': 'incomplete', 'reply': reply, 'accumulated_params': param.params, 'session_id': session.session_id}, ensure_ascii=False)}\n\n"
                await session.add_message("assistant", reply)
                return

            # 3) 完整行程
            # `status == "error"` 的兜底行程是个**真值对象**（Pydantic 实例恒为真），
            # 所以不能只判 `state.get("itinerary")`：生成本身失败时它照样为真，
            # 于是走这条分支发出 `type="complete"`，前端当成功渲染。
            # 实测（东京玩3天，provider Connection error）用户看到的是
            # "已生成0天行程，行程内预估¥0" + 执行详情 4/4 + 一张第0天/¥0的空卡片——
            # **一次彻底的失败被展示成"成功但结果为空"**。用户没有任何理由去重试，
            # 也看不出这是故障。这里必须把"有对象"与"有内容"分开。
            itin = state.get("itinerary")
            if itin is not None and getattr(itin, "status", None) == "error":
                reason = "；".join(state.get("errors") or []) or "行程生成失败"
                logger.error(f"行程状态为 error，按失败返回: {reason}")
                yield f"event: done\ndata: {json.dumps({'type': 'error', 'reply': '行程生成失败，请稍后重试'}, ensure_ascii=False)}\n\n"
                return

            if itin is not None:
                session.itinerary = itin
                session.accumulated_params = {}
                reply = f"已生成{len(itin.days)}天行程，行程内预估¥{itin.total_cost_estimate:.0f}"
                await session.add_message("assistant", reply)

                done_payload = {'type': 'complete', 'reply': reply,
                                'itinerary': itin.model_dump(), 'session_id': session.session_id}
                yield f"event: done\ndata: {json.dumps(done_payload, ensure_ascii=False)}\n\n"
                return

            # 兜底 error
            yield f"event: done\ndata: {json.dumps({'type': 'error', 'reply': '生成失败，请重试'}, ensure_ascii=False)}\n\n"
        except Exception as e:
            logger.error(f"SSE 处理异常: {e}", exc_info=True)
            yield f"event: error\ndata: {json.dumps({'reply': str(e)}, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _flatten_stream_state(state):
    """把 LangGraph astream 的增量状态压平成单个 dict（取最新值）"""
    if isinstance(state, dict) and all(k in state for k in ("channels", "values", "metadata")):
        return state.get("values", {}) or {}
    return state or {}


@app.get("/api/progress/{request_id}")
async def get_request_progress(request_id: str, principal: Annotated[str, Depends(get_principal)]):
    """获取请求的实时 Agent 进度"""
    progress = get_progress(request_id)
    if progress is None:
        return {"steps": []}
    return {"steps": progress}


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


# --- 旅行工作区（不依赖 AI）------------------------------------------------
#
# 挂载顺序在主应用路由之后：两端路径前缀不同（/api/trips vs /api/chat 等），
# 不存在遮蔽关系，但保持"生成接口在前、CRUD 在后"的阅读顺序与职责分组一致。
#
# **工作区不依赖 Redis / 向量库 / LLM**（技术稿 §7）：这条线只用 MySQL。
# 因此即使模型服务或 ES 挂了，用户的旅行数据依然可读可写——这也是把
# 基本管理功能与生成功能分开的直接收益。
from src.trips import router as trips_router  # noqa: E402
from src.trips.router import register_error_handlers  # noqa: E402
from src.auth.router import router as auth_router  # noqa: E402
from src.agent.router import router as agent_router  # noqa: E402
from src.plugin_host.router import router as plugin_router  # noqa: E402
from src.memory.router import router as memory_router  # noqa: E402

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
    from src.memory.embedding import get_embedding_provider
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
