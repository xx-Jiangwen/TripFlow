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
from src.agents.query_rewrite import query_rewrite
from src.agents.intent_agent import intent_agent
from src.agents.param_extract import param_extract
from src.models import IntentType, IntentResult, ParamResult
from src.progress import init_progress, set_step_active, set_step_done, cleanup_progress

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
    set_step_active(state.request_id, 0, f"正在解析: 「{state.raw_query}」")
    t0 = time.time()
    try:
        llm = LLM()
        parsed = await parse_agent(llm, state.raw_query, context=state.context)
        thinking = f"目的地: {parsed.dest}, 天数: {parsed.days}天, 预算: {parsed.budget_cny}元"
        if parsed.interests:
            thinking += f", 兴趣: {', '.join(parsed.interests)}"
        set_step_done(state.request_id, 0, thinking)
        logger.info(f"[{state.request_id}] ✅ 解析完成: dest={parsed.dest}, days={parsed.days}, 耗时={time.time()-t0:.1f}s")
        return {"parsed": parsed}
    except Exception as e:
        logger.error(f"[{state.request_id}] ❌ 解析失败: {e}")
        set_step_done(state.request_id, 0, f"⚠️ 解析失败: {e}")
        return {"errors": [f"意图解析失败: {e}"]}


async def search_node(state: TripState) -> dict:
    """搜索比价节点"""
    if not state.parsed:
        return {"errors": ["搜索跳过：缺少解析结果"]}
    logger.info(f"[{state.request_id}] 🔍 阶段2/4：搜索比价... dest={state.parsed.dest}")
    set_step_active(state.request_id, 1, f"正在搜索 {state.parsed.dest} 的航班、酒店和景点...")
    t0 = time.time()
    try:
        llm = LLM()
        mcp = MockMCPServer()
        attractions_provider = select_provider()   # 新增：真实 OSM provider
        results = await search_agent(llm, mcp, state.parsed, attractions_provider)
        n_flights = len(results.get("flights", []))
        n_hotels = len(results.get("hotels", []))
        n_attractions = len(results.get("attractions", []))
        thinking = f"找到航班 {n_flights} 个, 酒店 {n_hotels} 家, 景点 {n_attractions} 个"
        set_step_done(state.request_id, 1, thinking)
        logger.info(f"[{state.request_id}] ✅ 搜索完成: 航班={n_flights}, 酒店={n_hotels}, 景点={n_attractions}, 耗时={time.time()-t0:.1f}s")
        return {"searches": results}
    except Exception as e:
        logger.error(f"[{state.request_id}] ❌ 搜索失败: {e}")
        set_step_done(state.request_id, 1, f"⚠️ 搜索失败: {e}")
        return {"errors": [f"搜索失败: {e}"]}


async def rag_node(state: TripState) -> dict:
    """RAG 知识检索节点"""
    if not state.parsed:
        return {"errors": ["RAG 跳过：缺少解析结果"]}
    logger.info(f"[{state.request_id}] 📚 阶段2/4：检索攻略... dest={state.parsed.dest}")
    set_step_active(state.request_id, 2, f"正在检索 {state.parsed.dest} 的旅行攻略...")
    t0 = time.time()
    try:
        llm = LLM()
        store = RAGStore()
        results = await rag_agent(llm, store, state.parsed)
        thinking = f"检索到 {len(results)} 条攻略，涵盖 {', '.join(state.parsed.interests[:3])} 等主题"
        set_step_done(state.request_id, 2, thinking)
        logger.info(f"[{state.request_id}] ✅ 攻略检索完成: {len(results)} 条, 耗时={time.time()-t0:.1f}s")
        return {"knowledge": results}
    except Exception as e:
        logger.error(f"[{state.request_id}] ❌ 攻略检索失败: {e}")
        set_step_done(state.request_id, 2, f"⚠️ 攻略检索失败: {e}")
        return {"errors": [f"RAG 检索失败: {e}"]}


async def plan_node(state: TripState) -> dict:
    """行程规划节点"""
    if not state.parsed:
        return {"itinerary": Itinerary(title="无法生成行程", status="error")}
    logger.info(f"[{state.request_id}] 📋 阶段3/4：生成行程... 搜索数据={len(state.searches or {})}类, 攻略={len(state.knowledge or [])}条")
    set_step_active(state.request_id, 3, f"正在为 {state.parsed.dest} {state.parsed.days}天行程规划...")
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
        thinking = f"已生成 {len(itinerary.days)} 天行程: " + "; ".join([f"第{d.day_index}天: {d.theme}" for d in itinerary.days[:3]])
        if len(itinerary.days) > 3:
            thinking += " ..."
        set_step_done(state.request_id, 3, thinking)
        logger.info(f"[{state.request_id}] ✅ 行程生成完成: {len(itinerary.days)}天, ¥{itinerary.total_cost_estimate:.0f}, 总耗时={time.time()-t0:.1f}s")
        return {"itinerary": itinerary}
    except Exception as e:
        logger.error(f"[{state.request_id}] ❌ 行程生成失败: {e}")
        set_step_done(state.request_id, 3, f"⚠️ 行程生成失败: {e}")
        return {
            "itinerary": Itinerary(
                title="生成失败",
                status="error",
            ),
            "errors": [f"行程规划失败: {e}"],
        }


