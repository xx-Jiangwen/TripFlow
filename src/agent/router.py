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
from functools import partial
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.plugin_host.auth import AuthStore
from src.plugin_host.runtime import PluginHost
from src.memory.search import ElasticSearchIndex
from src.memory.store import (
    ExplicitWriteOutcome,
    ForgetOutcome,
    MemoryChoiceResult,
    MemoryStore,
)
from src.errors import TripError
from src.auth.deps import get_principal, require_csrf

from . import events as ev
from .actions import save_itinerary_artifact
from .loop import AgentConfig, AgentRunner
from .route.actions import (
    AttractionConfirmAction,
    HotelChoiceAction,
    HotelMergeAction,
    HotelSelectNightsAction,
    HotelSplitAction,
    PartyEditAction,
    RouteChoiceAction,
    RouteRetryAction,
)
from .store import (
    MySQLConversationStore,
)
from src.observability.trace import (
    TurnTrace,
    TurnTraceStore,
    aggregate_traces,
    use_trace,
)
from .turn_service import (
    _background,
    _cancel_done_reason,
    _cancel_trace_outcome,
    _persist_turn_trace,
    prepare_request,
    resolve_turn,
    stream_turn,
)
from .turns import (
    ActiveTurn,
    TURN_REGISTRY,
    TurnInProgress,
)

logger = logging.getLogger("tripflow")

router = APIRouter(prefix="/api/agent", tags=["agent"])

_PUMP_QUEUE_SIZE = 64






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


class SaveItineraryAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_id: str = Field(min_length=1, max_length=128)


class ResumeAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=1)
    discard: bool = False










































class AgentChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str | None = Field(default=None, min_length=1, max_length=64)
    message: str | None = Field(default=None, max_length=4000)
    answer_to: str | None = Field(default=None, min_length=1, max_length=128)
    confirm: ConfirmAction | None = None
    lock: LockAction | None = None
    resume: ResumeAction | None = None
    party: PartyEditAction | None = None
    route_choice: RouteChoiceAction | None = None
    attraction_confirm: AttractionConfirmAction | None = None
    hotel_choice: HotelChoiceAction | None = None
    save_itinerary: SaveItineraryAction | None = None
    hotel_split: HotelSplitAction | None = None
    hotel_select_nights: HotelSelectNightsAction | None = None
    hotel_merge: HotelMergeAction | None = None
    route_retry: RouteRetryAction | None = None
    refresh: bool = False
    interrupt: bool = False
    pause: bool = False

    @model_validator(mode="after")
    def _exactly_one(self) -> "AgentChatRequest":
        if self.answer_to is not None and (
            self.message is None or self.resume is not None
        ):
            raise ValueError("answer_to 只能与 message 一起使用")
        if self.resume is not None:
            if any(value is not None for value in (
                self.confirm, self.lock, self.party, self.route_choice,
                self.attraction_confirm, self.hotel_choice, self.route_retry,
                self.hotel_split, self.hotel_select_nights, self.hotel_merge,
                self.save_itinerary,
            )):
                raise ValueError(
                    "resume 不能与 confirm / lock / party / route_choice / "
                    "attraction_confirm / hotel_choice / hotel_split / "
                    "hotel_select_nights / hotel_merge / route_retry / "
                    "save_itinerary 同时使用",
                )
            if not self.session_id:
                raise ValueError("resume 操作必须提供 session_id")
            if self.refresh or self.interrupt or self.pause:
                raise ValueError("resume 不能与 refresh / interrupt / pause 同时使用")
            if self.message is not None and not self.message.strip():
                raise ValueError("message 不能为空")
            return self
        given = [
            k for k in (
                "message", "confirm", "lock", "party", "route_choice",
                "attraction_confirm", "hotel_choice", "hotel_split",
                "hotel_select_nights", "hotel_merge", "route_retry",
                "save_itinerary",
            )
            if getattr(self, k) is not None
        ]
        if len(given) != 1:
            raise ValueError(
                "message / confirm / lock / resume / party / route_choice / "
                "attraction_confirm / hotel_choice / hotel_split / "
                "hotel_select_nights / hotel_merge / route_retry / "
                "save_itinerary 必须恰有其一",
            )
        if self.message is not None and not self.message.strip():
            raise ValueError("message 不能为空")
        if self.lock is not None and not self.session_id:
            raise ValueError("lock 操作必须提供 session_id")
        if self.party is not None and not self.session_id:
            raise ValueError("party 操作必须提供 session_id")
        if self.route_choice is not None and not self.session_id:
            raise ValueError("route_choice 操作必须提供 session_id")
        if self.attraction_confirm is not None and not self.session_id:
            raise ValueError("attraction_confirm 操作必须提供 session_id")
        if self.hotel_choice is not None and not self.session_id:
            raise ValueError("hotel_choice 操作必须提供 session_id")
        if self.hotel_split is not None and not self.session_id:
            raise ValueError("hotel_split 操作必须提供 session_id")
        if self.hotel_select_nights is not None and not self.session_id:
            raise ValueError("hotel_select_nights 操作必须提供 session_id")
        if self.hotel_merge is not None and not self.session_id:
            raise ValueError("hotel_merge 操作必须提供 session_id")
        if self.route_retry is not None and not self.session_id:
            raise ValueError("route_retry 操作必须提供 session_id")
        if self.save_itinerary is not None and not self.session_id:
            raise ValueError("save_itinerary 操作必须提供 session_id")
        if self.refresh and self.message is None:
            raise ValueError("refresh 只能与 message 一起使用")
        if self.interrupt and self.message is None:
            raise ValueError("interrupt 只能与 message 一起使用")
        if self.pause and self.message is None:
            raise ValueError("pause 只能与 message 一起使用")
        if self.pause and not self.session_id:
            raise ValueError("pause 操作必须提供 session_id")
        if self.pause and self.interrupt:
            raise ValueError("pause 与 interrupt 不能同时使用")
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


class RollbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    turn_index: int = Field(ge=1, le=1_000_000)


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
        from src.embedding import get_embedding_provider

        searcher = ElasticSearchIndex(
            embedding_provider=get_embedding_provider(),
        )
        request.app.state.search_index = searcher
    return searcher


def get_trace_store(request: Request) -> TurnTraceStore:
    return TurnTraceStore(getattr(request.app.state, "trip_pool", None))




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
        return _cancel_done_reason(turn.reason)

    async def finalize_prestart() -> None:
        nonlocal deferred_terminal
        reason = terminal_reason()
        if reason is not None and trace.outcome is None:
            trace.set_outcome(_cancel_trace_outcome(turn.reason))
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


def _terminal_stream(session_id: str | None, reason: str,
                      turn_index: int | None = None) -> Any:
    async def source():
        if session_id:
            payload: dict[str, Any] = {"session_id": session_id}
            if turn_index is not None:
                payload["turn_index"] = turn_index
            yield ev.sse(ev.SESSION, payload)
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


def _artifact_step_display(artifact: dict[str, Any], *, fallback: str) -> str:
    renderer = str(artifact.get("renderer") or "")
    provenance = artifact.get("provenance")
    plugin = (
        str(provenance.get("plugin") or "")
        if isinstance(provenance, dict) else ""
    )
    return {
        "flight-list": "演示机酒 · 航班" if plugin == "flight-hotel-mock" else "航班",
        "hotel-list": "演示机酒 · 酒店" if plugin == "flight-hotel-mock" else "酒店",
        "poi-list": "景点搜索",
        "itinerary": "行程规划",
    }.get(renderer, fallback)


