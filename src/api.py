"""TripFlow FastAPI 后端 — 暴露 Orchestrator 为 HTTP API"""

import json
import logging
import time
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from src.orchestrator import Orchestrator
from src.chat_session import get_or_create_session
from src.progress import get_progress, cleanup_progress
from src.models import IntentType
from src.llm import LLM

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


async def _sse_yield(event: str, data: dict):
    """产出单个 SSE 事件"""
    yield f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.post("/api/chat/stream")
async def chat_stream(req: ChatRequest):
    """SSE 流式会话。

    - chitchat: 逐块流式输出 reply
    - incomplete: 单事件返回反问 + 累积参数
    - complete: 单事件返回行程结果
    """
    session = await get_or_create_session(req.session_id, req.user_id)
    await session.add_message("user", req.query)
    logger.info(f"━━━ SSE 收到请求: session={session.session_id}, query={req.query}")

    orch = Orchestrator()
    context = await session.get_history(limit=3)

    async def event_gen():
        try:
            # 用 ainvoke 一次性跑完，拿到完整状态
            state = await orch.graph.ainvoke({
                "request_id": req.request_id or f"req_{int(time.time()*1000)}",
                "raw_query": req.query,
                "context": context,
                "accumulated_params": session.accumulated_params,
                "previous_itinerary": session.itinerary,
                "user_id": session.user_id,
                "session_id": session.session_id,
                "request_id": req.request_id or f"req_{int(time.time()*1000)}",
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
            if state.get("itinerary"):
                itin = state["itinerary"]
                session.itinerary = itin
                session.accumulated_params = {}
                reply = f"已生成{len(itin.days)}天行程，总花费¥{itin.total_cost_estimate:.0f}"
                await session.add_message("assistant", reply)
                # 旁路记忆更新
                try:
                    from src.memory.memory_orch import MemoryOrch
                    mem = MemoryOrch()
                    await mem.update_memory_async(session.user_id, session.session_id, req.query, itin.model_dump_json())
                except Exception as e:
                    logger.warning(f"旁路记忆更新失败: {e}")
                yield f"event: done\ndata: {json.dumps({'type': 'complete', 'reply': reply, 'itinerary': itin.model_dump(), 'session_id': session.session_id}, ensure_ascii=False)}\n\n"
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
async def get_request_progress(request_id: str):
    """获取请求的实时 Agent 进度"""
    progress = get_progress(request_id)
    if progress is None:
        return {"steps": []}
    return {"steps": progress}


@app.get("/api/health")
async def health():
    return {"status": "ok"}