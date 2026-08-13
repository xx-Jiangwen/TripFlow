"""TripFlow FastAPI 后端 — 暴露 Orchestrator 为 HTTP API"""

import logging
import time
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from src.orchestrator import Orchestrator
from src.chat_session import get_or_create_session
from src.progress import get_progress, cleanup_progress
from src.models import IntentType

logger = logging.getLogger("tripflow")

app = FastAPI(title="TripFlow API")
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
async def plan(req: PlanRequest):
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
async def chat(req: ChatRequest):
    session = await get_or_create_session(req.session_id, req.user_id)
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
        reply = f"已生成{len(result.itinerary.days)}天行程，总花费¥{result.itinerary.total_cost_estimate:.0f}"
        session.itinerary = result.itinerary
        session.accumulated_params = {}  # 规划完成，清空累积参数
        await session.add_message("assistant", reply)
        # 旁路记忆更新
        try:
            from src.memory.memory_orch import MemoryOrch
            mem_orch = MemoryOrch()
            reply_text = result.itinerary.model_dump_json()
            await mem_orch.update_memory_async(
                session.user_id, session.session_id, req.query, reply_text,
            )
        except Exception as e:
            logger.warning(f"旁路记忆更新失败: {e}")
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


@app.get("/api/progress/{request_id}")
async def get_request_progress(request_id: str):
    """获取请求的实时 Agent 进度"""
    progress = get_progress(request_id)
    if progress is None:
        return {"steps": []}
    return {"steps": progress}


@app.get("/api/health")
async def health():
    return {"status": "ok"}