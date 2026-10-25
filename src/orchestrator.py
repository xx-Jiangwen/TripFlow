"""Orchestrator — LangGraph 状态机编排多 Agent"""

import logging
import time
import uuid
from langgraph.graph import StateGraph
from src.models import TripState, Itinerary
from src.llm import LLM
from src.mcp_server import MockMCPServer
from src.rag_store import RAGStore
from src.agents.parse_agent import parse_agent
from src.agents.search_agent import search_agent
from src.agents.rag_agent import rag_agent
from src.agents.plan_agent import plan_agent
from src.providers import select_provider

logger = logging.getLogger("tripflow")
logger.setLevel(logging.INFO)
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("[%(asctime)s] [%(name)s] %(message)s", datefmt="%H:%M:%S"))
    logger.addHandler(handler)


async def memory_node(state: TripState) -> dict:
    """记忆组装节点：从 MemoryOrch 获取记忆上下文"""
    from src.memory.memory_orch import MemoryOrch
    try:
        orch = MemoryOrch()
        ctx = await orch.assemble_memory(state.user_id, state.session_id, state.raw_query)
        logger.info(f"[{state.request_id}] 🧠 记忆组装完成: "
                     f"profile={'有' if ctx.profile else '无'}, "
                     f"state={'有' if ctx.state else '无'}, "
                     f"es_docs={len(ctx.es_docs)}条")
        return {"memory_context": ctx}
    except Exception as e:
        logger.warning(f"[{state.request_id}] ⚠️ 记忆组装失败(降级): {e}")
        return {"memory_context": None}


async def parse_node(state: TripState) -> dict:
    """意图解析节点"""
    logger.info(f"[{state.request_id}] 📝 阶段1/4：解析意图... query={state.raw_query}")
    t0 = time.time()
    try:
        llm = LLM()
        parsed = await parse_agent(llm, state.raw_query, context=state.context)
        logger.info(f"[{state.request_id}] ✅ 解析完成: dest={parsed.dest}, days={parsed.days}, 耗时={time.time()-t0:.1f}s")
        return {"parsed": parsed}
    except Exception as e:
        logger.error(f"[{state.request_id}] ❌ 解析失败: {e}")
        return {"errors": [f"意图解析失败: {e}"]}


async def search_node(state: TripState) -> dict:
    """搜索比价节点"""
    if not state.parsed:
        return {"errors": ["搜索跳过：缺少解析结果"]}
    logger.info(f"[{state.request_id}] 🔍 阶段2/4：搜索比价... dest={state.parsed.dest}")
    t0 = time.time()
    try:
        llm = LLM()
        mcp = MockMCPServer()
        attractions_provider = select_provider()   # 新增：真实 OSM provider
        results = await search_agent(llm, mcp, state.parsed, attractions_provider)
        n_flights = len(results.get("flights", []))
        n_hotels = len(results.get("hotels", []))
        n_attractions = len(results.get("attractions", []))
        logger.info(f"[{state.request_id}] ✅ 搜索完成: 航班={n_flights}, 酒店={n_hotels}, 景点={n_attractions}, 耗时={time.time()-t0:.1f}s")
        return {"searches": results}
    except Exception as e:
        logger.error(f"[{state.request_id}] ❌ 搜索失败: {e}")
        return {"errors": [f"搜索失败: {e}"]}


async def rag_node(state: TripState) -> dict:
    """RAG 知识检索节点"""
    if not state.parsed:
        return {"errors": ["RAG 跳过：缺少解析结果"]}
    logger.info(f"[{state.request_id}] 📚 阶段2/4：检索攻略... dest={state.parsed.dest}")
    t0 = time.time()
    try:
        llm = LLM()
        store = RAGStore()
        results = await rag_agent(llm, store, state.parsed)
        logger.info(f"[{state.request_id}] ✅ 攻略检索完成: {len(results)} 条, 耗时={time.time()-t0:.1f}s")
        return {"knowledge": results}
    except Exception as e:
        logger.error(f"[{state.request_id}] ❌ 攻略检索失败: {e}")
        return {"errors": [f"RAG 检索失败: {e}"]}


async def plan_node(state: TripState) -> dict:
    """行程规划节点"""
    if not state.parsed:
        return {"itinerary": Itinerary(title="无法生成行程", status="error")}
    logger.info(f"[{state.request_id}] 📋 阶段3/4：生成行程... 搜索数据={len(state.searches or {})}类, 攻略={len(state.knowledge or [])}条")
    t0 = time.time()
    try:
        llm = LLM()
        searches = state.searches or {}
        knowledge = state.knowledge or []
        itinerary = await plan_agent(
            llm, state.parsed, searches, knowledge,
            context=state.context,
            previous_itinerary=state.previous_itinerary,
        )
        if state.errors:
            itinerary.status = "partial"
        logger.info(f"[{state.request_id}] ✅ 行程生成完成: {len(itinerary.days)}天, ¥{itinerary.total_cost_estimate:.0f}, 总耗时={time.time()-t0:.1f}s")
        return {"itinerary": itinerary}
    except Exception as e:
        logger.error(f"[{state.request_id}] ❌ 行程生成失败: {e}")
        return {
            "itinerary": Itinerary(
                title="生成失败",
                status="error",
            ),
            "errors": [f"行程规划失败: {e}"],
        }


class Orchestrator:
    """Multi-Agent 编排器"""

    def __init__(self):
        self.graph = self._build_graph()

    def _build_graph(self) -> StateGraph:
        builder = StateGraph(TripState)
        builder.add_node("memory", memory_node)  # 新增：记忆组装节点
        builder.add_node("parse", parse_node)
        builder.add_node("search", search_node)
        builder.add_node("rag", rag_node)
        builder.add_node("plan", plan_node)
        builder.set_entry_point("memory")        # 记忆先于解析
        builder.add_edge("memory", "parse")
        builder.add_edge("parse", "search")
        builder.add_edge("parse", "rag")
        builder.add_edge("search", "plan")
        builder.add_edge("rag", "plan")
        builder.set_finish_point("plan")
        return builder.compile()

    async def run(self, query: str, context: str | None = None,
                  previous_itinerary: Itinerary | None = None,
                  user_id: str | None = None,
                  session_id: str | None = None) -> TripState:
        """执行一次完整行程规划"""
        initial = TripState(
            request_id=f"req_{uuid.uuid4().hex[:8]}",
            raw_query=query,
            context=context,
            previous_itinerary=previous_itinerary,
            user_id=user_id or "anonymous",
            session_id=session_id or "anonymous",
        )
        result = await self.graph.ainvoke(initial)
        return TripState(**result)
