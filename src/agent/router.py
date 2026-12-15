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
from src.memory.rules import human_value
from src.memory.search import ElasticSearchIndex
from src.memory.store import MemoryStore
from src.trips.errors import TripError
from src.trips.router import get_principal

from . import events as ev
from .actions import save_itinerary_artifact
from .loop import AgentConfig, AgentRunner, build_system_prompt
from .intent import TurnIntent
from .provenance import constraints_fingerprint
from .resolver import ResolverConfig, TurnResolution, TurnResolver
from .store import (
    MySQLConversationStore,
    SessionStoreUnavailable,
    TurnFenced,
    TurnHandle,
    turn_index_context,
)
from .topics import schedule_topic_summary
from .trace import TurnTrace, TurnTraceStore, aggregate_traces, use_trace
from .transcript import TurnRecorder, assemble_context, assemble_topic_context
from .turns import ActiveTurn, TURN_REGISTRY, TurnInProgress

logger = logging.getLogger("tripflow")

router = APIRouter(prefix="/api/agent", tags=["agent"])

_background: set[asyncio.Task] = set()
_INTERRUPT_WAIT_S = 5.0
_PERSIST_WAIT_S = 5.0
_PUMP_QUEUE_SIZE = 64


class _NoopMemoryStore:
    """Keeps lightweight fake conversation stores compatible with the API."""

    async def apply_explicit(self, *_args: Any, **_kwargs: Any) -> list[Any]:
        return []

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
    interrupt: bool = False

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
        if self.interrupt and self.message is None:
            raise ValueError("interrupt 只能与 message 一起使用")
        return self


class CancelTurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(min_length=1, max_length=64)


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
    return MemoryStore(pool)


def get_history_searcher(request: Request) -> Any:
    searcher = getattr(request.app.state, "search_index", None)
    if searcher is None:
        searcher = ElasticSearchIndex()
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