async def query_rewrite_node(state: TripState) -> dict:
    """Query 重写节点：合并历史为自包含 query"""
    logger.info(f"[{state.request_id}] 🔄 Query重写...")
    llm = LLM()
    result = await query_rewrite(llm, state.raw_query, history=state.context)
    return {"rewritten_query": result.query}


async def intent_node(state: TripState) -> dict:
    """意图分类节点"""
    logger.info(f"[{state.request_id}] 🏷️ 意图分类...")
    llm = LLM()
    result = await intent_agent(llm, state.rewritten_query)
    return {"intent_result": result}


async def param_extract_node(state: TripState) -> dict:
    """参数提取节点"""
    if not state.intent_result or state.intent_result.intent != IntentType.TRAVEL:
        return {"param_result": ParamResult(complete=False, reply="")}

    logger.info(f"[{state.request_id}] 📋 参数提取...")
    llm = LLM()
    result = await param_extract(
        llm,
        state.rewritten_query,
        accumulated_params=state.accumulated_params,
    )
    # 把提取的参数填入 parsed，让下游 search/rag/plan 节点能继续工作
    parsed = None
    if result.complete:
        from src.models import ParsedConstraint
        parsed = ParsedConstraint(
            dest=result.params.get("dest", ""),
            days=result.params.get("days", 1),
            budget_cny=result.params.get("budget_cny"),
            start_date=result.params.get("start_date"),
            members=result.params.get("members", ["成人"]),
            interests=result.params.get("interests", []),
        )
    return {"parsed": parsed, "param_result": result, "accumulated_params": result.params}


def route_by_intent(state: TripState) -> str:
    """根据意图结果路由：chitchat / incomplete / proceed"""
    if not state.intent_result or state.intent_result.intent == IntentType.CHITCHAT:
        return "chitchat"
    if state.param_result and not state.param_result.complete:
        return "incomplete"
    return "proceed"


class Orchestrator:
    """Multi-Agent 编排器"""

    def __init__(self):
        self.graph = self._build_graph()

    def _build_graph(self) -> StateGraph:
        builder = StateGraph(TripState)
        builder.add_node("memory", memory_node)
        builder.add_node("query_rewrite", query_rewrite_node)
        builder.add_node("intent", intent_node)
        builder.add_node("param_extract", param_extract_node)
        builder.add_node("parse", parse_node)  # 保留：作为降级回退节点
        builder.add_node("search", search_node)
        builder.add_node("rag", rag_node)
        builder.add_node("plan", plan_node)

        builder.set_entry_point("memory")
        builder.add_edge("memory", "query_rewrite")
        builder.add_edge("query_rewrite", "intent")
        builder.add_edge("intent", "param_extract")

        # 条件路由
        builder.add_conditional_edges(
            "param_extract",
            route_by_intent,
            {
                "chitchat": "__end__",
                "incomplete": "parse",  # 参数不完整时降级到传统解析
                "proceed": "search",
            },
        )

        builder.add_edge("parse", "search")
        builder.add_edge("search", "rag")
        builder.add_edge("rag", "plan")
        builder.set_finish_point("plan")
        return builder.compile()

    async def run(self, query: str, context: str | None = None,
                  accumulated_params: dict | None = None,
                  previous_itinerary: Itinerary | None = None,
                  user_id: str | None = None,
                  session_id: str | None = None,
                  request_id: str | None = None) -> TripState:
        """执行一次完整行程规划"""
        rid = request_id or f"req_{uuid.uuid4().hex[:8]}"
        init_progress(rid)
        initial = TripState(
            request_id=rid,
            raw_query=query,
            context=context,
            accumulated_params=accumulated_params or {},
            previous_itinerary=previous_itinerary,
            user_id=user_id or "anonymous",
            session_id=session_id or "anonymous",
        )
        result = await self.graph.ainvoke(initial)
        # 结果返回后延迟清理进度（给前端足够时间轮询最后一次）
        # 由调用方决定何时 cleanup
        return TripState(**result)