def _conversation_payload(data: dict[str, Any]) -> dict[str, Any]:
    artifacts = list(data.get("artifacts") or [])
    source_messages = list(data.get("messages") or [])
    result_call_ids: set[str] = set()
    for row in source_messages:
        if row.get("role") != "tool":
            continue
        meta = row.get("tool_calls")
        if isinstance(meta, dict) and meta.get("call_id"):
            result_call_ids.add(str(meta["call_id"]))
    by_call = {row.get("tool_call_id"): row for row in artifacts if row.get("tool_call_id")}
    attached: set[str] = set()
    messages: list[dict[str, Any]] = []
    for row in source_messages:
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
                    or nested_call in result_call_ids
                    or str(nested.get("id")) in attached
                ):
                    continue
                artifact_with_call = {**nested, "call_id": nested_call}
                attached.add(str(nested.get("id")))
                nested_name = _artifact_step_display(nested, fallback="结果卡片")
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
                if str(call["id"]) in result_call_ids:
                    continue
                try:
                    args = json.loads(call.get("arguments") or "{}")
                except (TypeError, ValueError):
                    args = call.get("arguments")
                steps.append(_step(
                    str(call["id"]), str(call.get("name") or ""), args,
                    status_value=str(call.get("status") or "RUNNING"),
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
        provenance = artifact.get("provenance")
        if not isinstance(provenance, dict):
            provenance = {}
        plugin = str(provenance.get("plugin") or "")
        tool = str(provenance.get("tool") or "")
        producer = f"{plugin}__{tool}" if plugin and tool else (tool or plugin)
        if not producer:
            producer = str(artifact.get("renderer") or "unknown")
            if producer == "artifact":
                producer = "unknown"
        display_name = _artifact_step_display(
            artifact,
            fallback=str(artifact.get("title") or artifact.get("renderer") or "结果卡片"),
        )
        messages.append({
            "id": f"artifact-{artifact.get('id')}",
            "role": "artifact",
            "text": "",
            "summary": None,
            "tool_steps": [_step(
                call_id,
                producer,
                None,
                status_value="OK",
                display_name=display_name,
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
    pending_need_input = data.get("pending_need_input")
    if isinstance(pending_need_input, dict):
        pending_need_input = ev.normalize_need_input(pending_need_input)
    return {
        **{key: data.get(key) for key in (
            "id", "title", "created_at", "updated_at",
            "pending_confirm", "locks", "paused_task",
        )},
        "pending_need_input": pending_need_input,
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
    host = build_plugin_host(
        await get_registry_for_user(principal),
        pool,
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


def build_plugin_host(
    registry: Any,
    pool: Any,
    *,
    workspace_saver: Any = None,
    argument_filter: Any = None,
) -> PluginHost:
    """Build a real plugin host with the same credential store as chat turns."""
    return PluginHost(
        registry,
        auth_store=AuthStore(pool),
        workspace_saver=workspace_saver,
        argument_filter=argument_filter,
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


@router.delete(
    "/conversations/{conversation_id}/pending-need-input",
    dependencies=[Depends(require_csrf)],
)
async def dismiss_pending_need_input(
    conversation_id: str,
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[MySQLConversationStore, Depends(get_conversation_store)],
):
    cleared = await store.dismiss_pending_need_input(principal, conversation_id)
    had_draft = False
    getter = getattr(store, "get_route_draft", None)
    clearer = getattr(store, "clear_route_draft", None)
    if callable(getter) and callable(clearer):
        had_draft = await getter(principal, conversation_id) is not None
        await clearer(principal, conversation_id)
    return {"cleared": cleared or had_draft}


@router.post(
    "/conversations/{conversation_id}/rollback",
    dependencies=[Depends(require_csrf)],
)
async def rollback_conversation(
    conversation_id: str,
    payload: RollbackRequest,
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[MySQLConversationStore, Depends(get_conversation_store)],
):
    """Delete one user turn and everything after it, then return the detail."""
    active = TURN_REGISTRY.get(conversation_id)
    if active is not None:
        raise TurnInProgress("该对话已有一轮正在执行")
    await store.rollback_turn(principal, conversation_id, payload.turn_index)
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












@router.post("/chat", dependencies=[Depends(require_csrf)])
async def agent_chat(
    req: AgentChatRequest,
    principal: Annotated[str, Depends(get_principal)],
    store: Annotated[MySQLConversationStore, Depends(get_conversation_store)],
    memory_store: Annotated[MemoryStore | _NoopMemoryStore, Depends(get_memory_store)],
    runner: Annotated[AgentRunner, Depends(get_agent_runner)],
    trace_store: Annotated[TurnTraceStore, Depends(get_trace_store)],
):
    runtime = await prepare_request(
        req, principal, store, memory_store, runner, trace_store,
    )
    if runtime.stream_kind == "json":
        return runtime.result_payload
    runtime = await resolve_turn(runtime)
    if runtime.stream_kind == "terminal":
        return StreamingResponse(
            _traced_stream(
                _terminal_stream(
                    runtime.cid, runtime.terminal_reason, runtime.tix,
                ),
                runtime.trace,
            ),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    return StreamingResponse(
        _pumped_stream(
            stream_turn(runtime), runtime.active, runtime.trace, trace_store,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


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