def _pumped_stream(
    source: Any,
    turn: ActiveTurn,
    trace: TurnTrace,
    trace_store: TurnTraceStore | None = None,
) -> Any:
    """Own source production in a task and expose only a bounded queue to SSE."""
    queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=_PUMP_QUEUE_SIZE)
    pump_done = asyncio.Event()
    pump_entered = False
    deferred_terminal: Any | None = None

    def terminal_reason() -> str | None:
        if turn.reason == "stopped":
            return "stopped"
        if turn.reason == "superseded":
            return "interrupted"
        return None

    async def finalize_prestart() -> None:
        nonlocal deferred_terminal
        reason = terminal_reason()
        if reason is not None and trace.outcome is None:
            trace.set_outcome(reason if reason == "stopped" else "interrupted")
            deferred_terminal = ev.sse(ev.DONE, {"reason": reason})
        elif trace.outcome is None:
            trace.set_outcome("aborted")
        if trace_store is not None:
            await _persist_turn_trace(trace, trace_store)
        TURN_REGISTRY.close(turn)
        pump_done.set()

    async def pump() -> None:
        nonlocal pump_entered, deferred_terminal
        pump_entered = True
        current: Any | None = None
        try:
            with use_trace(trace):
                async for item in source:
                    current = item
                    if isinstance(item, str) and item.startswith(f"event: {ev.DONE}\n"):
                        deferred_terminal = item
                    await queue.put(item)
                    if deferred_terminal is item:
                        deferred_terminal = None
        except asyncio.CancelledError:
            if (
                isinstance(current, str)
                and current.startswith(f"event: {ev.DONE}\n")
                and deferred_terminal is not current
            ):
                deferred_terminal = current
        finally:
            aclose = getattr(source, "aclose", None)
            cleanup_cancelled = False
            if aclose is not None:
                try:
                    await aclose()
                except asyncio.CancelledError:
                    cleanup_cancelled = True
                except BaseException:  # noqa: BLE001 - cleanup cannot replace the terminal event
                    logger.debug("[agent] stream cleanup failed", exc_info=True)
            reason = terminal_reason()
            if reason is not None and deferred_terminal is None:
                deferred_terminal = ev.sse(ev.DONE, {"reason": reason})
            TURN_REGISTRY.close(turn)
            pump_done.set()
            if cleanup_cancelled:
                raise asyncio.CancelledError

    task = asyncio.create_task(pump())

    def schedule_prestart_finalize(finished: asyncio.Task) -> None:
        if pump_entered or pump_done.is_set() or not finished.cancelled():
            return
        finalizer = asyncio.create_task(finalize_prestart())
        _background.add(finalizer)
        finalizer.add_done_callback(_background.discard)

    task.add_done_callback(schedule_prestart_finalize)
    TURN_REGISTRY.attach(turn, task)

    async def response():
        terminal_seen = False
        getter: asyncio.Task | None = None
        completed: asyncio.Task | None = None
        try:
            while True:
                if queue.empty():
                    if pump_done.is_set():
                        break
                    getter = asyncio.create_task(queue.get())
                    completed = asyncio.create_task(pump_done.wait())
                    done, _ = await asyncio.wait(
                        {getter, completed},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if getter not in done:
                        getter.cancel()
                        await asyncio.gather(getter, return_exceptions=True)
                        continue
                    completed.cancel()
                    await asyncio.gather(completed, return_exceptions=True)
                    item = getter.result()
                else:
                    item = queue.get_nowait()
                if isinstance(item, str) and item.startswith(f"event: {ev.DONE}\n"):
                    terminal_seen = True
                yield item
            if deferred_terminal is not None and not terminal_seen:
                yield deferred_terminal
        finally:
            # Cancellation of the SSE response must not await: Starlette's cancel
            # scope would immediately cancel cleanup. These calls are synchronous.
            if not pump_done.is_set() and turn.reason is None:
                TURN_REGISTRY.cancel(turn, "disconnected")
            if getter is not None and not getter.done():
                getter.cancel()
            if completed is not None and not completed.done():
                completed.cancel()

    return response()


def _terminal_stream(session_id: str | None, reason: str) -> Any:
    async def source():
        if session_id:
            yield ev.sse(ev.SESSION, {"session_id": session_id})
        yield ev.sse(ev.DONE, {"reason": reason})

    return source()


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
    lines = [
        "用户长期记忆（仅含已生效项；这些是已确认的用户事实）：",
        "若本轮回复确实使用了其中一条，请在回复中自然说明依据。",
    ]
    for item in items:
        lines.append(
            f"- [{item.category}] {human_value(item.category, item.value)}"
        )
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
    superseded = False

    async def reserve(session_id: str | None) -> ActiveTurn:
        nonlocal superseded
        active = TURN_REGISTRY.get(session_id) if session_id else None
        if active is not None:
            if not req.interrupt:
                raise TurnInProgress("该对话已有一轮正在执行")
            superseded = True
            TURN_REGISTRY.cancel(active, "superseded")
            try:
                await asyncio.wait_for(active.closed.wait(), _INTERRUPT_WAIT_S)
                active = None
            except TimeoutError:
                logger.warning(
                    "[agent] interrupted turn %s did not close within %.1fs",
                    active.turn_index, _INTERRUPT_WAIT_S,
                )
        return TURN_REGISTRY.open(
            session_id, replace=(active is not None),
        )

    def finish(user_id: str, conversation_id: str, turn_index: int, rows: list[dict[str, Any]],
               topic_id: str | None, trip_id: str | None):
        if isinstance(store, MySQLConversationStore):
            return store.finish_turn(
                user_id, conversation_id, turn_index, rows,
                topic_id=topic_id, trip_id=trip_id,
            )
        return store.finish_turn(user_id, conversation_id, turn_index, rows)

    active = await reserve(req.session_id)
    try:
        if req.lock is not None:
            locked = await store.lock_artifact(
                principal, req.session_id, req.lock.artifact_id, req.lock.item_index,
            )
            turn = await store.begin_turn(
                principal, req.session_id,
                f"锁定结果卡片 {req.lock.artifact_id} 的第 {req.lock.item_index + 1} 项",
            )
            active.turn_index = turn.turn_index
            TURN_REGISTRY.rekey(active, turn.conversation_id)
            cid, tix = turn.conversation_id, turn.turn_index
            trace.bind_turn(cid, tix)
            current = await store.current_context(principal, cid)

            async def _persist_cancelled() -> bool:
                task = asyncio.create_task(
                    finish(
                        principal, cid, tix, recorder.rows,
                        current.get("current_topic_id"), current.get("current_trip_id"),
                    )
                )
                _background.add(task)
                task.add_done_callback(_background.discard)
                try:
                    await asyncio.wait_for(asyncio.shield(task), _PERSIST_WAIT_S)
                    return True
                except (TimeoutError, asyncio.CancelledError):
                    logger.warning("[agent] interrupted turn persistence did not finish in time")
                    return False

            async def lock_stream():
                trace_saved = False
                persisted = False
                persist_attempted = False
                recorder = TurnRecorder()
                message = f"已锁定「{locked['name']}」，旅行状态版本更新为 {locked['state_version']}。"
                recorder.assistant(message)
                try:
                    yield ev.sse(ev.SESSION, {"session_id": cid})
                    trace.mark_first_token()
                    yield ev.sse(ev.TEXT_DELTA, {"agent": "host", "delta": message})
                    await finish(
                        principal, cid, tix, recorder.rows,
                        current.get("current_topic_id"), current.get("current_trip_id"),
                    )
                    persisted = True
                    trace.set_outcome("completed")
                    await _persist_turn_trace(trace, trace_store)
                    trace_saved = True
                    yield ev.sse(ev.DONE, {"reason": "completed"})
                except asyncio.CancelledError:
                    reason = active.reason or "disconnected"
                    if not persisted and not persist_attempted:
                        persist_attempted = True
                        persisted = await _persist_cancelled()
                    trace.set_outcome(
                        "stopped" if reason == "stopped"
                        else "interrupted" if reason == "superseded"
                        else "aborted",
                    )
                    if not trace_saved:
                        await _persist_turn_trace(trace, trace_store)
                        trace_saved = True
                    raise
                finally:
                    if not persisted and not persist_attempted and recorder.rows:
                        persist_attempted = True
                        persisted = await _persist_cancelled()
                    if not trace_saved:
                        if trace.outcome is None:
                            trace.set_outcome(
                                "stopped" if active.reason == "stopped"
                                else "interrupted" if active.reason == "superseded"
                                else "aborted",
                            )
                        await _persist_turn_trace(trace, trace_store)

            return StreamingResponse(
                _pumped_stream(lock_stream(), active, trace, trace_store),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        resume: tuple[str, dict[str, Any]] | None = None
        resolution: TurnResolution | None = None
        if req.confirm is not None:
            cid, pending = await store.take_pending_confirm(
                principal, req.confirm.call_id, req.session_id,
            )
            existing = TURN_REGISTRY.get(cid)
            if existing is not None:
                raise TurnInProgress("该对话已有一轮正在执行")
            TURN_REGISTRY.rekey(active, cid)
            message = "用户已确认执行该操作" if req.confirm.approve else "用户已取消该操作"
            turn = await store.begin_turn(principal, cid, message)
            resume = (cid, pending)
        else:
            message = req.message.strip()
            turn = await store.begin_turn(principal, req.session_id, message)

        cid, tix = turn.conversation_id, turn.turn_index
        active.turn_index = tix
        # Keep this synchronous: begin_turn to registry visibility must be atomic.
        TURN_REGISTRY.rekey(active, cid)
        trace.bind_turn(cid, tix)

        if resume is None and hasattr(store, "resolver_context"):
            resolver = TurnResolver(
                store,
                getattr(runner, "resolver_llm", None),
                ResolverConfig(
                    confidence_threshold=runner.config.resolver_confidence_threshold,
                    timeout_s=runner.config.resolver_timeout_s,
                ),
                history_index=getattr(runner, "history_searcher", None),
            )

            async def resolve() -> TurnResolution:
                with turn_index_context(tix), use_trace(trace):
                    return await resolver.resolve(
                        principal, cid, message=message, turn_index=tix,
                        history=turn.history,
                    )

            resolver_task = asyncio.create_task(resolve())
            TURN_REGISTRY.attach(active, resolver_task)
            try:
                resolution = await resolver_task
            except asyncio.CancelledError:
                reason = active.reason
                TURN_REGISTRY.close(active)
                if reason is not None:
                    terminal = "stopped" if reason == "stopped" else "interrupted"
                    trace.set_outcome(terminal)
                    await _persist_turn_trace(trace, trace_store)
                    return StreamingResponse(
                        _traced_stream(_terminal_stream(cid, terminal), trace),
                        media_type="text/event-stream",
                        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
                    )
                raise
        elif resume is None:
            resolution = TurnResolution(
                intent=TurnIntent(
                    kind="continue", rewritten=message,
                    source="fallback", confidence=0.0,
                    trace={"model_used": False},
                ),
                topic=None,
                topics=[],
            )

        if active.reason is not None:
            TURN_REGISTRY.close(active)
            terminal = "stopped" if active.reason == "stopped" else "interrupted"
            trace.set_outcome(terminal)
            await _persist_turn_trace(trace, trace_store)
            return StreamingResponse(
                _traced_stream(_terminal_stream(cid, terminal), trace),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        current = await store.current_context(principal, cid)
        topic_id = current.get("current_topic_id")
        trip_id = current.get("current_trip_id")
        if resolution and resolution.topic:
            topic_id = resolution.topic.get("topic_id")
            trip_id = resolution.topic.get("trip_id")
        canonical_trip_id = current.get("current_trip_id")
        state_version = int(current.get("state_version") or 0)

        explicit_memories: list[Any] = []
        if resume is None:
            try:
                explicit_memories = await memory_store.apply_explicit(
                    principal, message,
                    conversation_id=cid, turn_index=tix, trip_id=trip_id,
                )
            except Exception as exc:  # noqa: BLE001 - memory failures never block the turn
                logger.warning("[memory] explicit write failed: %s", type(exc).__name__)
        memory_ack = _memory_ack(explicit_memories)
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
                skill_descriptions = [
                    skill_desc for _, skill_desc, _ in runner.host.registry.skills_for(spec.target)
                ]
                if skill_descriptions:
                    desc += "；可用能力：" + "；".join(skill_descriptions)
            delegated.append((spec.name, desc))
        system_prompt = build_system_prompt(skills, delegated)
        if superseded:
            system_prompt += (
                "\n\n上一轮在执行中被用户的新消息打断；其结果基于旧约束，"
                "除非仍然适用，不要直接沿用。"
            )

        if active.reason is not None:
            TURN_REGISTRY.close(active)
            terminal = "stopped" if active.reason == "stopped" else "interrupted"
            trace.set_outcome(terminal)
            await _persist_turn_trace(trace, trace_store)
            return StreamingResponse(
                _traced_stream(_terminal_stream(cid, terminal), trace),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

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
            with turn_index_context(tix):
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
            "state_version": state_version,
            "previous_itinerary": current.get("previous_itinerary"),
            "current_trip_id": canonical_trip_id,
            "topic_id": topic_id,
            "trip_id": trip_id,
            "user_text": message,
            "intent": resolution.intent.model_dump(mode="json") if resolution else None,
            "rewritten": resolution.intent.rewritten if resolution else message,
            "refresh": req.refresh,
        }

        async def _persist_shielded(recorder_rows: list[dict[str, Any]]) -> bool:
            task = asyncio.create_task(
                finish(principal, cid, tix, recorder_rows, topic_id, trip_id)
            )
            _background.add(task)
            task.add_done_callback(_background.discard)
            try:
                await asyncio.wait_for(asyncio.shield(task), _PERSIST_WAIT_S)
                return True
            except (TimeoutError, asyncio.CancelledError):
                logger.warning("[agent] turn persistence did not finish in time")
                return False

        if resolution is not None and resolution.paused:
            intent = resolution.intent
            ambiguity = intent.ambiguity

            async def paused_stream():
                trace_saved = False
                persisted = False
                persist_attempted = False
                try:
                    yield ev.sse(ev.SESSION, {"session_id": cid})
                    yield ev.sse(ev.INTENT, resolution.event())
                    yield ev.sse(ev.NEED_INPUT, {
                        "question": ambiguity.question if ambiguity else "请选择",
                        "options": ambiguity.options if ambiguity else [],
                        "field": "topic_mode",
                    })
                    await finish(principal, cid, tix, [], topic_id, trip_id)
                    persisted = True
                    trace.set_outcome("need_input")
                    await _persist_turn_trace(trace, trace_store)
                    trace_saved = True
                    yield ev.sse(ev.DONE, {"reason": "need_input"})
                except asyncio.CancelledError:
                    reason = active.reason or "disconnected"
                    if not persisted and not persist_attempted:
                        persist_attempted = True
                        persisted = await _persist_shielded(recorder_rows=[])
                    trace.set_outcome(
                        "stopped" if reason == "stopped"
                        else "interrupted" if reason == "superseded"
                        else "aborted",
                    )
                    if not trace_saved:
                        await _persist_turn_trace(trace, trace_store)
                        trace_saved = True
                    raise
                finally:
                    if not persisted and not persist_attempted:
                        persist_attempted = True
                        persisted = await _persist_shielded(recorder_rows=[])
                    if not trace_saved:
                        if trace.outcome is None:
                            trace.set_outcome(
                                "stopped" if active.reason == "stopped"
                                else "interrupted" if active.reason == "superseded"
                                else "aborted",
                            )
                        await _persist_turn_trace(trace, trace_store)

            return StreamingResponse(
                _pumped_stream(paused_stream(), active, trace, trace_store),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        async def stream():
            recorder = TurnRecorder()
            persisted = False
            persist_attempted = False
            extraction_scheduled = False
            trace_saved = False

            async def persist() -> None:
                nonlocal persisted, persist_attempted
                persist_attempted = True
                persisted = await _persist_shielded(recorder.rows)

            async def persist_trace() -> None:
                nonlocal trace_saved
                await _persist_turn_trace(trace, trace_store)
                trace_saved = True

            try:
                yield ev.sse(ev.SESSION, {"session_id": cid})
                if resolution is not None:
                    yield ev.sse(ev.INTENT, resolution.event())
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
                        if isinstance(store, MySQLConversationStore):
                            await store.set_pending_need_input(
                                principal, cid, {
                                    "topic_id": topic_id,
                                    "slot": data.get("field"),
                                    "question": data.get("question"),
                                    "options": data.get("options") or [],
                                }, turn_index=tix,
                            )
                        else:
                            await store.set_pending_need_input(principal, cid, {
                                "topic_id": topic_id,
                                "slot": data.get("field"),
                                "question": data.get("question"),
                                "options": data.get("options") or [],
                            })
                    elif event == ev.CONFIRM_REQUIRED:
                        if isinstance(store, MySQLConversationStore):
                            await store.set_pending_confirm(
                                principal, cid, {
                                    "call_id": data["call_id"],
                                    "plugin": data["plugin"],
                                    "tool": data["tool"],
                                    "args": data.get("args") or {},
                                }, turn_index=tix,
                            )
                        else:
                            await store.set_pending_confirm(principal, cid, {
                                "call_id": data["call_id"],
                                "plugin": data["plugin"],
                                "tool": data["tool"],
                                "args": data.get("args") or {},
                            })
                    if event == ev.ARTIFACT:
                        fields = {
                            k: data[k]
                            for k in ("id", "renderer", "title", "data", "provenance")
                        }
                        provenance = {
                            **(fields.get("provenance") or {}),
                            "trip_id": canonical_trip_id,
                            "state_version": state_version,
                            "constraints": constraints_fingerprint(
                                str(fields.get("renderer") or ""),
                                current.get("travel_state"),
                            ),
                        }
                        fields["provenance"] = provenance
                        await store.save_artifact(
                            principal, cid, tix, data.get("call_id") or "",
                            Artifact(**fields),
                        )
                        yield ev.sse(ev.ARTIFACT, {**data, "provenance": provenance})
                        continue
                    if event == ev.DONE:
                        ack_appended = _append_assistant_note(recorder, memory_ack)
                        if ack_appended:
                            trace.mark_first_token()
                            yield ev.sse(
                                ev.TEXT_DELTA,
                                {"agent": "host", "delta": "\n\n" + memory_ack},
                            )
                        await persist()
                        trace.set_outcome_from_reason(
                            str(data.get("reason") or "completed")
                        )
                        await persist_trace()
                        yield ev.sse(event, data)
                        if not extraction_scheduled and not explicit_memories:
                            extraction_scheduled = True
                            schedule_memory_extraction(
                                memory_store, getattr(runner, "memory_llm", None),
                                user_id=principal, user_text=message,
                                assistant_text=recorder.full_text,
                                conversation_id=cid, turn_index=tix,
                                trip_id=trip_id,
                            )
                        return
                    yield ev.sse(event, data)
            except TurnFenced:
                reason = "interrupted"
                if not persisted:
                    await persist()
                trace.set_outcome(reason)
                await persist_trace()
                yield ev.sse(ev.DONE, {"reason": reason})
                return
            except asyncio.CancelledError:
                cancel_reason = active.reason or "disconnected"
                if not persisted:
                    await persist()
                outcome = (
                    "stopped" if cancel_reason == "stopped"
                    else "interrupted" if cancel_reason == "superseded"
                    else "aborted"
                )
                trace.set_outcome(outcome)
                if not trace_saved:
                    await persist_trace()
                raise
            except SessionStoreUnavailable as exc:
                trace.set_outcome("error", exc.code)
                if not trace_saved:
                    await persist_trace()
                yield ev.sse(ev.ERROR, {"code": exc.code, "message": exc.message})
            except Exception as exc:  # noqa: BLE001 - LLM / unexpected failure ends the turn visibly
                logger.warning("[agent] turn failed: %s", type(exc).__name__, exc_info=True)
                if not persisted and recorder.rows:
                    await persist()
                trace.set_outcome("error", "llm_error")
                if not trace_saved:
                    await persist_trace()
                yield ev.sse(ev.ERROR, _llm_error(exc))
            finally:
                if not persisted and not persist_attempted and recorder.rows:
                    await persist()
                if not trace_saved:
                    if trace.outcome is None:
                        trace.set_outcome(
                            "stopped" if active.reason == "stopped"
                            else "interrupted" if active.reason == "superseded"
                            else "aborted",
                        )
                    await _persist_turn_trace(trace, trace_store)

        return StreamingResponse(
            _pumped_stream(stream(), active, trace, trace_store),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    except BaseException:
        if not active.finished:
            if active.task is not None and not active.task.done():
                active.task.cancel()
            TURN_REGISTRY.close(active)
        raise


@router.post("/chat/cancel", dependencies=[Depends(require_csrf)])
async def cancel_agent_turn(
    payload: CancelTurnRequest,
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[MySQLConversationStore, Depends(get_conversation_store)],
):
    """Cancel the current server-owned turn without disconnecting its SSE client."""
    await store.current_context(principal, payload.session_id)
    active = TURN_REGISTRY.get(payload.session_id)
    if active is None:
        return {"cancelled": False, "turn_index": None}
    turn_index = active.turn_index
    TURN_REGISTRY.cancel(active, "stopped")
    return {"cancelled": True, "turn_index": turn_index}


@router.get("/metrics", dependencies=[Depends(require_csrf)])
async def agent_metrics(
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[TurnTraceStore, Depends(get_trace_store)],
    days: int = Query(default=7, ge=1, le=365),
):
    """Return the caller's own turn aggregates for the trailing day window."""
    rows = await store.rows(user_id=principal, days=days)
    return {"days": days, **aggregate_traces(rows)}
