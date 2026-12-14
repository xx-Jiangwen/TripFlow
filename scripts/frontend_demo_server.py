"""Run the real TripFlow API with deterministic, browser-oriented LLM scripts.

This module is intentionally outside ``src/`` and is never imported by the
production app. Start it with::

    TRIPFLOW_COOKIE_SECURE=0 TRIPFLOW_SECRET_KEY=<fernet-key> \
      .venv/bin/python -m uvicorn scripts.frontend_demo_server:app --port 8002

Auth, MySQL persistence, plugin execution, trip saving and all HTTP contracts
remain the real implementation. Only the LLM decision points are scripted.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from functools import partial
from typing import Annotated, Any

from fastapi import Depends, Request

from src.agent.actions import save_itinerary_artifact
from src.agent import events as ev
from src.agent.loop import AgentConfig, AgentRunner
from src.agent.router import (
    get_agent_runner,
    get_conversation_store,
    get_history_searcher,
    get_memory_store,
)
from src.api import app
from src.llm import LLMResponse, ToolCall
from src.models import DayPlan, Itinerary, PlanItem
from src.plugin_host.auth import AuthStore
from src.plugin_host.outcome import Artifact, ToolOutcome, ToolStatus, failure
from src.plugin_host.registry import get_registry
from src.plugin_host.runtime import PluginHost, new_artifact_id
from src.trips.router import get_principal

logger = logging.getLogger("tripflow.frontend_demo")


def _latest_user(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if message.get("role") == "user":
            return str(message.get("content") or "")
    return ""


def _tool_named(tools: list[dict[str, Any]] | None, needle: str) -> bool:
    return any(needle in str(tool.get("function", {}).get("name") or "") for tool in (tools or []))


def _call(name: str, args: dict[str, Any]) -> LLMResponse:
    return LLMResponse(tool_calls=[ToolCall(
        id=f"demo-{uuid.uuid4().hex[:10]}",
        name=name,
        arguments=json.dumps(args, ensure_ascii=False),
    )])


class FrontendDemoLLM:
    """A small state-machine model for the acceptance paths."""

    def __init__(self, *_args: Any, **_kwargs: Any):
        pass

    async def chat_messages(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        stream: bool = False,
        disable_thinking: bool = False,
        on_delta: Any = None,
        response_format: dict[str, Any] | None = None,
    ) -> LLMResponse:
        del stream, disable_thinking, response_format
        system = "\n".join(
            str(message.get("content") or "")
            for message in messages
            if message.get("role") == "system"
        )
        latest = _latest_user(messages)

        if "话题解析器" in system:
            try:
                payload = json.loads(latest)
            except (TypeError, ValueError):
                payload = {}
            message = str(payload.get("message") or "")
            index = str(payload.get("topic_index") or "")
            current = payload.get("current_travel_state")
            if "回到" in message and "东京" in index:
                topic_id = next(
                    (line.split(" | ", 1)[0].removeprefix("- ") for line in index.splitlines()
                     if "东京" in line),
                    None,
                )
                result = {
                    "kind": "switch_topic", "topic_id": topic_id,
                    "rewritten": message, "related": [],
                    "needs_history": False, "confidence": 1.0,
                }
            else:
                result = {
                    "kind": "continue" if current and "尚无已确认字段" not in str(current) else "new_topic",
                    "topic_id": None, "rewritten": message, "related": [],
                    "needs_history": False, "confidence": 0.98,
                }
            return LLMResponse(content=json.dumps(result, ensure_ascii=False))

        if "抽取值得跨会话记住" in system:
            return LLMResponse(content='{"memories":[]}')

        last_role = messages[-1].get("role") if messages else None
        if "你是子 Agent" in system:
            if "天翼出行" in latest and _tool_named(tools, "tianyi_travel__check_flight"):
                if last_role == "tool":
                    return LLMResponse(content=json.dumps({
                        "status": "ERROR", "summary": "天翼出行需要先连接授权",
                        "artifacts": [], "issues": ["needs_auth"],
                    }, ensure_ascii=False))
                return _call("tianyi_travel__check_flight", {
                    "ori_cityname": "上海",
                    "des_cityname": "东京",
                    "date": "2026-12-19",
                })
            if _tool_named(tools, "flight_hotel_mock__search_flights"):
                if last_role == "tool":
                    return LLMResponse(content=json.dumps({
                        "status": "OK", "summary": "找到 3 个演示航班",
                        "artifacts": [], "issues": [],
                    }, ensure_ascii=False))
                return _call("flight_hotel_mock__search_flights", {"origin": "上海", "dest": "东京"})
            if _tool_named(tools, "poi_search__search_pois"):
                if last_role == "tool":
                    return LLMResponse(content=json.dumps({
                        "status": "OK", "summary": "找到 2 个东京寺庙",
                        "artifacts": [], "issues": [],
                    }, ensure_ascii=False))
                return _call("poi_search__search_pois", {"city": "东京", "interests": ["寺庙"]})

        if last_role == "tool":
            text = "已把可用结果整理成卡片。"
            if on_delta:
                await on_delta(text)
            return LLMResponse(content=text)

        if "天翼出行" in latest:
            return _call("delegate_transport", {"task": latest, "context": {}})
        if "东京有什么航班" in latest:
            return _call("delegate_transport", {"task": latest, "context": {}})
        if "东京有哪些" in latest or "东京寺庙" in latest:
            return _call("delegate_research", {"task": latest, "context": {}})
        if "排四天" in latest or re.search(r"(?:\d{1,2}\s*月\s*\d{1,2}|20\d{2}-\d{2}-\d{2})", latest):
            return _call("delegate_trip_planner", {"request": latest, "constraints": {"dest": "东京"}})
        if "保存" in latest:
            match = re.search(r"^\s*-\s*([^\s|]+)\s*\|", system, re.MULTILINE)
            if match:
                return _call("trip_workspace__save_itinerary", {
                    "artifact_id": match.group(1),
                    "title": "东京四日",
                })
        text = "好的，我已经把这个话题记在当前对话里。"
        if on_delta:
            await on_delta(text)
        return LLMResponse(content=text)


async def _demo_trip_planner(
    self: AgentRunner,
    spec: Any,
    args: dict[str, Any],
    context: dict[str, Any],
    parent_call_id: str,
) -> tuple[ToolOutcome, list[tuple[str, dict[str, Any]]]]:
    """Return a deterministic itinerary artifact without invoking the graph."""
    del self, spec
    try:
        request = str(args.get("request") or "")
        date_match = re.search(r"(?:\d{1,2}\s*月\s*\d{1,2}|20\d{2}-\d{2}-\d{2})", request)
        travel_state = context.get("travel_state")
        date_value = (
            travel_state.get("start_date")
            if isinstance(travel_state, dict)
            else None
        )
        if isinstance(date_value, dict):
            date_value = date_value.get("value")
        if not date_match and not date_value:
            outcome = failure(ToolStatus.DENIED, "请问哪天出发？", code="need_input")
            outcome.extra["need_input"] = {
                "question": "请问哪天出发？",
                "options": [],
                "field": "start_date",
            }
            return outcome, []
        if not date_value:
            month = int(re.search(r"(\d{1,2})\s*月", request).group(1)) if "月" in request else 12
            day = int(re.search(r"月\s*(\d{1,2})", request).group(1)) if "月" in request else 20
            date_value = f"2026-{month:02d}-{day:02d}"
        itinerary = Itinerary(
            title="东京四日",
            total_cost_estimate=6800,
            days=[
                DayPlan(
                    day_index=1,
                    date=date_value,
                    theme="浅草与上野",
                    items=[
                        PlanItem(type="poi", name="浅草寺", time="09:00", duration_min=90,
                                 lat=35.7148, lng=139.7967, source="search:poi"),
                    ],
                ),
                DayPlan(
                    day_index=2,
                    theme="涩谷与表参道",
                    items=[
                        PlanItem(type="poi", name="明治神宫", time="10:00", duration_min=75,
                                 lat=35.6764, lng=139.6993, source="search:poi"),
                    ],
                ),
            ],
        )
        artifact = Artifact(
            id=new_artifact_id(),
            renderer="itinerary",
            title=itinerary.title,
            data=itinerary.model_dump(mode="json"),
            provenance={
                "plugin": "trip_planner",
                "tool": "plan",
                "demo": False,
                "fallback": False,
            },
        )
        outcome = ToolOutcome(
            status=ToolStatus.OK,
            content="[OK] 已生成东京四日行程",
            artifact=artifact,
            duration_ms=0,
            extra={
                "summary": "已生成 2 天行程",
                "artifact_already_emitted": True,
            },
        )
        return outcome, [(
            ev.ARTIFACT,
            {**artifact.to_event(), "call_id": parent_call_id, "parent_call_id": parent_call_id},
        )]
    except Exception:
        logger.exception("[frontend-demo] planner failed")
        raise


AgentRunner._run_trip_planner = _demo_trip_planner


async def demo_runner(
    request: Request,
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[Any, Depends(get_conversation_store)],
    memory_store: Annotated[Any, Depends(get_memory_store)],
    history_searcher: Annotated[Any, Depends(get_history_searcher)],
) -> AgentRunner:
    pool = getattr(request.app.state, "trip_pool", None)
    registry = await get_registry()
    host = PluginHost(
        registry,
        auth_store=AuthStore(pool),
        workspace_saver=partial(save_itinerary_artifact, pool=pool),
        argument_filter=memory_store.redact_plugin_arguments,
    )
    return AgentRunner(
        FrontendDemoLLM(),
        host,
        AgentConfig(max_steps=4),
        subagent_llms={
            "transport": FrontendDemoLLM(),
            "research": FrontendDemoLLM(),
        },
        resolver_llm=FrontendDemoLLM(),
        memory_llm=FrontendDemoLLM(),
        artifact_getter=store.get_artifact_for_conversation,
        history_searcher=history_searcher,
        memory_service=memory_store,
    )


app.dependency_overrides[get_agent_runner] = demo_runner
