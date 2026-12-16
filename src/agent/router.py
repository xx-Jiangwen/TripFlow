"""``POST /api/agent/chat`` — authenticated, persisted, streaming agent turn (design §11.1).

Order of checks: CSRF header -> login (``get_principal``) -> body shape ->
session store reachable (503) -> conversation ownership (404).  Only then does
the SSE stream start, so every refusal is a plain HTTP status with the shared
``{"error": {code, message, details}}`` envelope.

Inside the stream: artifacts are written to MySQL *before* their SSE event is
sent, and the turn's assistant / tool rows are written before ``done``; a
storage failure in the middle of a turn becomes an ``error`` event instead of
a ``done`` the client would trust.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from functools import partial
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.plugin_host.auth import AuthStore
from src.plugin_host.outcome import Artifact, ToolStatus, failure
from src.plugin_host.manifest import tool_name
from src.plugin_host.runtime import PluginHost
from src.memory.extraction import schedule_memory_extraction
from src.memory.context import render_memory_context
from src.memory.rules import forget_requests, human_value, parse_trigger_clauses
from src.memory.search import ElasticSearchIndex
from src.memory.semantic import semantic_config
from src.memory.semantic_llm import parse_memories_with_llm
from src.memory.store import (
    ExplicitWriteOutcome,
    ForgetOutcome,
    MemoryChoiceResult,
    MemoryStore,
)
from src.trips.errors import TripError
from src.trips.router import get_principal

from . import events as ev
from .actions import save_itinerary_artifact
from .loop import AgentConfig, AgentRunner, build_system_prompt
from .intent import TurnIntent
from .resolver import ResolverConfig, TurnResolution, TurnResolver
from .store import MySQLConversationStore, SessionStoreUnavailable
from .topics import schedule_topic_summary
from .trace import (
    TurnTrace,
    TurnTraceStore,
    aggregate_traces,
    use_model_purpose,
    use_trace,
)
from .transcript import TurnRecorder, assemble_context, assemble_topic_context

logger = logging.getLogger("tripflow")

router = APIRouter(prefix="/api/agent", tags=["agent"])

_background: set[asyncio.Task] = set()


class _NoopMemoryStore:
    """Keeps lightweight fake conversation stores compatible with the API."""

    async def apply_explicit(self, *_args: Any, **_kwargs: Any) -> list[Any]:
        return []

    async def apply_explicit_detailed(self, *_args: Any,
                                      **_kwargs: Any) -> ExplicitWriteOutcome:
        return ExplicitWriteOutcome()

    async def resolve_memory_choice(self, *_args: Any,
                                    **_kwargs: Any) -> MemoryChoiceResult:
        return MemoryChoiceResult(answered=False)

    async def find_similar(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def apply_forget_requests(self, *_args: Any, **_kwargs: Any) -> ForgetOutcome:
        return ForgetOutcome()

    async def suppressed_categories(self, *_args: Any, **_kwargs: Any) -> set[str]:
        return set()

    async def claim_open_merge_question(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def active_for_context(self, *_args: Any, **_kwargs: Any) -> list[Any]:
        return []

    async def redact_plugin_arguments(self, _user_id: str, args: Any) -> Any:
        return args

    async def propose(self, *_args: Any, **_kwargs: Any) -> None:
        return None


class LLMUnavailable(TripError):
    code = "llm_unavailable"
    http_status = 503


class ConfirmAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    call_id: str = Field(min_length=1, max_length=128)
    approve: bool


class LockAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_id: str = Field(min_length=1, max_length=128)
    item_index: int = Field(ge=0, le=1000)


class AgentChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str | None = Field(default=None, min_length=1, max_length=64)
    message: str | None = Field(default=None, max_length=4000)
    confirm: ConfirmAction | None = None
    lock: LockAction | None = None
    refresh: bool = False

    @model_validator(mode="after")
    def _exactly_one(self) -> "AgentChatRequest":
        given = [k for k in ("message", "confirm", "lock") if getattr(self, k) is not None]
        if len(given) != 1:
            raise ValueError("message / confirm / lock 三者必须恰有其一")
        if self.message is not None and not self.message.strip():
            raise ValueError("message 不能为空")
        if self.lock is not None and not self.session_id:
            raise ValueError("lock 操作必须提供 session_id")
        if self.refresh and self.message is None:
            raise ValueError("refresh 只能与 message 一起使用")
        return self


class RenameConversationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _title_not_blank(self) -> "RenameConversationRequest":
        self.title = self.title.strip()
        if not self.title:
            raise ValueError("标题不能为空")
        return self


def require_csrf(request: Request) -> None:
    from src.auth.router import _csrf

    _csrf(request.headers.get("X-Requested-With"))


def get_conversation_store(request: Request) -> MySQLConversationStore:
    return MySQLConversationStore(getattr(request.app.state, "trip_pool", None))


def get_memory_store(request: Request) -> MemoryStore | _NoopMemoryStore:
    pool = getattr(request.app.state, "trip_pool", None)
    if pool is None:
        return _NoopMemoryStore()
    searcher = getattr(request.app.state, "search_index", None)
    if searcher is None:
        try:
            searcher = get_history_searcher(request)
        except Exception:  # noqa: BLE001 - memory still works without vectors
            searcher = None
    return MemoryStore(
        pool,
        search=searcher,
        embedding_provider=getattr(searcher, "embedding_provider", None),
    )


def get_history_searcher(request: Request) -> Any:
    searcher = getattr(request.app.state, "search_index", None)
    if searcher is None:
        from src.memory.embedding import get_embedding_provider

        searcher = ElasticSearchIndex(
            embedding_provider=get_embedding_provider(),
        )
        request.app.state.search_index = searcher
    return searcher


def get_trace_store(request: Request) -> TurnTraceStore:
    return TurnTraceStore(getattr(request.app.state, "trip_pool", None))


async def _persist_turn_trace(trace: TurnTrace, store: TurnTraceStore) -> None:
    try:
        await store.save(trace.summarize())
    except Exception as exc:  # noqa: BLE001 - observability must never fail chat
        logger.warning("[agent] turn trace persist failed: %s", type(exc).__name__)


def _detach_turn_trace(trace: TurnTrace, store: TurnTraceStore) -> None:
    task = asyncio.create_task(_persist_turn_trace(trace, store))
    _background.add(task)
    task.add_done_callback(_background.discard)


def _traced_stream(
    source: Any, trace: TurnTrace,
) -> Any:
    """Activate the trace context for the lifetime of a streaming iterator."""
    async def wrapped():
        with use_trace(trace):
            try:
                async for item in source:
                    yield item
            finally:
                aclose = getattr(source, "aclose", None)
                if aclose is not None:
                    await aclose()
    return wrapped()


def _parent_call_id(call_id: str | None) -> str | None:
    """Nested sub-agent ids are persisted as ``parent:child``."""
    if not call_id or ":" not in call_id:
        return None
    return call_id.split(":", 1)[0]


def _display_tool(name: str) -> str:
    return (name.rsplit("__", 1)[-1] if name else "工具").replace("_", " ")


def _step(call_id: str, name: str, args: Any, *, status_value: str,
          summary: str = "", duration_ms: int | None = None,
          parent_call_id: str | None = None,
          display_name: str | None = None,
          args_preview: str | None = None,
          error_code: str | None = None,
          artifact: dict[str, Any] | None = None) -> dict[str, Any]:
    preview = args_preview or (json.dumps(args, ensure_ascii=False) if args is not None else "")
    return {
        "call_id": call_id,
        "parent_call_id": parent_call_id or _parent_call_id(call_id),
        "tool": name,
        "display_name": display_name or _display_tool(name),
        "args": args,
        "args_preview": preview[:200],
        "status": status_value,
        "summary": summary,
        "duration_ms": duration_ms,
        "error_code": error_code,
        "artifact": artifact,
    }


def _conversation_payload(data: dict[str, Any]) -> dict[str, Any]:
    artifacts = list(data.get("artifacts") or [])
    by_call = {row.get("tool_call_id"): row for row in artifacts if row.get("tool_call_id")}
    attached: set[str] = set()
    messages: list[dict[str, Any]] = []
    for row in data.get("messages") or []:
        meta = row.get("tool_calls")
        steps: list[dict[str, Any]] = []
        if row.get("role") == "tool" and isinstance(meta, dict):
            call_id = str(meta.get("call_id") or f"row-{row.get('id')}")
            artifact = by_call.get(call_id)
            if artifact and str(artifact.get("id")) not in attached:
                attached.add(str(artifact.get("id")))
            else:
                artifact = None
            steps.append(_step(
                call_id, str(meta.get("name") or ""), meta.get("args"),
                status_value=str(meta.get("status") or "OK"),
                summary=str(row.get("summary") or ""),
                duration_ms=int(meta["duration_ms"]) if meta.get("duration_ms") is not None else None,
                parent_call_id=meta.get("parent_call_id"),
                display_name=str(meta.get("display_name") or ""),
                args_preview=str(meta.get("args_preview") or ""),
                error_code=str(meta["error_code"]) if meta.get("error_code") else None,
                artifact=artifact,
            ))
            # Legacy turns predate persisted child rows. Their only recoverable
            # nested evidence is the artifact's parent-prefixed call id.
            for nested in artifacts:
                nested_call = str(nested.get("tool_call_id") or "")
                if (
                    not nested_call.startswith(f"{call_id}:")
                    or str(nested.get("id")) in attached
                ):
                    continue
                artifact_with_call = {**nested, "call_id": nested_call}
                attached.add(str(nested.get("id")))
                plugin = str((nested.get("provenance") or {}).get("plugin") or "")
                nested_name = {
                    "flight-list": "演示机酒 · 航班" if plugin == "flight-hotel-mock" else "航班",
                    "hotel-list": "演示机酒 · 酒店" if plugin == "flight-hotel-mock" else "酒店",
                    "poi-list": "景点搜索",
                    "itinerary": "行程规划",
                }.get(str(nested.get("renderer") or ""), "结果卡片")
                steps.append(_step(
                    nested_call,
                    nested_name,
                    None,
                    status_value="OK",
                    summary=str(nested.get("title") or ""),
                    parent_call_id=call_id,
                    artifact=artifact_with_call,
                ))
        elif row.get("role") == "assistant" and isinstance(meta, list):
            for call in meta:
                if not isinstance(call, dict) or not call.get("id"):
                    continue
                try:
                    args = json.loads(call.get("arguments") or "{}")
                except (TypeError, ValueError):
                    args = call.get("arguments")
                steps.append(_step(
                    str(call["id"]), str(call.get("name") or ""), args,
                    status_value="RUNNING",
                ))
        messages.append({
            "id": row.get("id"),
            "role": row.get("role"),
            "text": row.get("content") or "",
            "summary": row.get("summary"),
            "tool_steps": steps,
            "artifacts": [step["artifact"] for step in steps if step.get("artifact")],
            "intent": row.get("intent") if row.get("role") == "user" else None,
            "topic_id": row.get("topic_id"),
            "trip_id": row.get("trip_id"),
            "turn_index": row.get("turn_index"),
            "seq": row.get("seq"),
            "created_at": row.get("created_at"),
        })

    # Preserve an artifact even if its tool row was lost mid-turn.
    for artifact in artifacts:
        if str(artifact.get("id")) in attached:
            continue
        artifact = dict(artifact)
        call_id = str(artifact.get("tool_call_id") or f"artifact-{artifact.get('id')}")
        artifact["call_id"] = call_id
        messages.append({
            "id": f"artifact-{artifact.get('id')}",
            "role": "artifact",
            "text": "",
            "summary": None,
            "tool_steps": [_step(
                call_id, "artifact", None, status_value="OK",
                artifact=artifact,
            )],
            "artifacts": [artifact],
            "intent": None,
            "topic_id": None,
            "trip_id": None,
            "turn_index": artifact.get("turn_index"),
            "seq": 999999,
            "created_at": artifact.get("created_at"),
        })
    messages.sort(key=lambda item: (
        int(item.get("turn_index") or 0), int(item.get("seq") or 0)
    ))
    return {
        **{key: data.get(key) for key in (
            "id", "title", "created_at", "updated_at",
            "pending_need_input", "pending_confirm", "locks",
        )},
        "messages": messages,
        "topics": [
            {
                "id": topic.get("topic_id"),
                "title": topic.get("title") or "未命名",
                "trip_id": topic.get("trip_id"),
                "status": topic.get("status"),
            }
            for topic in (data.get("topics") or [])
        ],
    }


async def get_agent_runner(
    request: Request,
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[MySQLConversationStore, Depends(get_conversation_store)],
    memory_store: Annotated[MemoryStore | _NoopMemoryStore, Depends(get_memory_store)],
    history_searcher: Annotated[Any, Depends(get_history_searcher)],
) -> AgentRunner:
    from src.llm import LLM
    from src.plugin_host.registry import get_registry_for_user

    config = AgentConfig.load("main")
    try:
        llm = LLM(model_name=config.model)
        resolver_llm = LLM(model_name=config.resolver_model or config.model)
        memory_llm = LLM(model_name=config.resolver_model or config.model)
    except (ValueError, KeyError, OSError) as exc:
        logger.error("[agent] LLM unavailable: %s", exc)
        raise LLMUnavailable("模型服务未配置，暂时无法对话") from exc
    pool = getattr(request.app.state, "trip_pool", None)
    host = PluginHost(
        await get_registry_for_user(principal),
        auth_store=AuthStore(pool),
        workspace_saver=partial(save_itinerary_artifact, pool=pool),
        argument_filter=memory_store.redact_plugin_arguments,
    )
    return AgentRunner(
        llm, host, config,
        llm_factory=lambda model: LLM(model_name=model),
        resolver_llm=resolver_llm,
        memory_llm=memory_llm,
        artifact_getter=store.get_artifact_for_conversation,
        artifact_lister=store.artifact_cards,
        history_searcher=history_searcher,
        memory_service=memory_store,
    )


@router.get("/conversations", dependencies=[Depends(require_csrf)])
async def list_conversations(
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[MySQLConversationStore, Depends(get_conversation_store)],
    q: str = Query(default="", max_length=200),
):
    return {"conversations": await store.list_conversations(principal, q)}


@router.get("/conversations/{conversation_id}", dependencies=[Depends(require_csrf)])
async def get_conversation(
    conversation_id: str,
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[MySQLConversationStore, Depends(get_conversation_store)],
):
    return _conversation_payload(await store.get_conversation(principal, conversation_id))


@router.patch("/conversations/{conversation_id}", dependencies=[Depends(require_csrf)])
async def rename_conversation(
    conversation_id: str,
    payload: RenameConversationRequest,
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[MySQLConversationStore, Depends(get_conversation_store)],
):
    return await store.rename_conversation(principal, conversation_id, payload.title)


@router.delete(
    "/conversations/{conversation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf)],
)
async def delete_conversation(
    conversation_id: str,
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[MySQLConversationStore, Depends(get_conversation_store)],
):
    await store.delete_conversation(principal, conversation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _llm_error(exc: BaseException) -> dict[str, Any]:
    status = getattr(exc, "status_code", None)
    msg = "模型服务调用失败，请稍后重试"
    if isinstance(status, int):
        msg = f"模型服务调用失败（HTTP {status}），请稍后重试"
    return {"code": "llm_error", "message": msg}


def _memory_context(items: list[Any]) -> str:
    if not items:
        return ""
    body, _ = render_memory_context(items)
    lines = [
        "用户长期记忆（仅含已生效项；这些是已确认的用户事实）：",
        "若本轮回复确实使用了其中一条，请在回复中自然说明依据。",
    ]
    lines.append(body)
    return "\n".join(lines)


def _memory_ack(items: list[Any]) -> str:
    if not items:
        return ""
    values = "、".join(
        human_value(item.category, item.value) for item in items[:3]
    )
    return f"已记住：{values}。你可以在“我的偏好”中修改或删除。"


def _append_assistant_note(recorder: TurnRecorder, note: str) -> bool:
    if not note or note in recorder.full_text:
        return False
    for row in reversed(recorder.rows):
        if row.get("role") == "assistant":
            row["content"] = f"{row.get('content') or ''}\n\n{note}".strip()
            return True
    recorder.assistant(note)
    return True


@router.post("/chat", dependencies=[Depends(require_csrf)])
async def agent_chat(
    req: AgentChatRequest,
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[MySQLConversationStore, Depends(get_conversation_store)],
    memory_store: Annotated[MemoryStore | _NoopMemoryStore, Depends(get_memory_store)],
    runner: Annotated[AgentRunner, Depends(get_agent_runner)],
    trace_store: Annotated[TurnTraceStore, Depends(get_trace_store)],
):
    request_kind = (
        "lock" if req.lock is not None
        else "confirm" if req.confirm is not None
        else "refresh" if req.refresh
        else "message"
    )
    trace = TurnTrace(principal, request_kind)

    def finish(user_id: str, conversation_id: str, turn_index: int, rows: list[dict[str, Any]],
               topic_id: str | None, trip_id: str | None):
        if isinstance(store, MySQLConversationStore):
            return store.finish_turn(
                user_id, conversation_id, turn_index, rows,
                topic_id=topic_id, trip_id=trip_id,
            )
        return store.finish_turn(user_id, conversation_id, turn_index, rows)

    if req.lock is not None:
        locked = await store.lock_artifact(
            principal, req.session_id, req.lock.artifact_id, req.lock.item_index,
        )
        turn = await store.begin_turn(
            principal, req.session_id,
            f"锁定结果卡片 {req.lock.artifact_id} 的第 {req.lock.item_index + 1} 项",
        )
        cid, tix = turn.conversation_id, turn.turn_index
        trace.bind_turn(cid, tix)
        current = await store.current_context(principal, cid)

        async def lock_stream():
            trace_saved = False
            recorder = TurnRecorder()
            message = f"已锁定「{locked['name']}」，旅行状态版本更新为 {locked['state_version']}。"
            recorder.assistant(message)
            try:
                yield ev.sse(ev.SESSION, {"session_id": cid})
                trace.mark_first_token()
                yield ev.sse(ev.TEXT_DELTA, {"agent": "host", "delta": message})
                trace.set_outcome("completed")
                await _persist_turn_trace(trace, trace_store)
                trace_saved = True
                yield ev.sse(ev.DONE, {"reason": "completed"})
                await finish(principal, cid, tix, recorder.rows,
                             current.get("current_topic_id"), current.get("current_trip_id"))
            finally:
                if not trace_saved:
                    if trace.outcome is None:
                        trace.set_outcome("aborted")
                    _detach_turn_trace(trace, trace_store)

        return StreamingResponse(_traced_stream(lock_stream(), trace), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    resume: tuple[str, dict[str, Any]] | None = None
    resolution: TurnResolution | None = None
    parsed_statements: list[Any] = []
    had_pending_memory_question = False
    forget_outcome = ForgetOutcome()
    forget_preview: list[Any] = []
    if req.confirm is not None:
        cid, pending = await store.take_pending_confirm(
            principal, req.confirm.call_id, req.session_id,
        )
        message = "用户已确认执行该操作" if req.confirm.approve else "用户已取消该操作"
        turn = await store.begin_turn(principal, cid, message)
        resume = (cid, pending)
    else:
        message = req.message.strip()
        turn = await store.begin_turn(principal, req.session_id, message)
        memory_pending = None
        if hasattr(store, "take_pending_memory_question"):
            try:
                memory_pending = await store.take_pending_memory_question(
                    principal, turn.conversation_id,
                )
            except Exception as exc:  # noqa: BLE001 - never block the turn
                logger.warning(
                    "[memory] pending question load failed: %s", type(exc).__name__,
                )
                memory_pending = None
        if memory_pending is not None:
            had_pending_memory_question = True
            choice = await memory_store.resolve_memory_choice(
                principal, memory_pending, message,
            )
            if choice.answered:
                cid, tix = turn.conversation_id, turn.turn_index
                trace.bind_turn(cid, tix)
                trace.record_memory(
                    "question", f"answer_{choice.choice}", "OK",
                )
                current = await store.current_context(principal, cid)
                answer_topic_id = current.get("current_topic_id")
                answer_trip_id = current.get("current_trip_id")
                confirmation = choice.confirmation

                async def memory_answer_stream():
                    trace_saved = False
                    recorder = TurnRecorder()
                    recorder.assistant(confirmation)
                    try:
                        yield ev.sse(ev.SESSION, {"session_id": cid})
                        trace.mark_first_token()
                        yield ev.sse(
                            ev.TEXT_DELTA,
                            {"agent": "host", "delta": confirmation},
                        )
                        trace.set_outcome("completed")
                        await _persist_turn_trace(trace, trace_store)
                        trace_saved = True
                        yield ev.sse(ev.DONE, {"reason": "completed"})
                        await finish(
                            principal, cid, tix, recorder.rows,
                            answer_topic_id, answer_trip_id,
                        )
                    except SessionStoreUnavailable as exc:
                        trace.set_outcome("error", exc.code)
                        await _persist_turn_trace(trace, trace_store)
                        trace_saved = True
                        yield ev.sse(
                            ev.ERROR, {"code": exc.code, "message": exc.message},
                        )
                    finally:
                        if not trace_saved:
                            if trace.outcome is None:
                                trace.set_outcome("aborted")
                            _detach_turn_trace(trace, trace_store)

                return StreamingResponse(
                    _traced_stream(memory_answer_stream(), trace),
                    media_type="text/event-stream",
                    headers={
                        "Cache-Control": "no-cache",
                        "X-Accel-Buffering": "no",
                    },
                )
            # Not an answer: ask once, keep both, and continue this turn.
            trace.record_memory("question", "closed_unanswered", "SKIPPED")
        forget_preview = forget_requests(message)
        try:
            suppressed_now = await memory_store.suppressed_categories(principal)
        except Exception:  # noqa: BLE001
            suppressed_now = set()
        preview_categories = {
            category
            for request in forget_preview
            for category in request.categories
        }
        excluded_parse_categories = set(suppressed_now) | preview_categories
        parse_task: asyncio.Task | None = None
        try:
            semantic_cfg = semantic_config(getattr(memory_store, "semantic", None))
            parse_llm = getattr(runner, "memory_llm", None)
            if semantic_cfg.get("llm_parse") and parse_llm is not None:
                parse_clauses = parse_trigger_clauses(message)
                if parse_clauses:
                    async def _parse_fallback() -> list[Any]:
                        with use_trace(trace):
                            return await parse_memories_with_llm(
                                parse_llm, message, clauses=parse_clauses,
                                excluded_categories=excluded_parse_categories,
                            )

                    parse_task = asyncio.create_task(_parse_fallback())
        except Exception as exc:  # noqa: BLE001 - parse fallback never blocks a turn
            logger.warning("[memory] parse task setup failed: %s", type(exc).__name__)
        resolver_error: BaseException | None = None
        try:
            if hasattr(store, "resolver_context"):
                resolver = TurnResolver(
                    store,
                    getattr(runner, "resolver_llm", None),
                    ResolverConfig(
                        confidence_threshold=runner.config.resolver_confidence_threshold,
                        timeout_s=runner.config.resolver_timeout_s,
                    ),
                    history_index=getattr(runner, "history_searcher", None),
                )
                with use_trace(trace), use_model_purpose("resolver"):
                    resolution = await resolver.resolve(
                        principal, turn.conversation_id,
                        message=message, turn_index=turn.turn_index,
                        history=turn.history,
                    )
            else:
                # Lightweight test stores can still exercise the downstream loop.
                resolution = TurnResolution(
                    intent=TurnIntent(
                        kind="continue", rewritten=message,
                        source="fallback", confidence=0.0,
                        trace={"model_used": False},
                    ),
                    topic=None,
                    topics=[],
                )
        except BaseException as exc:
            resolver_error = exc
            raise
        finally:
            if resolver_error is not None and parse_task is not None:
                if not parse_task.done():
                    parse_task.cancel()
                await asyncio.gather(parse_task, return_exceptions=True)
        if (
            parse_task is not None
            and resolution is not None
            and resolution.paused
        ):
            # The paused stream never writes memories, so do not leave a parse
            # call running (or start one) for a turn that only asks a question.
            if not parse_task.done():
                parse_task.cancel()
            await asyncio.gather(parse_task, return_exceptions=True)
        elif parse_task is not None:
            try:
                parsed_statements = await parse_task
            except Exception as exc:  # noqa: BLE001
                logger.warning("[memory] parse fallback failed: %s", type(exc).__name__)
                parsed_statements = []

    current = await store.current_context(principal, turn.conversation_id)
    topic_id = current.get("current_topic_id")
    trip_id = current.get("current_trip_id")
    if resolution and resolution.topic:
        topic_id = resolution.topic.get("topic_id")
        trip_id = resolution.topic.get("trip_id")
    cid, tix = turn.conversation_id, turn.turn_index
    trace.bind_turn(cid, tix)

    memory_outcome = ExplicitWriteOutcome()
    resolver_paused = bool(resolution is not None and resolution.paused)
    if resolver_paused:
        # The paused stream only shows the resolver question.  Do not write
        # explicit memories silently on a turn whose reply never runs.
        trace.record_memory("explicit", "skipped_resolver_paused", "SKIPPED")
        if forget_preview:
            trace.record_memory("forget", "skipped_resolver_paused", "SKIPPED")
    elif resume is None:
        try:
            forget_outcome = await memory_store.apply_forget_requests(
                principal, message,
            )
        except Exception as exc:  # noqa: BLE001 - forget command must not break the turn
            logger.warning("[memory] forget request failed: %s", type(exc).__name__)
            forget_outcome = ForgetOutcome()
        try:
            with use_trace(trace):
                memory_outcome = await memory_store.apply_explicit_detailed(
                    principal, message,
                    conversation_id=cid, turn_index=tix, trip_id=trip_id,
                    allow_questions=True,
                    blocked_categories=set(forget_outcome.categories),
                    parsed_statements=parsed_statements,
                    llm=getattr(runner, "memory_llm", None),
                )
        except Exception as exc:  # noqa: BLE001 - memory failures never block the turn
            logger.warning("[memory] explicit write failed: %s", type(exc).__name__)
    for note in memory_outcome.trace:
        trace.record_memory(
            str(note.get("relation") or ""),
            str(note.get("action") or ""),
            str(note.get("status") or "OK"),
        )
    memory_question = None
    if memory_outcome.questions:
        memory_question = memory_outcome.questions[0]
        for _extra in memory_outcome.questions[1:]:
            trace.record_memory(
                _extra.kind, "skipped_multiple_questions", "SKIPPED",
            )
    explicit_memories: list[Any] = list(memory_outcome.applied)
    memory_ack = _memory_ack(explicit_memories)
    suppressed_labels: list[str] = []
    category_labels = {
        "diet": "饮食", "mobility": "行动能力", "home": "常住地",
        "companion": "同行", "pace": "节奏", "interest": "兴趣",
    }
    skipped_suppressed = list(dict.fromkeys([
        *memory_outcome.suppressed_categories,
        *memory_outcome.blocked_categories,
    ]))
    if skipped_suppressed:
        suppressed_labels = [category_labels.get(cat, cat) for cat in skipped_suppressed]
        memory_ack = (
            memory_ack + (" " if memory_ack else "")
            + f"按你的要求未记录：{'、'.join(suppressed_labels)}。"
        )
    host_note = memory_ack + "".join(forget_outcome.notes)

    if resolver_paused:
        intent = resolution.intent
        ambiguity = intent.ambiguity

        async def paused_stream():
            trace_saved = False
            yield ev.sse(ev.SESSION, {"session_id": cid})
            yield ev.sse(ev.INTENT, resolution.event())
            yield ev.sse(ev.NEED_INPUT, {
                "question": ambiguity.question if ambiguity else "请选择",
                "options": ambiguity.options if ambiguity else [],
                "field": "topic_mode",
            })
            try:
                await finish(principal, cid, tix, [], topic_id, trip_id)
                trace.set_outcome("need_input")
                await _persist_turn_trace(trace, trace_store)
                trace_saved = True
                yield ev.sse(ev.DONE, {"reason": "need_input"})
            except SessionStoreUnavailable as exc:
                trace.set_outcome("error", exc.code)
                await _persist_turn_trace(trace, trace_store)
                trace_saved = True
                yield ev.sse(ev.ERROR, {"code": exc.code, "message": exc.message})
            finally:
                if not trace_saved:
                    trace.set_outcome("aborted")
                    _detach_turn_trace(trace, trace_store)

        return StreamingResponse(_traced_stream(paused_stream(), trace), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    try:
        active_memories = await memory_store.active_for_context(
            principal, trip_id=trip_id,
            query=(resolution.intent.rewritten if resolution else message) or message,
            search=getattr(runner, "history_searcher", None),
            budget_tokens=runner.config.memory_context_tokens,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[memory] context load failed: %s", type(exc).__name__)
        active_memories = []
    memory_context = _memory_context(active_memories)

    retrieved_snippets = ""
    if resume is None and resolution is not None and resolution.intent.needs_history:
        query = resolution.intent.rewritten or message
        try:
            retrieved_snippets = await runner.history_searcher.history_text(
                principal, query, topic_id=topic_id,
            )
            resolution.intent.trace["history_pre_retrieval"] = "ok"
        except Exception as exc:  # noqa: BLE001 - expose ERROR in context
            logger.warning("[search] history pre-retrieval failed: %s", type(exc).__name__)
            retrieved_snippets = (
                "ERROR：历史检索暂不可用，不能据此断言没有相关旧对话。"
            )
            resolution.intent.trace["history_pre_retrieval"] = "error"

    skills = await runner.skills_for(runner.mount, principal)
    delegated = []
    for spec in await runner.available_delegates(principal):
        desc = AgentConfig.load(spec.target).description or spec.description
        if hasattr(runner.host, "registry"):
            skill_descriptions = [skill_desc for _, skill_desc, _ in runner.host.registry.skills_for(spec.target)]
            if skill_descriptions:
                desc += "；可用能力：" + "；".join(skill_descriptions)
        delegated.append((spec.name, desc))
    system_prompt = build_system_prompt(skills, delegated)
    assembly = None
    if resume is None and resolution is not None:
        topics = list(resolution.topics)
        if resolution.topic:
            existing = next(
                (i for i, topic in enumerate(topics)
                 if topic.get("topic_id") == resolution.topic.get("topic_id")),
                None,
            )
            enriched_topic = {
                **resolution.topic,
                "travel_state": current.get("travel_state"),
                "start_date": current.get("trip_start_date"),
                "end_date": current.get("trip_end_date"),
            }
            if existing is None:
                topics.insert(0, enriched_topic)
            else:
                topics[existing] = enriched_topic
        else:
            enriched_topic = None
        artifact_cards = (
            await store.artifact_cards(principal, cid)
            if hasattr(store, "artifact_cards") else []
        )
        assembly = assemble_topic_context(
            turn.history,
            system_prompt=system_prompt,
            user_message=message,
            intent=resolution.intent,
            current_topic=enriched_topic,
            topics=topics,
            travel_state=current.get("travel_state"),
            artifact_cards=artifact_cards,
            memory_context=memory_context,
            retrieved_snippets=retrieved_snippets,
            budget_tokens=runner.config.context_budget_tokens,
        )
        if enriched_topic and assembly.evicted_current_rows:
            with use_trace(trace), use_model_purpose("memory_topic"):
                schedule_topic_summary(
                    store,
                    getattr(runner, "resolver_llm", None),
                    user_id=principal,
                    conversation_id=cid,
                    topic=enriched_topic,
                    evicted_rows=assembly.evicted_current_rows,
                    travel_state=current.get("travel_state"),
                    char_cap=runner.config.topic_summary_char_cap,
                )
        messages = assembly.messages
    else:
        messages = assemble_context(
            turn.history,
            system_prompt=system_prompt,
            user_message=message,
            memory_context=memory_context,
            retrieved_snippets=retrieved_snippets,
            budget_tokens=runner.config.context_budget_tokens,
        )
    run_context = {
        "user_id": principal,
        "conversation_id": cid,
        "turn_index": tix,
        "travel_state": current.get("travel_state"),
        "previous_itinerary": current.get("previous_itinerary"),
        "current_trip_id": current.get("current_trip_id"),
        "topic_id": topic_id,
        "trip_id": trip_id,
        "user_text": message,
        "intent": resolution.intent.model_dump(mode="json") if resolution else None,
        "rewritten": resolution.intent.rewritten if resolution else message,
        "refresh": req.refresh,
        "history_message_count": (
            assembly.history_message_count if assembly is not None else None
        ),
    }

    async def stream():
        recorder = TurnRecorder()
        persisted = False
        extraction_scheduled = False
        trace_saved = False

        async def persist() -> None:
            nonlocal persisted
            persisted = True
            await finish(principal, cid, tix, recorder.rows, topic_id, trip_id)

        async def persist_trace() -> None:
            nonlocal trace_saved
            await _persist_turn_trace(trace, trace_store)
            trace_saved = True

        yield ev.sse(ev.SESSION, {"session_id": cid})
        if resolution is not None:
            yield ev.sse(ev.INTENT, resolution.event())
        try:
            if resume is not None:
                _, pending = resume
                confirm_started = time.monotonic()
                if req.confirm.approve:
                    confirmed_tool = tool_name(pending["plugin"], pending["tool"])
                    outcome = await runner.host.call(
                        confirmed_tool,
                        pending.get("args") or {},
                        mount="main",
                        user_id=principal,
                        conversation_id=cid,
                        confirmed=True,
                    )
                else:
                    confirmed_tool = tool_name(pending["plugin"], pending["tool"])
                    outcome = failure(ToolStatus.DENIED, "用户取消了该写操作")
                trace.record_tool(
                    confirmed_tool,
                    str(outcome.status),
                    int((time.monotonic() - confirm_started) * 1000),
                    "main",
                )
                for index in range(len(messages) - 1, -1, -1):
                    if messages[index].get("role") == "tool" and \
                            messages[index].get("tool_call_id") == req.confirm.call_id:
                        messages[index] = {
                            "role": "tool",
                            "tool_call_id": req.confirm.call_id,
                            "content": outcome.content,
                        }
                        break
                await store.replace_tool_result(
                    principal, cid, req.confirm.call_id,
                    content=outcome.content, summary=outcome.summary,
                    status=str(outcome.status), duration_ms=outcome.duration_ms,
                )
                yield ev.sse(ev.TOOL_RESULT, {
                    "call_id": req.confirm.call_id, "status": str(outcome.status),
                    "summary": outcome.summary, "duration_ms": outcome.duration_ms,
                    "error_code": outcome.error_code,
                })
            async for event, data in runner.run(messages, recorder, context=run_context):
                if event == ev.TEXT_DELTA:
                    trace.mark_first_token()
                if event == ev.NEED_INPUT:
                    await store.set_pending_need_input(principal, cid, {
                        "topic_id": topic_id,
                        "slot": data.get("field"),
                        "question": data.get("question"),
                        "options": data.get("options") or [],
                    })
                elif event == ev.CONFIRM_REQUIRED:
                    await store.set_pending_confirm(principal, cid, {
                        "call_id": data["call_id"],
                        "plugin": data["plugin"],
                        "tool": data["tool"],
                        "args": data.get("args") or {},
                    })
                if event == ev.ARTIFACT:
                    fields = {k: data[k] for k in ("id", "renderer", "title", "data", "provenance")}
                    await store.save_artifact(principal, cid, tix, data.get("call_id") or "", Artifact(**fields))
                elif event == ev.DONE:
                    ack_appended = _append_assistant_note(recorder, host_note)
                    if ack_appended:
                        trace.mark_first_token()
                        yield ev.sse(
                            ev.TEXT_DELTA,
                            {"agent": "host", "delta": "\n\n" + host_note},
                        )
                    if explicit_memories:
                        yield ev.sse(ev.MEMORY_APPLIED, [
                            {
                                "id": item.id,
                                "category": item.category,
                                "value": item.value,
                                "text": human_value(item.category, item.value),
                            }
                            for item in explicit_memories
                        ])
                    pending_busy = False
                    getter = getattr(store, "get_pending_need_input", None)
                    setter = getattr(store, "set_pending_memory_question", None)
                    if callable(getter):
                        try:
                            pending_busy = (
                                await getter(principal, cid)
                            ) is not None
                        except Exception:  # noqa: BLE001
                            pending_busy = False
                    merge_question_emitted = False
                    if (
                        not had_pending_memory_question
                        and not resolver_paused
                        and not pending_busy
                        and callable(setter)
                        and hasattr(memory_store, "claim_open_merge_question")
                    ):
                        merge_payload = None
                        try:
                            merge_payload = await memory_store.claim_open_merge_question(
                                principal,
                            )
                        except Exception as exc:  # noqa: BLE001
                            logger.warning(
                                "[memory] merge question claim failed: %s",
                                type(exc).__name__,
                            )
                        if merge_payload is not None:
                            try:
                                stored = bool(await setter(
                                    principal, cid,
                                    merge_payload,
                                ))
                            except Exception as exc:  # noqa: BLE001
                                logger.warning(
                                    "[memory] merge question store failed: %s",
                                    type(exc).__name__,
                                )
                                stored = False
                            if stored:
                                yield ev.sse(ev.NEED_INPUT, {
                                    "question": merge_payload.get("question") or "",
                                    "options": merge_payload.get("options") or [],
                                    "field": "memory",
                                })
                                trace.record_memory(
                                    str(merge_payload.get("relation") or "merge"),
                                    "asked", "OK",
                                )
                                merge_question_emitted = True
                            else:
                                release = getattr(
                                    memory_store, "release_merge_question", None,
                                )
                                if callable(release) and merge_payload.get("question_id"):
                                    try:
                                        await release(
                                            principal, merge_payload["question_id"],
                                        )
                                    except Exception:  # noqa: BLE001
                                        pass
                    if memory_question is not None and not merge_question_emitted:
                        if pending_busy or not callable(setter):
                            trace.record_memory(
                                memory_question.kind,
                                "skipped_resolver_pending"
                                if pending_busy else "skipped_unavailable",
                                "SKIPPED",
                            )
                        else:
                            stored = False
                            try:
                                question_category = next(
                                    (
                                        item.category for item in explicit_memories
                                        if item.id == memory_question.new_id
                                    ),
                                    "",
                                )
                                stored = bool(await setter(
                                    principal, cid,
                                    memory_question.pending_payload(
                                        conversation_id=cid, turn_index=tix,
                                        category=question_category,
                                    ),
                                ))
                            except Exception as exc:  # noqa: BLE001
                                logger.warning(
                                    "[memory] pending question store failed: %s",
                                    type(exc).__name__,
                                )
                            if stored:
                                yield ev.sse(
                                    ev.NEED_INPUT, memory_question.event_payload(),
                                )
                                trace.record_memory(
                                    memory_question.kind, "asked", "OK",
                                )
                            else:
                                trace.record_memory(
                                    memory_question.kind,
                                    "skipped_resolver_pending", "SKIPPED",
                                )
                    await persist()
                    trace.set_outcome_from_reason(str(data.get("reason") or "completed"))
                    await persist_trace()
                    yield ev.sse(event, data)
                    if (
                        not extraction_scheduled
                        and not explicit_memories
                        and not forget_outcome.categories
                        and not memory_outcome.suppressed_categories
                    ):
                        extraction_scheduled = True
                        with use_model_purpose("memory_extract"):
                            schedule_memory_extraction(
                                memory_store, getattr(runner, "memory_llm", None),
                                user_id=principal, user_text=message,
                                assistant_text=recorder.full_text,
                                conversation_id=cid, turn_index=tix,
                                trip_id=trip_id,
                            )
                    continue
                yield ev.sse(event, data)
        except SessionStoreUnavailable as exc:
            trace.set_outcome("error", exc.code)
            if not trace_saved:
                await persist_trace()
            yield ev.sse(ev.ERROR, {"code": exc.code, "message": exc.message})
        except Exception as exc:  # noqa: BLE001 - LLM / unexpected failure ends the turn visibly
            logger.warning("[agent] turn failed: %s", type(exc).__name__, exc_info=True)
            if not persisted:
                try:
                    await persist()
                except Exception:  # noqa: BLE001
                    logger.warning("[agent] partial turn not persisted")
            # Do not persist an arbitrary exception ``code``: provider errors can
            # carry upstream text. Unexpected turn failures are visibly emitted
            # as ``llm_error`` regardless of their internal exception field.
            trace.set_outcome("error", "llm_error")
            if not trace_saved:
                await persist_trace()
            yield ev.sse(ev.ERROR, _llm_error(exc))
        finally:
            if not trace_saved:
                if trace.outcome is None:
                    trace.set_outcome("aborted")
                _detach_turn_trace(trace, trace_store)
                trace_saved = True
            if not persisted and recorder.rows:
                # Client went away mid-turn: keep what was produced. Awaiting here
                # would be cancelled by the server's cancel scope, so detach.
                task = asyncio.create_task(
                    finish(principal, cid, tix, recorder.rows, topic_id, trip_id)
                )
                _background.add(task)
                task.add_done_callback(_background.discard)

    return StreamingResponse(_traced_stream(stream(), trace), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/metrics", dependencies=[Depends(require_csrf)])
async def agent_metrics(
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[TurnTraceStore, Depends(get_trace_store)],
    days: int = Query(default=7, ge=1, le=365),
):
    """Return the caller's own turn aggregates for the trailing day window."""
    rows = await store.rows(user_id=principal, days=days)
    return {"days": days, **aggregate_traces(rows)}
