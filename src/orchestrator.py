"""Orchestrator — LangGraph 状态机编排多 Agent"""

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


async def parse_node(state: TripState) -> dict:
    """意图解析节点"""
    try:
        llm = LLM()
        parsed = await parse_agent(llm, state.raw_query)
        return {"parsed": parsed}
    except Exception as e:
        return {"errors": state.errors + [f"意图解析失败: {e}"]}


async def search_node(state: TripState) -> dict:
    """搜索比价节点"""
    if not state.parsed:
        return {"errors": state.errors + ["搜索跳过：缺少解析结果"]}
    try:
        llm = LLM()
        mcp = MockMCPServer()
        results = await search_agent(llm, mcp, state.parsed)
        return {"searches": results}
    except Exception as e:
        return {"errors": state.errors + [f"搜索失败: {e}"]}


async def rag_node(state: TripState) -> dict:
    """RAG 知识检索节点"""
    if not state.parsed:
        return {"errors": state.errors + ["RAG 跳过：缺少解析结果"]}
    try:
        llm = LLM()
        store = RAGStore()
        results = await rag_agent(llm, store, state.parsed)
        return {"knowledge": results}
    except Exception as e:
        return {"errors": state.errors + [f"RAG 检索失败: {e}"]}


async def plan_node(state: TripState) -> dict:
    """行程规划节点"""
    if not state.parsed:
        return {"itinerary": Itinerary(title="无法生成行程", status="error")}
    try:
        llm = LLM()
        searches = state.searches or {}
        knowledge = state.knowledge or []
        itinerary = await plan_agent(llm, state.parsed, searches, knowledge)
        if state.errors:
            itinerary.status = "partial"
        return {"itinerary": itinerary}
    except Exception as e:
        return {
            "itinerary": Itinerary(
                title="生成失败",
                status="error",
            ),
            "errors": state.errors + [f"行程规划失败: {e}"],
        }


class Orchestrator:
    """Multi-Agent 编排器"""

    def __init__(self):
        self.graph = self._build_graph()

    def _build_graph(self) -> StateGraph:
        builder = StateGraph(TripState)
        builder.add_node("parse", parse_node)
        builder.add_node("search", search_node)
        builder.add_node("rag", rag_node)
        builder.add_node("plan", plan_node)
        builder.add_edge("parse", "search")
        builder.add_edge("parse", "rag")
        builder.add_edge("search", "plan")
        builder.add_edge("rag", "plan")
        builder.set_entry_point("parse")
        builder.set_finish_point("plan")
        return builder.compile()

    async def run(self, query: str) -> TripState:
        """执行一次完整行程规划"""
        initial = TripState(
            request_id=f"req_{uuid.uuid4().hex[:8]}",
            raw_query=query,
        )
        result = await self.graph.ainvoke(initial)
        return TripState(**result)