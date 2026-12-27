"""Testable preparation, resolution, and SSE execution of one agent turn."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import time
import uuid
from contextlib import aclosing
from typing import Any, AsyncIterator

from pydantic import ValidationError

from src.observability.trace import (
    TurnTrace,
    TurnTraceStore,
    use_model_purpose,
    use_trace,
)
from src.errors import TripError
from src.plugin_host.manifest import tool_name
from src.plugin_host.outcome import Artifact, ToolStatus, failure

from . import events as ev
from .intent import TurnIntent
from .loop import AgentConfig, AgentRunner, build_system_prompt
from src.memory.context import render_memory_context
from src.memory.extraction import schedule_memory_extraction
from src.memory.rules import forget_requests, human_value, parse_trigger_clauses
from src.memory.semantic import semantic_config
from src.memory.semantic_llm import parse_memories_with_llm
from src.memory.store import ExplicitWriteOutcome, ForgetOutcome
from .provenance import constraints_fingerprint
from .resolver import ResolverConfig, TurnResolution, TurnResolver
from .route import actions as route_actions
from .route_itinerary import (
    HotelStay,
    itinerary_anchor_keyword_for_stay,
    itinerary_anchor_keywords,
)
from .route_tools import resolve_hotel_tool
from .route_plan import RouteDraft, reprice_route_artifact
from .subagents import DELEGATE_SPECS
from .store import (
    MySQLConversationStore,
    SessionStoreUnavailable,
    TurnFenced,
    task_payload,
    turn_index_context,
)
from .topics import schedule_topic_summary
from .transcript import TurnRecorder, assemble_context, assemble_topic_context
from .turns import (
    ActiveTurn,
    TURN_REGISTRY,
    TaskAlreadySuspended,
    TurnInProgress,
)

logger = logging.getLogger("tripflow")

_background: set[asyncio.Task] = set()
_INTERRUPT_WAIT_S = 5.0
_PERSIST_WAIT_S = 5.0
_HOTEL_STAY_MESSAGES = {
    "split": "拆分住宿并更新酒店推荐",
    "merge": "合并住宿段并更新酒店推荐",
}


def _cancel_done_reason(reason: str | None) -> str | None:
    if reason == "stopped":
        return "stopped"
    if reason == "paused":
        return "paused"
    if reason == "superseded":
        return "interrupted"
    return None


def _cancel_trace_outcome(reason: str | None) -> str:
    if reason == "stopped":
        return "stopped"
    if reason == "paused":
        return "paused"
    if reason == "superseded":
        return "interrupted"
    return "aborted"


async def _persist_turn_trace(trace: TurnTrace, store: TurnTraceStore) -> None:
    try:
        await store.save(trace.summarize())
    except Exception as exc:  # noqa: BLE001 - observability must never fail chat
        logger.warning(
            "[agent] turn trace persist failed: %s", type(exc).__name__,
        )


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
    return "\n".join([
        "用户长期记忆（仅含已生效项；这些是已确认的用户事实）：",
        "若本轮回复确实使用了其中一条，请在回复中自然说明依据。",
        body,
    ])


def _memory_ack(items: list[Any]) -> str:
    if not items:
        return ""
    values = "、".join(
        human_value(item.category, item.value) for item in items[:3]
    )
    return f"已记住：{values}。你可以在“我的偏好”中修改或删除。"


def _hotel_stay_update_summary(
    kind: str,
    data: dict[str, Any],
    affected_keys: list[str],
) -> str:
    action = {
        "split": "拆分",
        "select_nights": "选择酒店并拆分",
        "merge": "合并",
    }.get(kind, "调整")
    status_labels = {
        "empty": "未查到可用酒店",
        "error": "查询失败",
        "timeout": "查询超时",
        "auth": "需要先连接授权",
        "unavailable": "查询暂不可用",
    }
    lines: list[str] = []
    for record in data.get("stays") or []:
        if not isinstance(record, dict):
            continue
        key = str(record.get("stayKey") or "")
        if key not in affected_keys:
            continue
        city = str(record.get("city") or "")
        checkin = str(record.get("checkin") or "")
        checkout = str(record.get("checkout") or "")
        nights = record.get("nights")
        hotels = record.get("hotels")
        hotel_count = len(hotels) if isinstance(hotels, list) else 0
        prefix = f"{city} {checkin} 至 {checkout}（{nights} 晚）"
        if record.get("status") == "ok" and hotel_count:
            lines.append(f"{prefix}有 {hotel_count} 家候选酒店")
        else:
            status = str(record.get("status") or "empty")
            detail = status_labels.get(status, str(record.get("message") or "未查到可用酒店"))
            lines.append(f"{prefix}{detail}")
    body = "；".join(lines) or "住宿段已更新"
    if kind == "select_nights":
        if not affected_keys:
            return "已选择该酒店并保留整段住宿，无需重新推荐。"
        return f"已选择酒店并拆分住宿段，剩余住宿更新如下：{body}。"
    return f"已{action}住宿段并更新酒店推荐：{body}。"


def _append_assistant_note(recorder: TurnRecorder, note: str) -> bool:
    if not note or note in recorder.full_text:
        return False
    for row in reversed(recorder.rows):
        if row.get("role") == "assistant":
            row["content"] = f"{row.get('content') or ''}\n\n{note}".strip()
            return True
    recorder.assistant(note)
    return True


def _skip_unfinished_tool_calls(rows: list[dict[str, Any]]) -> None:
    """Mark unfinished tool calls when the turn was paused mid-call."""
    result_ids: set[str] = set()
    for row in rows:
        if row.get("role") != "tool":
            continue
        meta = row.get("tool_calls")
        if isinstance(meta, dict) and meta.get("call_id"):
            result_ids.add(str(meta["call_id"]))
    for row in rows:
        if row.get("role") == "assistant" and isinstance(row.get("tool_calls"), list):
            for call in row["tool_calls"]:
                if not isinstance(call, dict) or not call.get("id"):
                    continue
                if str(call["id"]) not in result_ids:
                    call["status"] = "SKIPPED"
        elif row.get("role") == "tool":
            meta = row.get("tool_calls")
            if (
                isinstance(meta, dict)
                and meta.get("parent_call_id")
                and meta.get("status") == "RUNNING"
            ):
                meta["status"] = "SKIPPED"


class TurnRuntime:
    """One request's mutable, phase-separated execution state."""

    def __init__(
        self,
        req: Any,
        principal: str,
        store: Any,
        memory_store: Any,
        runner: AgentRunner,
        trace_store: TurnTraceStore,
    ):
        self.req = req
        self.principal = principal
        self.store = store
        self.memory_store = memory_store
        self.runner = runner
        self.trace_store = trace_store
        self.superseded = False
        self.paused_task: dict[str, Any] | None = None
        self.resume_task: dict[str, Any] | None = None
        self.active: ActiveTurn | None = None
        self.paused_old: ActiveTurn | None = None
        self.task_finalized = False
        self.party_action: tuple[dict[str, Any], dict[str, Any]] | None = None
        self.route_choice_action: tuple[dict[str, Any], dict[str, Any]] | None = None
        self.attraction_confirm_action: tuple[dict[str, Any], dict[str, Any]] | None = None
        self.hotel_choice_action: tuple[dict[str, Any], dict[str, Any]] | None = None
        self.hotel_stay_action: dict[str, Any] | None = None
        self.save_itinerary_action: dict[str, Any] | None = None
        self.route_retry_action: dict[str, Any] | None = None
        self.confirm_resume: tuple[str, dict[str, Any]] | None = None
        self.resolution: TurnResolution | None = None
        self.parsed_statements: list[Any] = []
        self.had_pending_memory_question = False
        self.forget_outcome = ForgetOutcome()
        self.forget_preview: list[Any] = []
        self.memory_outcome = ExplicitWriteOutcome()
        self.memory_question: Any = None
        self.explicit_memories: list[Any] = []
        self.messages: list[dict[str, Any]] = []
        self.run_context: dict[str, Any] = {}
        self.route_draft: Any = None
        self.topic_id: str | None = None
        self.trip_id: str | None = None
        self.current: dict[str, Any] = {}
        self.current_history: list[dict[str, Any]] = []
        self.cid = ""
        self.tix = 0
        self.message = ""
        self.skip_resolver = False
        self.stream_kind = "main"
        self.result_payload: Any = None
        self.terminal_reason = ""
        self.answer_confirmation = ""
        self.answer_topic_id: str | None = None
        self.answer_trip_id: str | None = None
        self.locked_item: dict[str, Any] = {}
        self.party_reply = ""
        self.party_artifact_event: dict[str, Any] = {}
        self.party_recorder_rows: list[dict[str, Any]] = []
        self.hotel_pending_resume_call: dict[str, Any] | None = None
        self.route_party_resume_need_input: dict[str, Any] | None = None
        self.resumed_party_artifact_event: dict[str, Any] | None = None
        self.request_kind = self._request_kind()
        self.trace = TurnTrace(principal, self.request_kind)

    def _request_kind(self) -> str:
        req = self.req
        return (
            "resume" if req.resume is not None
            else "lock" if req.lock is not None
            else "party" if req.party is not None
            else "route_choice" if req.route_choice is not None
            else "attraction_confirm" if req.attraction_confirm is not None
            else "hotel_choice" if req.hotel_choice is not None
            else "hotel_split" if req.hotel_split is not None
            else "hotel_select_nights" if req.hotel_select_nights is not None
            else "hotel_merge" if req.hotel_merge is not None
            else "route_retry" if req.route_retry is not None
            else "save_itinerary" if req.save_itinerary is not None
            else "confirm" if req.confirm is not None
            else "refresh" if req.refresh
            else "message"
        )

    async def reserve(
        self, session_id: str | None,
    ) -> tuple[ActiveTurn, ActiveTurn | None]:
        active = TURN_REGISTRY.get(session_id) if session_id else None
        canceled: ActiveTurn | None = None
        if active is not None:
            if not self.req.interrupt and not self.req.pause:
                raise TurnInProgress("该对话已有一轮正在执行")
            canceled = active
            if self.req.interrupt:
                self.superseded = True
                TURN_REGISTRY.cancel(active, "superseded")
            else:
                TURN_REGISTRY.cancel(active, "paused")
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
        ), canceled

    def finish(
        self,
        rows: list[dict[str, Any]],
        topic_id: str | None,
        trip_id: str | None,
    ):
        if isinstance(self.store, MySQLConversationStore):
            return self.store.finish_turn(
                self.principal, self.cid, self.tix, rows,
                topic_id=topic_id, trip_id=trip_id,
            )
        return self.store.finish_turn(self.principal, self.cid, self.tix, rows)

    async def finalize_resume_task(self, status: str) -> None:
        if self.resume_task is None or self.task_finalized:
            return
        finish_task = getattr(self.store, "finish_task", None)
        if callable(finish_task):
            try:
                await finish_task(str(self.resume_task["task_id"]), status)
                self.task_finalized = True
            except Exception as exc:  # noqa: BLE001 - task state must not break the turn
                logger.warning(
                    "[agent] task transition failed: %s", type(exc).__name__,
                )
        else:
            self.task_finalized = True

    async def rollback_claimed_task(self) -> None:
        if self.resume_task is None or self.task_finalized:
            return
        cleanup = asyncio.create_task(self.finalize_resume_task("SUSPENDED"))
        _background.add(cleanup)
        cleanup.add_done_callback(_background.discard)
        try:
            await asyncio.shield(cleanup)
        except BaseException:
            pass

    def canceled_task_status(
        self, reason: str | None, turn: ActiveTurn | None = None,
    ) -> str:
        target = turn or self.active
        if reason in ("paused", "disconnected"):
            if target is not None and target.resume_task_count >= target.resume_task_max:
                return "FAILED"
            return "SUSPENDED"
        if reason in ("stopped", "superseded"):
            return "CANCELED"
        return "FAILED"

    @staticmethod
    def completed_task_status() -> str:
        return "COMPLETED"

    async def abort(self) -> None:
        await self.rollback_claimed_task()
        if self.active is not None and not self.active.finished:
            if self.active.task is not None and not self.active.task.done():
                self.active.task.cancel()
            TURN_REGISTRY.close(self.active)

    async def _claim_turn(self) -> None:
        if self.req.resume is not None:
            if TURN_REGISTRY.get(self.req.session_id) is not None:
                raise TurnInProgress("该对话已有一轮正在执行")
            try:
                if self.req.resume.discard:
                    task = await self.store.discard_task(
                        self.principal,
                        self.req.session_id,
                        self.req.resume.task_id,
                        self.req.resume.version,
                    )
                    self.result_payload = task_payload(task)
                    self.stream_kind = "json"
                    return
                self.resume_task = await self.store.claim_resume(
                    self.principal,
                    self.req.session_id,
                    self.req.resume.task_id,
                    self.req.resume.version,
                )
                self.active = TURN_REGISTRY.open(self.req.session_id)
                self.active.resume_task_id = str(self.resume_task["task_id"])
                self.active.resume_task_count = int(self.resume_task["resume_count"])
                self.active.resume_task_max = int(self.resume_task["max_resume_count"])
                self.active.origin_text = str(self.resume_task["origin_text"])
            except BaseException:
                await self.rollback_claimed_task()
                if self.active is not None:
                    TURN_REGISTRY.close(self.active)
                raise
            return

        if self.req.pause:
            existing = await self.store.get_suspended_task(
                self.principal, self.req.session_id,
            )
            if existing is not None:
                raise TaskAlreadySuspended(
                    "该对话已有暂停中的任务",
                    {"task": task_payload(existing)},
                )
        self.active, self.paused_old = await self.reserve(self.req.session_id)
        if self.req.pause and self.paused_old is not None:
            snapshot = copy.deepcopy(self.paused_old.planner_checkpoint) or None
            if self.paused_old.resume_task_id:
                task = await self.store.get_task(
                    self.principal, self.req.session_id,
                    self.paused_old.resume_task_id,
                )
                if task["status"] == "RESUMING":
                    parked = self.canceled_task_status("paused", self.paused_old)
                    task = await self.store.finish_task(task["task_id"], parked) or task
                updated = await self.store.update_task_planner(
                    task["task_id"], snapshot,
                )
                if updated is not None:
                    task = updated
                self.paused_task = task
            else:
                self.paused_task = await self.store.create_task(
                    self.principal,
                    self.req.session_id,
                    origin_turn_index=int(self.paused_old.turn_index or 1),
                    origin_text=self.paused_old.origin_text or "已暂停的任务",
                    planner=snapshot,
                    max_resume_count=3,
                )

    async def _validate_actions(self) -> None:
        req, store, principal = self.req, self.store, self.principal
        if req.save_itinerary is not None:
            await self._prepare_save_itinerary(req.save_itinerary.artifact_id)
        if req.party is not None:
            artifact = await store.get_artifact_for_conversation(
                principal, req.session_id, req.party.artifact_id,
            )
            if artifact.get("renderer") != "route-compare":
                raise route_actions.ArtifactRendererMismatch(
                    "该结果卡片不是路线比价卡片，无法修改人数和房型",
                )
            try:
                new_data = reprice_route_artifact(
                    artifact.get("data"), req.party.travelers, req.party.room_type,
                )
            except (TypeError, ValueError):
                raise route_actions.PartyUpdateInvalid(
                    "路线卡片数据不完整，无法修改人数和房型",
                ) from None
            self.party_action = (artifact, new_data)
        if req.route_choice is not None:
            artifact = await store.get_artifact_for_conversation(
                principal, req.session_id, req.route_choice.artifact_id,
            )
            if artifact.get("renderer") != "route-compare":
                raise route_actions.ArtifactRendererMismatch(
                    "该结果卡片不是路线比价卡片，无法生成行程",
                )
            prepared = route_actions._prepare_route_choice(
                artifact.get("data"), req.route_choice.route_index,
                route_actions._agent_today(),
            )
            self.route_choice_action = (artifact, prepared)
        if req.attraction_confirm is not None:
            artifact = await store.get_artifact_for_conversation(
                principal, req.session_id, req.attraction_confirm.artifact_id,
            )
            if artifact.get("renderer") != "itinerary":
                raise route_actions.ArtifactRendererMismatch(
                    "该结果卡片不是景点分配卡片，无法推荐酒店",
                )
            prepared = route_actions._prepare_attraction_confirm(artifact)
            self.attraction_confirm_action = (artifact, prepared)
        if req.hotel_choice is not None:
            artifact = await store.get_artifact_for_conversation(
                principal, req.session_id, req.hotel_choice.artifact_id,
            )
            if artifact.get("renderer") != "hotel-list":
                raise route_actions.ArtifactRendererMismatch(
                    "该结果卡片不是酒店选择卡片，无法生成最终行程",
                )
            provenance = artifact.get("provenance")
            provenance = provenance if isinstance(provenance, dict) else {}
            if provenance.get("stage") != "hotel_options":
                raise route_actions.HotelChoiceInvalid(
                    "该结果卡片不是待选酒店阶段，无法生成最终行程",
                )
            selected_hotels = route_actions._resolve_hotel_choice(
                artifact.get("data"), req.hotel_choice.selections,
            )
            draft_id = provenance.get("itinerary_artifact_id")
            if not isinstance(draft_id, str) or not draft_id:
                raise route_actions.HotelChoiceInvalid(
                    "酒店卡片缺少对应的景点分配，请重新确认景点",
                )
            draft = await store.get_artifact_for_conversation(
                principal, req.session_id, draft_id,
            )
            if draft.get("renderer") != "itinerary":
                raise route_actions.HotelChoiceInvalid(
                    "对应的景点分配卡片格式不正确",
                )
            draft_data = draft.get("data")
            if not isinstance(draft_data, dict):
                raise route_actions.HotelChoiceInvalid(
                    "对应的景点分配卡片数据不完整",
                )
            route_id = provenance.get("route_artifact_id")
            if not isinstance(route_id, str) or not route_id:
                raise route_actions.HotelChoiceInvalid(
                    "酒店卡片缺少对应的机票路线，请重新选择路线",
                )
            route_artifact = await store.get_artifact_for_conversation(
                principal, req.session_id, route_id,
            )
            if route_artifact.get("renderer") != "route-compare":
                raise route_actions.HotelChoiceInvalid(
                    "对应的路线卡片格式不正确",
                )
            draft_provenance = draft.get("provenance")
            draft_provenance = (
                draft_provenance if isinstance(draft_provenance, dict) else {}
            )
            route_index = draft_provenance.get("route_index")
            route_data = route_artifact.get("data")
            route_request = (
                route_data.get("request")
                if isinstance(route_data, dict) and isinstance(route_data.get("request"), dict)
                else {}
            )
            travelers = route_request.get("travelers")
            if type(travelers) is not int or not 1 <= travelers <= 9:
                travelers = 1
            room_type = str(route_request.get("room_type") or "大床房").strip()[:20]
            party_confirmed = route_request.get("party_confirmed") is True
            legs = route_actions._route_legs_for_order(
                route_data,
                route_actions._itinerary_city_order(draft_data),
                route_index if isinstance(route_index, int) else None,
            )
            final_plan = {
                "itinerary": draft_data,
                "itinerary_artifact_id": draft_id,
                "itinerary_title": draft.get("title") or "",
                "selected_hotels": selected_hotels,
                "flights": legs,
                "hotel_artifact_id": artifact["id"],
                "route_artifact_id": route_id,
                "travelers": travelers,
                "room_type": room_type,
                "party_confirmed": party_confirmed,
            }
            constraints = {
                "itinerary_artifact_id": draft_id,
                "hotel_artifact_id": artifact["id"],
                "stay_count": len(selected_hotels),
                "flight_count": len(legs),
            }
            final_call = {
                "id": f"host_hotel_choice_{uuid.uuid4().hex[:12]}",
                "name": "delegate_final_itinerary",
                "arguments": json.dumps(
                    {
                        "request": "基于已确认的机票、景点和所选酒店生成最终行程",
                        "constraints": constraints,
                    },
                    ensure_ascii=False,
                ),
            }
            self.hotel_choice_action = (
                artifact,
                {
                    "message": "已选定酒店，生成最终行程",
                    "call": final_call,
                    "final_plan": final_plan,
                },
            )
        if req.hotel_split is not None:
            await self._prepare_hotel_stay_action(
                "split",
                req.hotel_split.artifact_id,
                req.hotel_split.stay_key,
                req.hotel_split.split_date,
            )
        if req.hotel_select_nights is not None:
            await self._prepare_hotel_stay_action(
                "select_nights",
                req.hotel_select_nights.artifact_id,
                req.hotel_select_nights.stay_key,
                hotel_index=req.hotel_select_nights.hotel_index,
                nights=req.hotel_select_nights.nights,
                start_night=req.hotel_select_nights.start_night,
            )
        if req.hotel_merge is not None:
            await self._prepare_hotel_stay_action(
                "merge",
                req.hotel_merge.artifact_id,
                req.hotel_merge.stay_key,
            )
        if req.route_retry is not None:
            await self._prepare_route_retry(req.route_retry.artifact_id)

    async def _prepare_save_itinerary(self, artifact_id: str) -> None:
        artifact = await self.store.get_artifact_for_conversation(
            self.principal, self.req.session_id, artifact_id,
        )
        if artifact.get("renderer") != "itinerary":
            raise route_actions.ArtifactRendererMismatch(
                "该结果卡片不是行程，无法保存到旅行工作区",
            )
        provenance = artifact.get("provenance")
        provenance = provenance if isinstance(provenance, dict) else {}
        if provenance.get("stage") == "attraction":
            raise route_actions.SaveItineraryInvalid(
                "景点分配还是草案，请先确认景点并生成最终行程后再保存",
            )
        payload = artifact.get("data")
        payload = payload if isinstance(payload, dict) else {}
        itinerary = (
            payload.get("itinerary")
            if isinstance(payload.get("itinerary"), dict)
            else payload
        )
        if not isinstance(itinerary.get("days"), list):
            raise route_actions.SaveItineraryInvalid(
                "行程卡片数据不完整，无法保存",
            )
        get_conversation = getattr(self.store, "get_conversation", None)
        if callable(get_conversation):
            conversation = await get_conversation(
                self.principal, self.req.session_id,
            )
            if conversation.get("pending_confirm"):
                raise route_actions.SaveItineraryPending(
                    "当前对话已有待确认操作，请先处理后再保存",
                )

        tool = tool_name("trip-workspace", "save_itinerary")
        args = {"artifact_id": artifact_id}
        outcome = await self.runner.host.call(
            tool,
            args,
            mount="main",
            user_id=self.principal,
            conversation_id=self.req.session_id,
            confirmed=False,
        )
        confirm = outcome.extra.get("confirm_required")
        if outcome.error_code != "confirm_required" or not isinstance(confirm, dict):
            logger.warning(
                "[agent] save itinerary confirmation unavailable: status=%s code=%s",
                outcome.status,
                outcome.error_code,
            )
            logger.debug(
                "[agent] save itinerary host detail: plugin=%s reason=%s",
                "trip-workspace",
                str(outcome.content or "")[:240],
            )
            if outcome.error_code == "disabled":
                raise route_actions.TripWorkspaceDisabled(
                    "旅行工作区已关闭，请到插件中开启后再保存",
                )
            raise route_actions.SaveItineraryUnavailable(
                "保存行程暂不可用，请稍后重试",
            )
        call_id = f"host_save_itinerary_{uuid.uuid4().hex[:12]}"
        confirm_args = confirm.get("args")
        confirm_args = (
            copy.deepcopy(confirm_args)
            if isinstance(confirm_args, dict)
            else args
        )
        self.save_itinerary_action = {
            "artifact_id": artifact_id,
            "artifact_title": str(artifact.get("title") or "行程"),
            "call_id": call_id,
            "tool": tool,
            "args": confirm_args,
            "outcome": outcome,
            "display_name": "保存行程到旅行工作区",
        }

    async def _prepare_hotel_stay_action(
        self,
        kind: str,
        artifact_id: str,
        stay_key: str,
        split_date: str | None = None,
        *,
        hotel_index: int | None = None,
        nights: int | None = None,
        start_night: int = 0,
    ) -> None:
        error_type = {
            "merge": route_actions.HotelMergeInvalid,
            "select_nights": route_actions.HotelSelectNightsInvalid,
        }.get(kind, route_actions.HotelSplitInvalid)
        artifact = await self.store.get_artifact_for_conversation(
            self.principal, self.req.session_id, artifact_id,
        )
        if artifact.get("renderer") != "hotel-list":
            raise route_actions.ArtifactRendererMismatch(
                "该结果卡片不是酒店选择卡片，无法调整住宿",
            )
        provenance = artifact.get("provenance")
        provenance = provenance if isinstance(provenance, dict) else {}
        if provenance.get("stage") != "hotel_options":
            raise error_type("该结果卡片不是待选酒店阶段，无法调整住宿")
        if kind == "merge":
            prepared = route_actions._prepare_hotel_merge(
                artifact.get("data"), stay_key,
            )
        elif kind == "select_nights":
            prepared = route_actions._prepare_hotel_select_nights(
                artifact.get("data"),
                stay_key,
                int(hotel_index) if hotel_index is not None else -1,
                int(nights) if nights is not None else 0,
                int(start_night),
            )
        else:
            prepared = route_actions._prepare_hotel_split(
                artifact.get("data"), stay_key, str(split_date or ""),
            )

        draft_id = provenance.get("itinerary_artifact_id")
        if not isinstance(draft_id, str) or not draft_id:
            raise error_type("酒店卡片缺少对应的景点分配，无法调整住宿")
        draft = await self.store.get_artifact_for_conversation(
            self.principal, self.req.session_id, draft_id,
        )
        draft_data = draft.get("data")
        if draft.get("renderer") != "itinerary" or not isinstance(draft_data, dict):
            raise error_type("对应的景点分配卡片格式不正确，无法调整住宿")

        city_anchors = itinerary_anchor_keywords(draft_data)
        fallback_anchors = [
            str(anchor).strip()[:40]
            for anchor in (prepared.get("fallback_anchors") or [])
            if str(anchor).strip()
        ]
        used_anchors: set[str] = set()
        anchors: dict[str, str] = {}
        affected_stays: list[HotelStay] = []
        if prepared.get("needs_query", True):
            entries = await self.runner.route._deps.mount_entries(
                "transport", self.principal,
            )
            if resolve_hotel_tool(entries) is None:
                raise error_type("酒店查询暂不可用，请稍后再试")
        for raw in prepared.get("affected_stays") or []:
            if not isinstance(raw, dict):
                continue
            city = str(raw.get("city") or "")
            checkin = str(raw.get("checkin") or "")
            checkout = str(raw.get("checkout") or "")
            stay_nights = raw.get("nights")
            stay_key_value = str(raw.get("stayKey") or "")
            if (
                not city
                or not checkin
                or not checkout
                or not stay_key_value
                or type(stay_nights) is not int
                or stay_nights <= 0
            ):
                raise error_type("拆分或合并后的住宿段数据不完整")
            affected_stays.append(HotelStay(
                city=city,
                checkin=checkin,
                checkout=checkout,
                nights=stay_nights,
            ))
            keyword = itinerary_anchor_keyword_for_stay(
                draft_data, city, checkin, checkout,
            )
            if not keyword:
                keyword = next(
                    (
                        candidate
                        for candidate in fallback_anchors
                        if candidate not in used_anchors
                    ),
                    "",
                )
            if not keyword:
                city_anchor = city_anchors.get(city, "")
                if city_anchor and city_anchor not in used_anchors:
                    keyword = city_anchor[:40]
            if keyword:
                anchors[stay_key_value] = keyword
                used_anchors.add(keyword)
        if prepared.get("needs_query", True) and not affected_stays:
            raise error_type("拆分或合并后的住宿段数据不完整")

        route_artifact_id = provenance.get("route_artifact_id")
        self.hotel_stay_action = {
            "kind": kind,
            "message": (
                f"选择酒店并住 {nights} 晚"
                if kind == "select_nights"
                else _HOTEL_STAY_MESSAGES[kind]
            ),
            "artifact": artifact,
            "artifact_id": str(artifact.get("id") or artifact_id),
            "prepared": prepared,
            "affected_stays": affected_stays,
            "anchors": anchors,
            "itinerary_artifact_id": draft_id,
            "route_artifact_id": (
                route_artifact_id.strip()
                if isinstance(route_artifact_id, str)
                and route_artifact_id.strip()
                else None
            ),
        }

    async def _prepare_route_retry(self, artifact_id: str) -> None:
        entry = await self.store.get_artifact_for_conversation(
            self.principal, self.req.session_id, artifact_id,
        )
        renderer = entry.get("renderer")
        provenance = entry.get("provenance")
        provenance = provenance if isinstance(provenance, dict) else {}
        if renderer not in {"route-compare", "itinerary"}:
            raise route_actions.ArtifactRendererMismatch(
                "该结果卡片不是路线或最终行程卡片，无法重试缺失航段",
            )
        if renderer == "itinerary" and provenance.get("stage") != "final":
            raise route_actions.RouteRetryInvalid(
                "只有最终行程卡片可以重试缺失航段",
            )

        if renderer == "route-compare":
            route_artifact = entry
            route_id = str(entry.get("id") or "")
            route_index = None
            order: list[str] = []
            entry_final = False
        else:
            route_id = provenance.get("route_artifact_id")
            route_index = provenance.get("route_index")
            itinerary_id = provenance.get("itinerary_artifact_id")
            if (
                (not isinstance(route_id, str) or not route_id)
                and isinstance(itinerary_id, str) and itinerary_id
            ):
                try:
                    draft = await self.store.get_artifact_for_conversation(
                        self.principal, self.req.session_id, itinerary_id,
                    )
                except Exception:  # noqa: BLE001
                    draft = {}
                draft_provenance = draft.get("provenance")
                draft_provenance = (
                    draft_provenance
                    if isinstance(draft_provenance, dict) else {}
                )
                route_id = draft_provenance.get("route_artifact_id")
                route_index = draft_provenance.get("route_index")
            if not isinstance(route_id, str) or not route_id:
                raise route_actions.RouteRetryInvalid(
                    "最终行程缺少对应的路线卡片，无法重试查询",
                )
            route_artifact = await self.store.get_artifact_for_conversation(
                self.principal, self.req.session_id, route_id,
            )
            if route_artifact.get("renderer") != "route-compare":
                raise route_actions.RouteRetryInvalid(
                    "最终行程对应的路线卡片格式不正确",
                )
            order = route_actions._itinerary_city_order(entry.get("data"))
            entry_final = True

        route_index_value = (
            route_index if type(route_index) is int else None
        )
        missing_legs = route_actions._retryable_route_legs(
            route_artifact.get("data"),
            route_index_value,
            order or None,
        )
        if not missing_legs:
            raise route_actions.RouteRetryInvalid(
                "该卡片没有需要重试的缺失航段",
            )
        self.route_retry_action = {
            "entry_artifact": entry,
            "route_artifact": route_artifact,
            "route_artifact_id": route_id,
            "route_index": route_index_value,
            "order": order,
            "missing_legs": missing_legs,
            "entry_final": entry_final,
        }

    async def prepare(self) -> None:
        await self._claim_turn()
        if self.stream_kind == "json":
            return
        await self._validate_actions()

    async def _start_party(self) -> None:
        req, store, principal = self.req, self.store, self.principal
        artifact, new_data = self.party_action
        travelers = req.party.travelers
        room_type = req.party.room_type
        rooms = (travelers + 1) // 2
        user_message = f"改为 {travelers} 人 · {rooms} 间{room_type}"
        self.party_reply = (
            f"已更新为 {travelers} 人 · {rooms} 间{room_type}，参考价已重新计算。"
        )
        turn = await store.begin_turn(principal, req.session_id, user_message)
        self.active.turn_index = turn.turn_index
        TURN_REGISTRY.rekey(self.active, turn.conversation_id)
        self.cid, self.tix = turn.conversation_id, turn.turn_index
        self.current_history = turn.history
        self.trace.bind_turn(self.cid, self.tix)
        await store.update_artifact_data(
            principal, self.cid, artifact["id"], new_data, turn_index=self.tix,
        )
        route_getter = getattr(store, "get_route_draft", None)
        if callable(route_getter):
            try:
                existing_draft = await route_getter(principal, self.cid)
            except Exception as exc:  # noqa: BLE001 - card update still succeeds
                logger.warning(
                    "[agent] party route draft read failed: %s",
                    type(exc).__name__,
                )
                existing_draft = None
            if isinstance(existing_draft, dict):
                try:
                    draft = RouteDraft.model_validate(existing_draft)
                    updated = RouteDraft.model_validate(
                        draft.model_copy(update={
                            "travelers": travelers,
                            "rooms": None,
                            "room_type": room_type,
                            "party_confirmed": True,
                        }).model_dump(mode="json"),
                    )
                    setter = getattr(store, "set_route_draft", None)
                    if callable(setter):
                        kwargs = (
                            {"turn_index": self.tix}
                            if isinstance(store, MySQLConversationStore) else {}
                        )
                        await setter(
                            principal, self.cid,
                            updated.model_dump(mode="json"),
                            **kwargs,
                        )
                except (ValidationError, Exception) as exc:  # noqa: BLE001
                    logger.warning(
                        "[agent] party route draft update failed: %s",
                        type(exc).__name__,
                    )
        self.current = await store.current_context(principal, self.cid)
        self.party_artifact_event = {
            "id": artifact["id"],
            "renderer": artifact.get("renderer") or "route-compare",
            "title": artifact.get("title") or "多城市路线参考价",
            "data": new_data,
            "provenance": artifact.get("provenance") or {},
        }
        self.stream_kind = "party"

    async def _start_lock(self) -> None:
        req, store, principal = self.req, self.store, self.principal
        locked = await store.lock_artifact(
            principal, req.session_id, req.lock.artifact_id, req.lock.item_index,
        )
        turn = await store.begin_turn(
            principal, req.session_id,
            f"锁定结果卡片 {req.lock.artifact_id} 的第 {req.lock.item_index + 1} 项",
        )
        self.active.turn_index = turn.turn_index
        TURN_REGISTRY.rekey(self.active, turn.conversation_id)
        self.cid, self.tix = turn.conversation_id, turn.turn_index
        self.trace.bind_turn(self.cid, self.tix)
        self.locked_item = locked
        self.current = await store.current_context(principal, self.cid)
        self.stream_kind = "lock"

    async def _begin_turn(self) -> None:
        req, store, principal = self.req, self.store, self.principal
        if req.confirm is not None:
            # Validate and claim the conversation before consuming the pending
            # confirmation so a conflicting turn (or a stale call_id) cannot
            # clear it.  With a session_id, _claim_turn() already registered
            # self.active under that key; rekey() treats that as our own slot.
            cid, _ = await store.get_pending_confirm(
                principal, req.confirm.call_id, req.session_id,
            )
            existing = TURN_REGISTRY.get(cid)
            if existing is not None and existing is not self.active:
                raise TurnInProgress("该对话已有一轮正在执行")
            TURN_REGISTRY.rekey(self.active, cid)
            self.cid, pending = await store.take_pending_confirm(
                principal, req.confirm.call_id, cid,
            )
            existing = TURN_REGISTRY.get(self.cid)
            if existing is not None and existing is not self.active:
                raise TurnInProgress("该对话已有一轮正在执行")
            TURN_REGISTRY.rekey(self.active, self.cid)
            self.message = (
                "用户已确认执行该操作" if req.confirm.approve else "用户已取消该操作"
            )
            turn = await store.begin_turn(principal, self.cid, self.message)
            self.confirm_resume = (self.cid, pending)
        else:
            if self.resume_task is not None:
                note = req.message.strip() if req.message else None
                self.message = (
                    note or f"继续已暂停的任务：{self.resume_task['origin_text']}"
                )
            elif self.route_choice_action is not None:
                self.message = self.route_choice_action[1]["message"]
            elif self.attraction_confirm_action is not None:
                self.message = self.attraction_confirm_action[1]["message"]
            elif self.hotel_choice_action is not None:
                self.message = self.hotel_choice_action[1]["message"]
            elif self.hotel_stay_action is not None:
                self.message = self.hotel_stay_action["message"]
            elif self.save_itinerary_action is not None:
                self.message = "保存到我的行程"
            elif self.route_retry_action is not None:
                self.message = "重试缺失航段"
            else:
                self.message = req.message.strip()
            turn = await store.begin_turn(principal, req.session_id, self.message)

        self.cid, self.tix = turn.conversation_id, turn.turn_index
        self.current_history = turn.history
        self.active.turn_index = self.tix
        if self.resume_task is None:
            self.active.origin_text = self.message
        if self.paused_task is not None:
            self.paused_task = await store.set_task_inserted_turn(
                str(self.paused_task["task_id"]), self.tix,
            )
        TURN_REGISTRY.rekey(self.active, self.cid)
        self.trace.bind_turn(self.cid, self.tix)
        self.skip_resolver = (
            self.confirm_resume is not None
            or self.route_choice_action is not None
            or self.attraction_confirm_action is not None
            or self.hotel_choice_action is not None
            or self.hotel_stay_action is not None
            or self.save_itinerary_action is not None
            or self.route_retry_action is not None
            or (self.resume_task is not None and not req.message)
        )

    async def _answer_pending_memory(self) -> bool:
        if self.skip_resolver:
            return False
        store, memory_store, principal = self.store, self.memory_store, self.principal
        memory_pending = None
        if hasattr(store, "take_pending_memory_question"):
            try:
                memory_pending = await store.take_pending_memory_question(
                    principal, self.cid,
                )
            except Exception as exc:  # noqa: BLE001 - never block the turn
                logger.warning(
                    "[memory] pending question load failed: %s",
                    type(exc).__name__,
                )
                memory_pending = None
        if memory_pending is None:
            return False
        self.had_pending_memory_question = True
        choice = await memory_store.resolve_memory_choice(
            principal, memory_pending, self.message,
        )
        if not choice.answered:
            self.trace.record_memory("question", "closed_unanswered", "SKIPPED")
            return False
        self.trace.record_memory("question", f"answer_{choice.choice}", "OK")
        current = await store.current_context(principal, self.cid)
        self.answer_topic_id = current.get("current_topic_id")
        self.answer_trip_id = current.get("current_trip_id")
        self.answer_confirmation = choice.confirmation
        self.stream_kind = "memory_answer"
        return True

    async def _resolve_intent(self) -> bool:
        store, principal = self.store, self.principal
        message = self.message
        self.forget_preview = forget_requests(message)
        try:
            suppressed_now = await self.memory_store.suppressed_categories(principal)
        except Exception:  # noqa: BLE001
            suppressed_now = set()
        preview_categories = {
            category
            for request in self.forget_preview
            for category in request.categories
        }
        excluded_parse_categories = set(suppressed_now) | preview_categories
        parse_clauses: list[Any] = []
        parse_llm = None
        parse_task: asyncio.Task | None = None

        async def parse_fallback() -> list[Any]:
            with use_trace(self.trace):
                return await parse_memories_with_llm(
                    parse_llm, message, clauses=parse_clauses,
                    excluded_categories=excluded_parse_categories,
                )

        try:
            semantic_cfg = semantic_config(
                getattr(self.memory_store, "semantic", None),
            )
            parse_llm = getattr(self.runner, "memory_llm", None)
            if semantic_cfg.get("llm_parse") and parse_llm is not None:
                parse_clauses = parse_trigger_clauses(message)
        except Exception as exc:  # noqa: BLE001 - parse setup never blocks a turn
            logger.warning(
                "[memory] parse task setup failed: %s", type(exc).__name__,
            )

        resolver_error: BaseException | None = None
        try:
            resolver_llm = getattr(self.runner, "resolver_llm", None)
            if hasattr(store, "resolver_context") and resolver_llm is not None:
                resolver = TurnResolver(
                    store,
                    resolver_llm,
                    ResolverConfig(
                        confidence_threshold=self.runner.config.resolver_confidence_threshold,
                        timeout_s=self.runner.config.resolver_timeout_s,
                    ),
                    history_index=getattr(self.runner, "history_searcher", None),
                )

                async def resolve() -> TurnResolution:
                    with (
                        turn_index_context(self.tix),
                        use_trace(self.trace),
                        use_model_purpose("resolver"),
                    ):
                        return await resolver.resolve(
                            principal, self.cid, message=message, turn_index=self.tix,
                            history=self.current_history, answer_to=self.req.answer_to,
                        )

                resolver_task = asyncio.create_task(resolve())
                TURN_REGISTRY.attach(self.active, resolver_task)
                try:
                    await asyncio.sleep(0)
                    if not resolver_task.done() and parse_clauses:
                        parse_task = asyncio.create_task(parse_fallback())
                    self.resolution = await resolver_task
                except asyncio.CancelledError as exc:
                    resolver_error = exc
                    if parse_task is not None:
                        if not parse_task.done():
                            parse_task.cancel()
                        await asyncio.gather(parse_task, return_exceptions=True)
                    reason = self.active.reason
                    await self.finalize_resume_task(self.canceled_task_status(reason))
                    TURN_REGISTRY.close(self.active)
                    if reason is not None:
                        self.terminal_reason = _cancel_done_reason(reason) or "interrupted"
                        self.trace.set_outcome(_cancel_trace_outcome(reason))
                        await _persist_turn_trace(self.trace, self.trace_store)
                        self.stream_kind = "terminal"
                        return False
                    raise
            else:
                pending_clearer = getattr(
                    store, "clear_pending_need_input", None,
                )
                if callable(pending_clearer):
                    await pending_clearer(
                        principal, self.cid, turn_index=self.tix,
                    )
                self.resolution = TurnResolution(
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
            if (
                parse_task is None
                and resolver_error is None
                and parse_clauses
                and self.resolution is not None
                and not self.resolution.paused
            ):
                parse_task = asyncio.create_task(parse_fallback())
            if parse_task is not None:
                if (
                    resolver_error is not None
                    or (self.resolution is not None and self.resolution.paused)
                ):
                    if not parse_task.done():
                        parse_task.cancel()
                    await asyncio.gather(parse_task, return_exceptions=True)
                else:
                    try:
                        self.parsed_statements = await parse_task
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "[memory] parse fallback failed: %s",
                            type(exc).__name__,
                        )
                        self.parsed_statements = []
        if self.active.reason is not None:
            await self.finalize_resume_task(
                self.canceled_task_status(self.active.reason),
            )
            TURN_REGISTRY.close(self.active)
            self.terminal_reason = (
                _cancel_done_reason(self.active.reason) or "interrupted"
            )
            self.trace.set_outcome(_cancel_trace_outcome(self.active.reason))
            await _persist_turn_trace(self.trace, self.trace_store)
            self.stream_kind = "terminal"
            return False
        return True

    async def save_route_draft(self, draft: dict[str, Any] | None) -> None:
        setter = getattr(self.store, "set_route_draft", None)
        clearer = getattr(self.store, "clear_route_draft", None)
        if not callable(setter) or not callable(clearer):
            return
        kwargs = (
            {"turn_index": self.tix}
            if isinstance(self.store, MySQLConversationStore) else {}
        )
        if draft is None:
            await clearer(self.principal, self.cid, **kwargs)
        else:
            await setter(self.principal, self.cid, draft, **kwargs)

    async def _prepare_context_and_draft(self) -> None:
        store, principal = self.store, self.principal
        self.current = await store.current_context(principal, self.cid)
        self.topic_id = self.current.get("current_topic_id")
        self.trip_id = self.current.get("current_trip_id")
        if self.resolution and self.resolution.topic:
            self.topic_id = self.resolution.topic.get("topic_id")
            self.trip_id = self.resolution.topic.get("trip_id")
        self.canonical_trip_id = self.current.get("current_trip_id")
        self.state_version = int(self.current.get("state_version") or 0)
        self.resolver_paused = bool(
            self.resolution is not None and self.resolution.paused
        )
        self.route_draft = None
        getter = getattr(store, "get_route_draft", None)
        if not self.resolver_paused and callable(getter):
            self.route_draft = await getter(principal, self.cid)
        if (
            self.resolution is not None
            and self.resolution.route_draft is not None
        ):
            self.route_draft = copy.deepcopy(self.resolution.route_draft)
        if self.route_choice_action is not None and self.route_draft is not None:
            _, prepared = self.route_choice_action
            try:
                draft = RouteDraft.model_validate(self.route_draft)
            except ValidationError:
                await self.save_route_draft(None)
                self.route_draft = None
            else:
                constraints = prepared["constraints"]
                destinations = list(prepared["destinations"])
                days_by_city = prepared["days_by_city"]
                synced = draft.model_dump(mode="json")
                synced.update({
                    "origin": constraints.get("origin"),
                    "destinations": destinations,
                    "days_total": constraints["days_total"],
                    "start_date": constraints["start_date"],
                    "end_date": constraints["end_date"],
                    "preferences": constraints.get("preferences"),
                    "days_per_city": [
                        days_by_city[city] for city in destinations
                    ],
                    "order": list(prepared["order"]),
                    "return_to_origin": constraints["return_to_origin"],
                    "travelers": constraints["travelers"],
                    "room_type": prepared.get("room_type") or draft.room_type,
                    "party_confirmed": prepared.get(
                        "party_confirmed", draft.party_confirmed,
                    ),
                    "pending": None,
                    "pending_leg": None,
                    "pending_legs": [],
                    "pending_hotel_keys": [],
                    "date_error": None,
                })
                try:
                    updated = RouteDraft.model_validate(synced)
                except ValidationError:
                    await self.save_route_draft(None)
                    self.route_draft = None
                else:
                    payload = updated.model_dump(mode="json")
                    await self.save_route_draft(payload)
                    self.route_draft = payload
        if (
            self.route_draft is not None
            and self.resolution is not None
            and self.resolution.route_draft is None
            and (
                self.resolution.switched
                or self.resolution.intent.kind in {"switch_topic", "new_topic"}
            )
        ):
            await self.save_route_draft(None)
            self.route_draft = None
        if (
            self.resolution is not None
            and self.resolution.resumed_route_party
        ):
            await self._resume_hotel_party_pending(confirmed=True)
        if (
            self.route_draft is not None
            and self.topic_id
            and any((self.route_choice_action, self.attraction_confirm_action,
                     self.hotel_choice_action))
        ):
            await self._sync_route_travel_state(self.route_draft)

    async def _sync_route_travel_state(
        self,
        raw_draft: Any,
    ) -> None:
        """Mirror confirmed route constraints into the topic travel state."""
        if not isinstance(raw_draft, dict) or not self.topic_id:
            return
        try:
            draft = RouteDraft.model_validate(raw_draft)
        except ValidationError:
            return
        destinations = list(draft.destinations or [])
        if not destinations or draft.start_date is None:
            return
        params: dict[str, Any] = {
            "destinations": destinations,
            "origin": draft.origin,
            "start_date": draft.start_date.isoformat(),
            "end_date": (
                draft.end_date.isoformat() if draft.end_date is not None else None
            ),
            "days": draft.days_total,
            "order": list(draft.order or destinations),
            "days_per_city": dict(zip(
                destinations, draft.days_per_city or [], strict=True,
            )) if draft.days_per_city else None,
            "travelers": draft.travelers,
            "room_type": draft.room_type,
            "party_confirmed": draft.party_confirmed,
        }
        if len(destinations) == 1:
            params["dest"] = destinations[0]
        clean = {key: value for key, value in params.items() if value is not None}
        updater = getattr(self.store, "apply_topic_state", None)
        if not callable(updater):
            return
        _applied, rejected, _state = await updater(
            self.principal,
            self.cid,
            self.topic_id,
            params=clean,
            turn_index=self.tix,
            source=f"route constraints turn {self.tix}",
            explicit_fields=set(),
        )
        refreshed = await self.store.current_context(self.principal, self.cid)
        self.current = {**self.current, **refreshed}
        self.topic_id = self.current.get("current_topic_id") or self.topic_id
        self.trip_id = self.current.get("current_trip_id") or self.trip_id
        self.canonical_trip_id = self.current.get("current_trip_id")
        self.state_version = int(self.current.get("state_version") or 0)
        if rejected:
            logger.info("[route] travel state kept locked fields: %s", rejected)

    async def _resume_hotel_party_pending(self, *, confirmed: bool = False) -> None:
        """Continue a hotel-stage party question without re-running route search."""
        if not confirmed:
            return
        raw = self.route_draft
        if not isinstance(raw, dict):
            return
        if not raw.get("pending_attraction_artifact_id"):
            return
        try:
            draft = RouteDraft.model_validate(raw)
        except ValidationError:
            await self.save_route_draft(None)
            self.route_draft = None
            return
        attraction_id = draft.pending_attraction_artifact_id
        constraints = draft.pending_hotel_constraints
        try:
            artifact = await self.store.get_artifact_for_conversation(
                self.principal, self.cid, str(attraction_id),
            )
        except Exception:  # noqa: BLE001 - direct delegates may retain constraints only
            artifact = None
        if artifact is not None:
            prepared = route_actions._prepare_attraction_confirm(artifact)
            hotel_call = prepared["call"]
            constraints = prepared["constraints"]
        elif isinstance(constraints, dict):
            hotel_call = route_actions._hotel_planner_call(copy.deepcopy(constraints))
        else:
            raise route_actions.AttractionConfirmInvalid(
                "景点分配卡片已失效，请重新生成景点分配后再推荐酒店",
            )

        travelers = int(draft.travelers)
        room_type = str(draft.room_type)
        updated = RouteDraft.model_validate({
            **draft.model_dump(mode="json"),
            "party_confirmed": True,
            "travelers": travelers,
            "room_type": room_type,
            "pending": None,
            "pending_attraction_artifact_id": None,
            "pending_hotel_constraints": None,
            "answer_error": None,
        })
        payload = updated.model_dump(mode="json")
        await self.save_route_draft(payload)
        self.route_draft = payload
        await self._sync_route_travel_state(updated)
        self.hotel_pending_resume_call = hotel_call

        route_id = (
            (constraints or {}).get("route_artifact_id")
            if isinstance(constraints, dict) else None
        )
        if not isinstance(route_id, str) or not route_id:
            route_id = None
        if route_id:
            try:
                route_artifact = await self.store.get_artifact_for_conversation(
                    self.principal, self.cid, route_id,
                )
                if route_artifact.get("renderer") != "route-compare":
                    route_artifact = None
            except Exception:  # noqa: BLE001 - hotel resume still has its own data
                route_artifact = None
            if isinstance(route_artifact, dict):
                new_data = reprice_route_artifact(
                    route_artifact.get("data"), travelers, room_type,
                    rooms=draft.rooms,
                )
                updater = getattr(self.store, "update_artifact_data", None)
                if callable(updater):
                    kwargs = (
                        {"turn_index": self.tix}
                        if isinstance(self.store, MySQLConversationStore) else {}
                    )
                    await updater(
                        self.principal, self.cid, route_id, new_data, **kwargs,
                    )
                self.resumed_party_artifact_event = {
                    "id": route_id,
                    "renderer": "route-compare",
                    "title": route_artifact.get("title") or "多城市路线参考价",
                    "data": new_data,
                    "provenance": route_artifact.get("provenance") or {},
                }

    async def _write_memories(self) -> None:
        store, memory_store = self.store, self.memory_store
        principal, message = self.principal, self.message
        if self.resolver_paused:
            self.trace.record_memory(
                "explicit", "skipped_resolver_paused", "SKIPPED",
            )
            if self.forget_preview:
                self.trace.record_memory(
                    "forget", "skipped_resolver_paused", "SKIPPED",
                )
        elif (
            self.confirm_resume is None
            and self.route_choice_action is None
            and self.attraction_confirm_action is None
            and self.hotel_choice_action is None
            and self.hotel_stay_action is None
            and self.save_itinerary_action is None
            and self.route_retry_action is None
        ):
            try:
                self.forget_outcome = await memory_store.apply_forget_requests(
                    principal, message,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[memory] forget request failed: %s", type(exc).__name__,
                )
                self.forget_outcome = ForgetOutcome()
            try:
                with use_trace(self.trace):
                    self.memory_outcome = await memory_store.apply_explicit_detailed(
                        principal, message,
                        conversation_id=self.cid, turn_index=self.tix,
                        trip_id=self.trip_id,
                        allow_questions=True,
                        blocked_categories=set(self.forget_outcome.categories),
                        parsed_statements=self.parsed_statements,
                        llm=getattr(self.runner, "memory_llm", None),
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[memory] explicit write failed: %s", type(exc).__name__,
                )
        for note in self.memory_outcome.trace:
            self.trace.record_memory(
                str(note.get("relation") or ""),
                str(note.get("action") or ""),
                str(note.get("status") or "OK"),
            )
        if self.memory_outcome.questions:
            self.memory_question = self.memory_outcome.questions[0]
            for extra in self.memory_outcome.questions[1:]:
                self.trace.record_memory(
                    extra.kind, "skipped_multiple_questions", "SKIPPED",
                )
        self.explicit_memories = list(self.memory_outcome.applied)
        memory_ack = _memory_ack(self.explicit_memories)
        category_labels = {
            "diet": "饮食", "mobility": "行动能力", "home": "常住地",
            "companion": "同行", "pace": "节奏", "interest": "兴趣",
        }
        skipped = list(dict.fromkeys([
            *self.memory_outcome.suppressed_categories,
            *self.memory_outcome.blocked_categories,
        ]))
        if skipped:
            labels = [category_labels.get(cat, cat) for cat in skipped]
            memory_ack = (
                memory_ack + (" " if memory_ack else "")
                + f"按你的要求未记录：{'、'.join(labels)}。"
            )
        # ForgetOutcome.notes remains internal for store callers and tests; it
        # must not be surfaced in assistant messages or SSE events.
        self.host_note = memory_ack

    async def _assemble_prompt(self) -> None:
        store, runner = self.store, self.runner
        principal, message = self.principal, self.message
        try:
            active_memories = await self.memory_store.active_for_context(
                principal, trip_id=self.trip_id,
                query=(
                    self.resolution.intent.rewritten
                    if self.resolution else message
                ) or message,
                search=getattr(runner, "history_searcher", None),
                budget_tokens=runner.config.memory_context_tokens,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[memory] context load failed: %s", type(exc).__name__,
            )
            active_memories = []
        memory_context = _memory_context(active_memories)
        retrieved_snippets = ""
        if (
            self.confirm_resume is None
            and self.resolution is not None
            and self.resolution.intent.needs_history
        ):
            query = self.resolution.intent.rewritten or message
            try:
                retrieved_snippets = await runner.history_searcher.history_text(
                    principal, query, topic_id=self.topic_id,
                )
                self.resolution.intent.trace["history_pre_retrieval"] = "ok"
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[search] history pre-retrieval failed: %s",
                    type(exc).__name__,
                )
                retrieved_snippets = (
                    "ERROR：历史检索暂不可用，不能据此断言没有相关旧对话。"
                )
                self.resolution.intent.trace["history_pre_retrieval"] = "error"
        delegated = []
        for spec in await runner.available_delegates(principal):
            desc = AgentConfig.load(spec.target).description or spec.description
            if hasattr(runner.host, "registry"):
                skill_descriptions = [
                    skill.description
                    for skill in runner.host.registry.skills_for(spec.target)
                ]
                if skill_descriptions:
                    desc += "；可用能力：" + "；".join(skill_descriptions)
            delegated.append((spec.name, desc))
        system_prompt = build_system_prompt([], delegated)
        if self.superseded:
            system_prompt += (
                "\n\n上一轮在执行中被用户的新消息打断；其结果基于旧约束，"
                "除非仍然适用，不要直接沿用。"
            )
        if self.resume_task is not None:
            system_prompt += (
                f"\n\n继续已暂停的任务“{self.resume_task['origin_text']}”；"
                "先前的工具调用与结果已在上文；请考虑插入的对话；"
                "不要重复已完成的搜索。"
            )
        assembly = None
        if self.confirm_resume is None and self.resolution is not None:
            topics = list(self.resolution.topics)
            if self.resolution.topic:
                existing = next(
                    (
                        index for index, topic in enumerate(topics)
                        if topic.get("topic_id") == self.resolution.topic.get("topic_id")
                    ),
                    None,
                )
                enriched = {
                    **self.resolution.topic,
                    "travel_state": self.current.get("travel_state"),
                    "start_date": self.current.get("trip_start_date"),
                    "end_date": self.current.get("trip_end_date"),
                }
                if existing is None:
                    topics.insert(0, enriched)
                else:
                    topics[existing] = enriched
            else:
                enriched = None
            artifact_cards = (
                await store.artifact_cards(principal, self.cid)
                if hasattr(store, "artifact_cards") else []
            )
            with turn_index_context(self.tix):
                assembly = assemble_topic_context(
                    self.current_history,
                    system_prompt=system_prompt,
                    user_message=message,
                    intent=self.resolution.intent,
                    current_topic=enriched,
                    topics=topics,
                    travel_state=self.current.get("travel_state"),
                    artifact_cards=artifact_cards,
                    memory_context=memory_context,
                    retrieved_snippets=retrieved_snippets,
                    budget_tokens=runner.config.context_budget_tokens,
                )
                if enriched and assembly.evicted_current_rows:
                    with use_trace(self.trace), use_model_purpose("memory_topic"):
                        schedule_topic_summary(
                            store,
                            getattr(runner, "resolver_llm", None),
                            user_id=principal,
                            conversation_id=self.cid,
                            topic=enriched,
                            evicted_rows=assembly.evicted_current_rows,
                            travel_state=self.current.get("travel_state"),
                            char_cap=runner.config.topic_summary_char_cap,
                        )
            self.messages = assembly.messages
        else:
            self.messages = assemble_context(
                self.current_history,
                system_prompt=system_prompt,
                user_message=message,
                memory_context=memory_context,
                retrieved_snippets=retrieved_snippets,
                budget_tokens=runner.config.context_budget_tokens,
            )
        self.run_context = {
            "user_id": principal,
            "conversation_id": self.cid,
            "turn_index": self.tix,
            "travel_state": self.current.get("travel_state"),
            "state_version": self.state_version,
            "previous_itinerary": self.current.get("previous_itinerary"),
            "current_trip_id": self.canonical_trip_id,
            "topic_id": self.topic_id,
            "trip_id": self.trip_id,
            "user_text": message,
            "answer_to": self.req.answer_to,
            "intent": (
                self.resolution.intent.model_dump(mode="json")
                if self.resolution else None
            ),
            "rewritten": (
                self.resolution.intent.rewritten
                if self.resolution else message
            ),
            "refresh": self.req.refresh,
            "history_message_count": (
                assembly.history_message_count if assembly is not None else None
            ),
            "resume_task": (
                {
                    "task_id": self.resume_task["task_id"],
                    "origin_text": self.resume_task["origin_text"],
                    "note": self.req.message.strip() if self.req.message else None,
                    "planner": self.resume_task.get("planner"),
                }
                if self.resume_task is not None else None
            ),
            "planner_checkpoint": self.active.planner_checkpoint,
            "route_draft": self.route_draft,
            "semantic_plan": (
                self.resolution.semantic_plan
                if self.resolution is not None else None
            ),
            "semantic_route_resume": bool(
                self.resolution is not None
                and self.resolution.route_resume
            ),
            "route_refresh_keys": (
                self.resolution.route_refresh_keys
                if self.resolution is not None else None
            ),
            "save_route_draft": self.save_route_draft,
        }
        if self.route_choice_action is not None:
            self.run_context["route_choice_call"] = self.route_choice_action[1]["call"]
            self.run_context["route_choice_artifact_id"] = (
                self.route_choice_action[0].get("id")
            )
            self.run_context["route_choice_route_index"] = (
                self.req.route_choice.route_index
            )
        if self.attraction_confirm_action is not None:
            self.run_context["hotel_recommend_call"] = (
                self.attraction_confirm_action[1]["call"]
            )
        if self.hotel_pending_resume_call is not None:
            self.run_context["hotel_recommend_call"] = self.hotel_pending_resume_call
        if self.route_party_resume_need_input is not None:
            self.run_context["route_party_need_input"] = (
                self.route_party_resume_need_input
            )
        if self.hotel_choice_action is not None:
            self.run_context["final_itinerary_call"] = (
                self.hotel_choice_action[1]["call"]
            )
            self.run_context["final_plan"] = (
                self.hotel_choice_action[1]["final_plan"]
            )

    async def resolve(self) -> None:
        if self.req.party is not None:
            await self._start_party()
            return
        if self.req.lock is not None:
            await self._start_lock()
            return
        await self._begin_turn()
        if self.hotel_stay_action is not None:
            await self._prepare_hotel_stay_turn()
            return
        if self.save_itinerary_action is not None:
            self.current = await self.store.current_context(
                self.principal, self.cid,
            )
            self.topic_id = self.current.get("current_topic_id")
            self.trip_id = self.current.get("current_trip_id")
            self.canonical_trip_id = self.current.get("current_trip_id")
            self.state_version = int(self.current.get("state_version") or 0)
            self.stream_kind = "save_itinerary"
            return
        if self.route_retry_action is not None:
            await self._prepare_route_retry_turn()
            return
        if await self._answer_pending_memory():
            return
        if not self.skip_resolver:
            if not await self._resolve_intent():
                return
            if (
                self.resolution is not None
                and self.resolution.route_retry_artifact_id
            ):
                await self._prepare_route_retry(
                    self.resolution.route_retry_artifact_id,
                )
                await self._prepare_route_retry_turn()
                return
        await self._prepare_context_and_draft()
        await self._write_memories()
        if self.resolver_paused:
            self.stream_kind = "paused"
            return
        await self._assemble_prompt()

    async def _prepare_route_retry_turn(self) -> None:
        self.current = await self.store.current_context(self.principal, self.cid)
        self.topic_id = self.current.get("current_topic_id")
        self.trip_id = self.current.get("current_trip_id")
        self.canonical_trip_id = self.current.get("current_trip_id")
        self.state_version = int(self.current.get("state_version") or 0)
        getter = getattr(self.store, "get_route_draft", None)
        if callable(getter):
            raw_draft = await getter(self.principal, self.cid)
            if isinstance(raw_draft, dict) and self.topic_id:
                await self._sync_route_travel_state(raw_draft)
        self.stream_kind = "route_retry"

    async def _prepare_hotel_stay_turn(self) -> None:
        self.current = await self.store.current_context(self.principal, self.cid)
        self.topic_id = self.current.get("current_topic_id")
        self.trip_id = self.current.get("current_trip_id")
        self.canonical_trip_id = self.current.get("current_trip_id")
        self.state_version = int(self.current.get("state_version") or 0)
        self.stream_kind = "hotel_stays"


    async def main_stream(self) -> AsyncIterator[str]:
        recorder = TurnRecorder()
        persisted = False
        persist_attempted = False
        extraction_scheduled = False
        trace_saved = False

        async def persist() -> None:
            nonlocal persisted, persist_attempted
            persist_attempted = True
            _skip_unfinished_tool_calls(recorder.rows)
            persisted = await self._persist_shielded(recorder.rows)

        async def persist_trace() -> None:
            nonlocal trace_saved
            await _persist_turn_trace(self.trace, self.trace_store)
            trace_saved = True

        try:
            yield ev.sse(ev.SESSION, {"session_id": self.cid, "turn_index": self.tix})
            if self.resolution is not None:
                yield ev.sse(ev.INTENT, self.resolution.event())
            if self.resumed_party_artifact_event is not None:
                yield ev.sse(ev.ARTIFACT, self.resumed_party_artifact_event)
            if self.confirm_resume is not None:
                _, pending = self.confirm_resume
                confirm_started = time.monotonic()
                if self.req.confirm.approve:
                    confirmed_tool = tool_name(pending["plugin"], pending["tool"])
                    outcome = await self.runner.host.call(
                        confirmed_tool,
                        pending.get("args") or {},
                        mount="main",
                        user_id=self.principal,
                        conversation_id=self.cid,
                        confirmed=True,
                    )
                else:
                    confirmed_tool = tool_name(pending["plugin"], pending["tool"])
                    outcome = failure(ToolStatus.DENIED, "用户取消了该写操作")
                self.trace.record_tool(
                    confirmed_tool,
                    str(outcome.status),
                    int((time.monotonic() - confirm_started) * 1000),
                    "main",
                )
                for index in range(len(self.messages) - 1, -1, -1):
                    if self.messages[index].get("role") == "tool" and \
                            self.messages[index].get("tool_call_id") == self.req.confirm.call_id:
                        self.messages[index] = {
                            "role": "tool",
                            "tool_call_id": self.req.confirm.call_id,
                            "content": outcome.content,
                        }
                        break
                await self.store.replace_tool_result(
                    self.principal, self.cid, self.req.confirm.call_id,
                    content=outcome.content, summary=outcome.summary,
                    status=str(outcome.status), duration_ms=outcome.duration_ms,
                )
                yield ev.sse(ev.TOOL_RESULT, {
                    "call_id": self.req.confirm.call_id, "status": str(outcome.status),
                    "summary": outcome.summary, "duration_ms": outcome.duration_ms,
                    "error_code": outcome.error_code,
                })
            async with aclosing(
                self.runner.run(self.messages, recorder, context=self.run_context),
            ) as runner_events:
                async for event, data in runner_events:
                    if event == ev.NEED_INPUT:
                        data = ev.normalize_need_input(data)
                    if event == ev.TEXT_DELTA:
                        self.trace.mark_first_token()
                    if event == ev.NEED_INPUT:
                        pending = {
                            "topic_id": self.topic_id,
                            "slot": data.get("field"),
                            "question": data.get("question"),
                            "options": data.get("options") or [],
                            "input_type": data["input_type"],
                        }
                        for key in (
                            "min", "max", "travelers", "room_type",
                            "max_travelers", "room_types",
                            "option_sources",
                        ):
                            if key in data:
                                pending[key] = data[key]
                        if isinstance(self.store, MySQLConversationStore):
                            await self.store.set_pending_need_input(
                                self.principal, self.cid, pending, turn_index=self.tix,
                            )
                        else:
                            await self.store.set_pending_need_input(
                                self.principal, self.cid, pending,
                            )
                    elif event == ev.CONFIRM_REQUIRED:
                        if isinstance(self.store, MySQLConversationStore):
                            await self.store.set_pending_confirm(
                                self.principal, self.cid, {
                                    "call_id": data["call_id"],
                                    "plugin": data["plugin"],
                                    "tool": data["tool"],
                                    "args": data.get("args") or {},
                                }, turn_index=self.tix,
                            )
                        else:
                            await self.store.set_pending_confirm(self.principal, self.cid, {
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
                            "trip_id": self.canonical_trip_id,
                            "state_version": self.state_version,
                            "constraints": constraints_fingerprint(
                                str(fields.get("renderer") or ""),
                                self.current.get("travel_state"),
                            ),
                        }
                        fields["provenance"] = provenance
                        await self.store.save_artifact(
                            self.principal, self.cid, self.tix, data.get("call_id") or "",
                            Artifact(**fields),
                        )
                        yield ev.sse(ev.ARTIFACT, {**data, "provenance": provenance})
                        continue
                    if event == ev.DONE:
                        ack_appended = _append_assistant_note(recorder, self.host_note)
                        if ack_appended:
                            self.trace.mark_first_token()
                            yield ev.sse(
                                ev.TEXT_DELTA,
                                {"agent": "host", "delta": "\n\n" + self.host_note},
                            )
                        if self.explicit_memories:
                            yield ev.sse(ev.MEMORY_APPLIED, [
                                {
                                    "id": item.id,
                                    "category": item.category,
                                    "value": item.value,
                                    "text": human_value(item.category, item.value),
                                }
                                for item in self.explicit_memories
                            ])
                        pending_busy = False
                        getter = getattr(self.store, "get_pending_need_input", None)
                        setter = getattr(
                            self.store, "set_pending_memory_question", None,
                        )
                        if callable(getter):
                            try:
                                pending_busy = (
                                    await getter(self.principal, self.cid)
                                ) is not None
                            except Exception:  # noqa: BLE001
                                pending_busy = False
                        merge_question_emitted = False
                        if (
                            not self.had_pending_memory_question
                            and not self.resolver_paused
                            and not pending_busy
                            and callable(setter)
                            and hasattr(self.memory_store, "claim_open_merge_question")
                        ):
                            merge_payload = None
                            try:
                                merge_payload = (
                                    await self.memory_store.claim_open_merge_question(
                                        self.principal,
                                    )
                                )
                            except Exception as exc:  # noqa: BLE001
                                logger.warning(
                                    "[memory] merge question claim failed: %s",
                                    type(exc).__name__,
                                )
                            if merge_payload is not None:
                                try:
                                    stored = bool(await setter(
                                        self.principal, self.cid, merge_payload,
                                    ))
                                except Exception as exc:  # noqa: BLE001
                                    logger.warning(
                                        "[memory] merge question store failed: %s",
                                        type(exc).__name__,
                                    )
                                    stored = False
                                if stored:
                                    yield ev.sse(ev.NEED_INPUT, ev.normalize_need_input({
                                        "question": merge_payload.get("question") or "",
                                        "options": merge_payload.get("options") or [],
                                        "field": "memory",
                                    }))
                                    self.trace.record_memory(
                                        str(
                                            merge_payload.get("relation")
                                            or "merge"
                                        ),
                                        "asked",
                                        "OK",
                                    )
                                    merge_question_emitted = True
                                else:
                                    release = getattr(
                                        self.memory_store,
                                        "release_merge_question",
                                        None,
                                    )
                                    if (
                                        callable(release)
                                        and merge_payload.get("question_id")
                                    ):
                                        try:
                                            await release(
                                                self.principal,
                                                merge_payload["question_id"],
                                            )
                                        except Exception:  # noqa: BLE001
                                            pass
                        if self.memory_question is not None and not merge_question_emitted:
                            if pending_busy or not callable(setter):
                                self.trace.record_memory(
                                    self.memory_question.kind,
                                    "skipped_resolver_pending"
                                    if pending_busy else "skipped_unavailable",
                                    "SKIPPED",
                                )
                            else:
                                stored = False
                                try:
                                    question_category = next(
                                        (
                                            item.category
                                            for item in self.explicit_memories
                                            if item.id == self.memory_question.new_id
                                        ),
                                        "",
                                    )
                                    stored = bool(await setter(
                                        self.principal, self.cid,
                                        self.memory_question.pending_payload(
                                            conversation_id=self.cid,
                                            turn_index=self.tix,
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
                                        ev.NEED_INPUT,
                                        ev.normalize_need_input(
                                            self.memory_question.event_payload(),
                                        ),
                                    )
                                    self.trace.record_memory(
                                        self.memory_question.kind, "asked", "OK",
                                    )
                                else:
                                    self.trace.record_memory(
                                        self.memory_question.kind,
                                        "skipped_resolver_pending",
                                        "SKIPPED",
                                    )
                        await persist()
                        self.trace.set_outcome_from_reason(
                            str(data.get("reason") or "completed")
                        )
                        await persist_trace()
                        await self.finalize_resume_task(self.completed_task_status())
                        done_data = dict(data)
                        if self.paused_task is not None:
                            done_data["paused_task"] = task_payload(self.paused_task)
                        yield ev.sse(event, done_data)
                        if (
                            not extraction_scheduled
                            and not self.explicit_memories
                            and not self.forget_outcome.categories
                            and not self.memory_outcome.suppressed_categories
                        ):
                            extraction_scheduled = True
                            with use_model_purpose("memory_extract"):
                                schedule_memory_extraction(
                                    self.memory_store,
                                    getattr(self.runner, "memory_llm", None),
                                    user_id=self.principal, user_text=self.message,
                                    assistant_text=recorder.full_text,
                                    conversation_id=self.cid, turn_index=self.tix,
                                    trip_id=self.trip_id,
                                )
                        return
                    yield ev.sse(event, data)
        except TurnFenced:
            reason = "interrupted"
            await self.finalize_resume_task("CANCELED")
            if not persisted:
                await persist()
            self.trace.set_outcome(reason)
            await persist_trace()
            yield ev.sse(ev.DONE, {"reason": reason})
            return
        except asyncio.CancelledError:
            cancel_reason = self.active.reason or "disconnected"
            await self.finalize_resume_task(self.canceled_task_status(cancel_reason))
            if not persisted:
                await persist()
            self.trace.set_outcome(_cancel_trace_outcome(cancel_reason))
            if not trace_saved:
                await persist_trace()
            raise
        except SessionStoreUnavailable as exc:
            self.trace.set_outcome("error", exc.code)
            if not trace_saved:
                await persist_trace()
            yield ev.sse(ev.ERROR, {"code": exc.code, "message": exc.message})
        except Exception as exc:  # noqa: BLE001 - LLM / unexpected failure ends the turn visibly
            logger.warning("[agent] turn failed: %s", type(exc).__name__, exc_info=True)
            await self.finalize_resume_task("FAILED")
            if not persisted and recorder.rows:
                await persist()
            self.trace.set_outcome("error", "llm_error")
            if not trace_saved:
                await persist_trace()
            yield ev.sse(ev.ERROR, _llm_error(exc))
        finally:
            if not self.task_finalized and self.active.reason is not None:
                await self.finalize_resume_task(self.canceled_task_status(self.active.reason))
            if not persisted and not persist_attempted and recorder.rows:
                await persist()
            if not trace_saved:
                if self.trace.outcome is None:
                    self.trace.set_outcome(_cancel_trace_outcome(self.active.reason))
                await _persist_turn_trace(self.trace, self.trace_store)

    async def _persist_shielded(self, rows: list[dict[str, Any]]) -> bool:
        task = asyncio.create_task(
            self.finish(rows, self.topic_id, self.trip_id)
        )
        _background.add(task)
        task.add_done_callback(_background.discard)
        try:
            await asyncio.wait_for(asyncio.shield(task), _PERSIST_WAIT_S)
            return True
        except (TimeoutError, asyncio.CancelledError):
            logger.warning("[agent] turn persistence did not finish in time")
            return False

    async def _persist_special_cancelled(
        self,
        rows: list[dict[str, Any]],
        topic_id: str | None,
        trip_id: str | None,
    ) -> bool:
        task = asyncio.create_task(self.finish(rows, topic_id, trip_id))
        _background.add(task)
        task.add_done_callback(_background.discard)
        try:
            await asyncio.wait_for(asyncio.shield(task), _PERSIST_WAIT_S)
            return True
        except (TimeoutError, asyncio.CancelledError):
            logger.warning("[agent] interrupted turn persistence did not finish in time")
            return False

    async def party_stream(self) -> AsyncIterator[str]:
        trace_saved = False
        persisted = False
        persist_attempted = False
        recorder = TurnRecorder()
        recorder.assistant(self.party_reply)
        topic_id = self.current.get("current_topic_id")
        trip_id = self.current.get("current_trip_id")
        try:
            yield ev.sse(
                ev.SESSION, {"session_id": self.cid, "turn_index": self.tix},
            )
            yield ev.sse(ev.ARTIFACT, self.party_artifact_event)
            self.trace.mark_first_token()
            yield ev.sse(
                ev.TEXT_DELTA, {"agent": "host", "delta": self.party_reply},
            )
            await self.finish(recorder.rows, topic_id, trip_id)
            persisted = True
            self.trace.set_outcome("completed")
            await _persist_turn_trace(self.trace, self.trace_store)
            trace_saved = True
            yield ev.sse(ev.DONE, {"reason": "completed"})
        except asyncio.CancelledError:
            reason = self.active.reason or "disconnected"
            if not persisted and not persist_attempted:
                persist_attempted = True
                persisted = await self._persist_special_cancelled(
                    recorder.rows, topic_id, trip_id,
                )
            self.trace.set_outcome(_cancel_trace_outcome(reason))
            if not trace_saved:
                await _persist_turn_trace(self.trace, self.trace_store)
                trace_saved = True
            raise
        finally:
            if not persisted and not persist_attempted and recorder.rows:
                persist_attempted = True
                persisted = await self._persist_special_cancelled(
                    recorder.rows, topic_id, trip_id,
                )
            if not trace_saved:
                if self.trace.outcome is None:
                    self.trace.set_outcome(
                        _cancel_trace_outcome(self.active.reason),
                    )
                await _persist_turn_trace(self.trace, self.trace_store)

    async def hotel_stays_stream(self) -> AsyncIterator[str]:
        action = self.hotel_stay_action
        if action is None:
            raise route_actions.HotelSplitInvalid("缺少需要调整的酒店选择卡片")
        trace_saved = False
        persisted = False
        persist_attempted = False
        recorder = TurnRecorder()
        topic_id = self.current.get("current_topic_id")
        trip_id = self.current.get("current_trip_id")
        try:
            yield ev.sse(
                ev.SESSION, {"session_id": self.cid, "turn_index": self.tix},
            )
            context = {
                "user_id": self.principal,
                "conversation_id": self.cid,
                "turn_index": self.tix,
            }
            cfg = self.runner.route._deps.load_config("trip_planner")
            if action["prepared"].get("needs_query", True):
                hotel_artifact, _stage_events, digest = (
                    await self.runner.route._run_itinerary_hotel_stage(
                        None,
                        None,
                        context,
                        cfg=cfg,
                        parent_call_id=f"hotel_stays:{self.tix}",
                        stays=action["affected_stays"],
                        anchors=action["anchors"],
                        itinerary_artifact_id=action["itinerary_artifact_id"],
                        route_artifact_id=action["route_artifact_id"],
                    )
                )
                if hotel_artifact is None or not isinstance(hotel_artifact.data, dict):
                    raise route_actions.HotelSplitInvalid(
                        digest.strip() or "酒店查询暂不可用，请稍后再试",
                    )
                query_records = hotel_artifact.data.get("stays")
                if not isinstance(query_records, list):
                    raise route_actions.HotelSplitInvalid(
                        "酒店查询结果不完整，住宿方案未更新",
                    )
            else:
                query_records = []
            artifact = action["artifact"]
            new_data = route_actions._merge_hotel_stay_results(
                artifact.get("data"),
                action["prepared"],
                query_records,
            )
            artifact_id = action["artifact_id"]
            await self.store.update_artifact_data(
                self.principal,
                self.cid,
                artifact_id,
                new_data,
                **(
                    {"turn_index": self.tix}
                    if isinstance(self.store, MySQLConversationStore)
                    else {}
                ),
            )
            yield ev.sse(ev.ARTIFACT, {
                "id": artifact_id,
                "renderer": "hotel-list",
                "title": artifact.get("title") or "选择酒店",
                "data": new_data,
                "provenance": artifact.get("provenance") or {},
            })
            message = _hotel_stay_update_summary(
                action["kind"],
                new_data,
                list(action["prepared"].get("affected_keys") or []),
            )
            recorder.assistant(message)
            self.trace.mark_first_token()
            yield ev.sse(ev.TEXT_DELTA, {"agent": "host", "delta": message})
            await self.finish(recorder.rows, topic_id, trip_id)
            persisted = True
            self.trace.set_outcome("completed")
            await _persist_turn_trace(self.trace, self.trace_store)
            trace_saved = True
            yield ev.sse(ev.DONE, {"reason": "completed"})
        except asyncio.CancelledError:
            reason = self.active.reason or "disconnected"
            if not persisted and not persist_attempted:
                persist_attempted = True
                persisted = await self._persist_special_cancelled(
                    recorder.rows, topic_id, trip_id,
                )
            self.trace.set_outcome(_cancel_trace_outcome(reason))
            if not trace_saved:
                await _persist_turn_trace(self.trace, self.trace_store)
                trace_saved = True
            raise
        except SessionStoreUnavailable as exc:
            self.trace.set_outcome("error", exc.code)
            if not trace_saved:
                await _persist_turn_trace(self.trace, self.trace_store)
                trace_saved = True
            yield ev.sse(ev.ERROR, {"code": exc.code, "message": exc.message})
        except Exception as exc:  # noqa: BLE001 - surface a recoverable hotel error
            logger.warning(
                "[agent] hotel stay update failed: %s",
                type(exc).__name__,
                exc_info=True,
            )
            if not trace_saved:
                self.trace.set_outcome("error", "hotel_stays_failed")
                await _persist_turn_trace(self.trace, self.trace_store)
                trace_saved = True
            detail = (
                str(exc.message)
                if isinstance(exc, TripError) and exc.message
                else "住宿段调整失败，请稍后再试"
            )
            yield ev.sse(ev.ERROR, {
                "code": "hotel_stays_failed",
                "message": detail,
            })
        finally:
            if not persisted and not persist_attempted and recorder.rows:
                persist_attempted = True
                persisted = await self._persist_special_cancelled(
                    recorder.rows, topic_id, trip_id,
                )
            if not trace_saved:
                if self.trace.outcome is None:
                    self.trace.set_outcome(
                        _cancel_trace_outcome(self.active.reason),
                    )
                await _persist_turn_trace(self.trace, self.trace_store)

    async def route_retry_stream(self) -> AsyncIterator[str]:
        action = self.route_retry_action
        if action is None:
            raise route_actions.RouteRetryInvalid("缺少待重试的结果卡片")
        trace_saved = False
        persisted = False
        persist_attempted = False
        recorder = TurnRecorder()
        topic_id = self.current.get("current_topic_id")
        trip_id = self.current.get("current_trip_id")
        try:
            yield ev.sse(
                ev.SESSION, {"session_id": self.cid, "turn_index": self.tix},
            )
            if self.resolution is not None:
                yield ev.sse(ev.INTENT, self.resolution.event())
            context = {
                "user_id": self.principal,
                "conversation_id": self.cid,
                "turn_index": self.tix,
            }
            results = await self.runner.route._refresh_missing_route_legs(
                context, action["missing_legs"],
            )
            route_artifact = action["route_artifact"]
            new_data = route_actions._merge_route_retry_results(
                route_artifact.get("data"), results,
            )
            route_id = action["route_artifact_id"]
            await self.store.update_artifact_data(
                self.principal, self.cid, route_id, new_data,
                **(
                    {"turn_index": self.tix}
                    if isinstance(self.store, MySQLConversationStore) else {}
                ),
            )
            route_event = {
                "id": route_id,
                "renderer": "route-compare",
                "title": route_artifact.get("title") or "多城市路线参考价",
                "data": new_data,
                "provenance": route_artifact.get("provenance") or {},
            }
            yield ev.sse(ev.ARTIFACT, route_event)

            success = sum(
                1 for result in results.values()
                if str(getattr(result, "status", "")).lower() == "ok"
            )
            total = len(results)
            if success:
                message = (
                    f"已重试 {total} 个缺失航段，其中 {success} 个查到结果，"
                    "路线参考价已更新。"
                )
            elif any(
                str(getattr(result, "status", "")).lower() == "rate_limited"
                for result in results.values()
            ):
                message = (
                    f"已重试 {total} 个缺失航段，上游当前请求过于频繁，"
                    "请稍后再次重试；价格保持如实留空。"
                )
            else:
                message = (
                    f"已重试 {total} 个缺失航段，仍没有查到可用结果；"
                    "价格保持如实留空。"
                )
            if success < total:
                message += f"仍有 {total - success} 个航段缺失。"

            if action["entry_final"]:
                final_artifact, missing_reason = (
                    await self._recompose_route_retry_final(
                        action, new_data,
                    )
                )
                if final_artifact is not None:
                    with turn_index_context(self.tix):
                        await self.store.save_artifact(
                            self.principal, self.cid, self.tix,
                            "route_retry:final", final_artifact,
                        )
                    yield ev.sse(ev.ARTIFACT, {
                        **final_artifact.to_event(),
                        "call_id": "route_retry:final",
                    })
                    message += "最终行程已按最新航段重新生成。"
                else:
                    message += (
                        missing_reason
                        or "路线已更新，但缺少景点或已选酒店数据，未能重新生成最终行程。"
                    )

            recorder.assistant(message)
            self.trace.mark_first_token()
            yield ev.sse(ev.TEXT_DELTA, {"agent": "host", "delta": message})
            await self.finish(recorder.rows, topic_id, trip_id)
            persisted = True
            self.trace.set_outcome("completed")
            await _persist_turn_trace(self.trace, self.trace_store)
            trace_saved = True
            yield ev.sse(ev.DONE, {"reason": "completed"})
        except asyncio.CancelledError:
            reason = self.active.reason or "disconnected"
            if not persisted and not persist_attempted:
                persist_attempted = True
                persisted = await self._persist_special_cancelled(
                    recorder.rows, topic_id, trip_id,
                )
            self.trace.set_outcome(_cancel_trace_outcome(reason))
            if not trace_saved:
                await _persist_turn_trace(self.trace, self.trace_store)
                trace_saved = True
            raise
        except SessionStoreUnavailable as exc:
            self.trace.set_outcome("error", exc.code)
            if not trace_saved:
                await _persist_turn_trace(self.trace, self.trace_store)
                trace_saved = True
            yield ev.sse(ev.ERROR, {"code": exc.code, "message": exc.message})
        except Exception as exc:  # noqa: BLE001 - surface a recoverable retry error
            logger.warning(
                "[agent] route retry failed: %s", type(exc).__name__, exc_info=True,
            )
            if not trace_saved:
                self.trace.set_outcome("error", "route_retry_failed")
                await _persist_turn_trace(self.trace, self.trace_store)
                trace_saved = True
            yield ev.sse(ev.ERROR, {
                "code": "route_retry_failed",
                "message": "缺失航段重试失败，请稍后再试",
            })
        finally:
            if not persisted and not persist_attempted and recorder.rows:
                persist_attempted = True
                persisted = await self._persist_special_cancelled(
                    recorder.rows, topic_id, trip_id,
                )
            if not trace_saved:
                if self.trace.outcome is None:
                    self.trace.set_outcome(
                        _cancel_trace_outcome(self.active.reason),
                    )
                await _persist_turn_trace(self.trace, self.trace_store)

    async def _recompose_route_retry_final(
        self,
        action: dict[str, Any],
        route_data: dict[str, Any],
    ) -> tuple[Artifact | None, str]:
        entry = action["entry_artifact"]
        provenance = entry.get("provenance")
        provenance = provenance if isinstance(provenance, dict) else {}
        draft_id = provenance.get("itinerary_artifact_id")
        hotel_id = provenance.get("hotel_artifact_id")
        if not isinstance(draft_id, str) or not draft_id:
            return None, "最终行程缺少对应的景点分配数据，未重新合成。"
        if not isinstance(hotel_id, str) or not hotel_id:
            return None, "最终行程缺少已选酒店数据，未重新合成。"
        try:
            draft = await self.store.get_artifact_for_conversation(
                self.principal, self.cid, draft_id,
            )
            hotel_artifact = await self.store.get_artifact_for_conversation(
                self.principal, self.cid, hotel_id,
            )
        except Exception:  # noqa: BLE001
            return None, "对应的景点分配或已选酒店卡片已不存在，未重新合成。"
        draft_data = draft.get("data")
        hotel_data = hotel_artifact.get("data")
        if not isinstance(draft_data, dict) or not isinstance(hotel_data, dict):
            return None, "对应的景点分配或已选酒店数据不完整，未重新合成。"
        selected_rows = [
            row for row in (entry.get("data") or {}).get("hotels", [])
            if isinstance(row, dict)
        ] if isinstance(entry.get("data"), dict) else []
        selections: list[dict[str, Any]] = []
        for stay in hotel_data.get("stays") or []:
            if not isinstance(stay, dict):
                continue
            stay_key = str(
                stay.get("stayKey") or stay.get("stay_key") or "",
            )
            chosen = next(
                (
                    row for row in selected_rows
                    if str(row.get("stayKey") or stay_key) == stay_key
                    and str(row.get("city") or stay.get("city") or "")
                    == str(stay.get("city") or "")
                ),
                None,
            )
            if chosen is None:
                return None, "已选酒店与酒店卡片无法对应，未重新合成最终行程。"
            chosen_name = str(chosen.get("name") or "")
            hotels = [
                hotel for hotel in (stay.get("hotels") or [])
                if isinstance(hotel, dict)
            ]
            index = next(
                (
                    position for position, hotel in enumerate(hotels)
                    if str(hotel.get("name") or "") == chosen_name
                ),
                None,
            )
            matches = [
                position for position, hotel in enumerate(hotels)
                if str(hotel.get("name") or "") == chosen_name
            ]
            if len(matches) > 1:
                index = next(
                    (
                        position for position in matches
                        if (
                            str(hotels[position].get("area") or "")
                            == str(chosen.get("area") or "")
                            and hotels[position].get("price_cny_per_night")
                            == chosen.get("price_cny_per_night")
                        )
                    ),
                    matches[0],
                )
            elif matches:
                index = matches[0]
            if index is None:
                return None, "已选酒店不在原酒店候选中，未重新合成最终行程。"
            selections.append({"stay_key": stay_key, "hotel_index": index})
        try:
            selected_hotels = route_actions._resolve_hotel_choice(
                hotel_data, selections,
            )
        except Exception:  # noqa: BLE001
            return None, "已选酒店数据不完整，未重新合成最终行程。"
        order = action["order"] or route_actions._itinerary_city_order(draft_data)
        route_index = action["route_index"]
        legs = route_actions._route_legs_for_order(
            route_data, order, route_index,
        )
        if not legs:
            return None, "更新后的路线缺少最终行程所需航段，未重新合成。"
        request = route_data.get("request")
        request = request if isinstance(request, dict) else {}
        travelers = request.get("travelers")
        if type(travelers) is not int or not 1 <= travelers <= 9:
            travelers = 1
        final_plan = {
            "itinerary": draft_data,
            "itinerary_artifact_id": draft_id,
            "itinerary_title": draft.get("title") or "",
            "selected_hotels": selected_hotels,
            "flights": legs,
            "hotel_artifact_id": hotel_id,
            "route_artifact_id": action["route_artifact_id"],
            "travelers": travelers,
            "room_type": str(request.get("room_type") or "大床房"),
            "party_confirmed": request.get("party_confirmed") is True,
        }
        outcome, _ = await self.runner.route._run_final_itinerary_planner(
            DELEGATE_SPECS["final_itinerary"],
            {"request": "重试缺失航段后重新合成最终行程"},
            {"final_plan": final_plan},
            "route_retry:final",
        )
        if outcome.artifact is None:
            return None, "最终行程重新合成失败，路线卡片已更新。"
        state = self.current.get("travel_state")
        outcome.artifact.provenance = {
            **outcome.artifact.provenance,
            "trip_id": self.canonical_trip_id,
            "state_version": self.state_version,
            "constraints": constraints_fingerprint("itinerary", state),
        }
        return outcome.artifact, ""

    async def lock_stream(self) -> AsyncIterator[str]:
        trace_saved = False
        persisted = False
        persist_attempted = False
        recorder = TurnRecorder()
        message = f"已锁定「{self.locked_item['name']}」。"
        recorder.assistant(message)
        topic_id = self.current.get("current_topic_id")
        trip_id = self.current.get("current_trip_id")
        try:
            yield ev.sse(
                ev.SESSION, {"session_id": self.cid, "turn_index": self.tix},
            )
            self.trace.mark_first_token()
            yield ev.sse(
                ev.TEXT_DELTA, {"agent": "host", "delta": message},
            )
            await self.finish(recorder.rows, topic_id, trip_id)
            persisted = True
            self.trace.set_outcome("completed")
            await _persist_turn_trace(self.trace, self.trace_store)
            trace_saved = True
            yield ev.sse(ev.DONE, {"reason": "completed"})
        except asyncio.CancelledError:
            reason = self.active.reason or "disconnected"
            if not persisted and not persist_attempted:
                persist_attempted = True
                persisted = await self._persist_special_cancelled(
                    recorder.rows, topic_id, trip_id,
                )
            self.trace.set_outcome(_cancel_trace_outcome(reason))
            if not trace_saved:
                await _persist_turn_trace(self.trace, self.trace_store)
                trace_saved = True
            raise
        finally:
            if not persisted and not persist_attempted and recorder.rows:
                persist_attempted = True
                persisted = await self._persist_special_cancelled(
                    recorder.rows, topic_id, trip_id,
                )
            if not trace_saved:
                if self.trace.outcome is None:
                    self.trace.set_outcome(
                        _cancel_trace_outcome(self.active.reason),
                    )
                await _persist_turn_trace(self.trace, self.trace_store)

    async def memory_answer_stream(self) -> AsyncIterator[str]:
        trace_saved = False
        persisted = False
        persist_attempted = False
        recorder = TurnRecorder()
        recorder.assistant(self.answer_confirmation)

        async def persist_answer() -> None:
            nonlocal persisted, persist_attempted
            persist_attempted = True
            task = asyncio.create_task(self.finish(
                recorder.rows, self.answer_topic_id, self.answer_trip_id,
            ))
            _background.add(task)
            task.add_done_callback(_background.discard)
            try:
                await asyncio.wait_for(asyncio.shield(task), _PERSIST_WAIT_S)
                persisted = True
            except (TimeoutError, asyncio.CancelledError):
                logger.warning("[agent] turn persistence did not finish in time")

        try:
            yield ev.sse(
                ev.SESSION, {"session_id": self.cid, "turn_index": self.tix},
            )
            self.trace.mark_first_token()
            yield ev.sse(
                ev.TEXT_DELTA,
                {"agent": "host", "delta": self.answer_confirmation},
            )
            await persist_answer()
            self.trace.set_outcome("completed")
            await _persist_turn_trace(self.trace, self.trace_store)
            trace_saved = True
            await self.finalize_resume_task("COMPLETED")
            done_data = {"reason": "completed"}
            if self.paused_task is not None:
                done_data["paused_task"] = task_payload(self.paused_task)
            yield ev.sse(ev.DONE, done_data)
        except asyncio.CancelledError:
            reason = self.active.reason or "disconnected"
            await self.finalize_resume_task(self.canceled_task_status(reason))
            if not persisted and not persist_attempted:
                await persist_answer()
            self.trace.set_outcome(_cancel_trace_outcome(reason))
            if not trace_saved:
                await _persist_turn_trace(self.trace, self.trace_store)
                trace_saved = True
            raise
        except SessionStoreUnavailable as exc:
            self.trace.set_outcome("error", exc.code)
            if not trace_saved:
                await _persist_turn_trace(self.trace, self.trace_store)
                trace_saved = True
            yield ev.sse(
                ev.ERROR, {"code": exc.code, "message": exc.message},
            )
        finally:
            if not self.task_finalized and self.active.reason is not None:
                await self.finalize_resume_task(
                    self.canceled_task_status(self.active.reason),
                )
            if not persisted and not persist_attempted:
                await persist_answer()
            if not trace_saved:
                if self.trace.outcome is None:
                    self.trace.set_outcome(
                        _cancel_trace_outcome(self.active.reason),
                    )
                await _persist_turn_trace(self.trace, self.trace_store)

    async def save_itinerary_stream(self) -> AsyncIterator[str]:
        action = self.save_itinerary_action
        if action is None:
            raise route_actions.SaveItineraryInvalid("缺少需要保存的行程卡片")
        recorder = TurnRecorder()
        topic_id = self.current.get("current_topic_id")
        trip_id = self.current.get("current_trip_id")
        persisted = False
        persist_attempted = False
        trace_saved = False
        outcome = action["outcome"]
        call_id = action["call_id"]
        args = action["args"]
        title = action["artifact_title"]
        message = f"请确认是否将「{title}」保存到旅行工作区。"
        try:
            yield ev.sse(
                ev.SESSION, {"session_id": self.cid, "turn_index": self.tix},
            )
            recorder.assistant("", [{
                "id": call_id,
                "name": action["tool"],
                "arguments": json.dumps(args, ensure_ascii=False),
            }])
            recorder.tool(
                call_id=call_id,
                name=action["tool"],
                args=args,
                status=str(outcome.status),
                content=outcome.content,
                summary="等待确认保存行程",
                artifact_id=None,
                duration_ms=outcome.duration_ms,
                error_code=outcome.error_code,
            )
            await self.finish(recorder.rows, topic_id, trip_id)
            persisted = True
            pending = {
                "call_id": call_id,
                "plugin": "trip-workspace",
                "tool": "save_itinerary",
                "args": args,
            }
            if isinstance(self.store, MySQLConversationStore):
                await self.store.set_pending_confirm(
                    self.principal, self.cid, pending, turn_index=self.tix,
                )
            else:
                await self.store.set_pending_confirm(
                    self.principal, self.cid, pending,
                )
            yield ev.sse(ev.TOOL_CALL, {
                "call_id": call_id,
                "parent_call_id": None,
                "agent": "main",
                "tool": action["tool"],
                "display_name": action["display_name"],
                "args_preview": json.dumps(args, ensure_ascii=False),
            })
            yield ev.sse(ev.TOOL_RESULT, {
                "call_id": call_id,
                "status": str(outcome.status),
                "summary": "等待确认保存行程",
                "duration_ms": outcome.duration_ms,
                "error_code": outcome.error_code,
            })
            self.trace.mark_first_token()
            yield ev.sse(ev.TEXT_DELTA, {"agent": "host", "delta": message})
            yield ev.sse(ev.CONFIRM_REQUIRED, {
                "call_id": call_id,
                "plugin": "trip-workspace",
                "tool": "save_itinerary",
                "args": args,
                "description": "确认将这张行程保存到旅行工作区？确认后才会写入我的行程。",
            })
            self.trace.set_outcome("confirm")
            await _persist_turn_trace(self.trace, self.trace_store)
            trace_saved = True
            yield ev.sse(ev.DONE, {"reason": "confirm"})
        except asyncio.CancelledError:
            reason = self.active.reason or "disconnected"
            if not persisted and not persist_attempted:
                persist_attempted = True
                persisted = await self._persist_special_cancelled(
                    recorder.rows, topic_id, trip_id,
                )
            self.trace.set_outcome(_cancel_trace_outcome(reason))
            if not trace_saved:
                await _persist_turn_trace(self.trace, self.trace_store)
            raise
        except SessionStoreUnavailable as exc:
            self.trace.set_outcome("error", exc.code)
            if not trace_saved:
                await _persist_turn_trace(self.trace, self.trace_store)
            yield ev.sse(ev.ERROR, {"code": exc.code, "message": exc.message})
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[agent] prepare save confirmation failed: %s",
                type(exc).__name__,
                exc_info=True,
            )
            if not trace_saved:
                self.trace.set_outcome("error", "save_confirmation_failed")
                await _persist_turn_trace(self.trace, self.trace_store)
            detail = (
                str(exc.message)
                if isinstance(exc, TripError) and exc.message
                else "保存确认暂不可用，请稍后再试"
            )
            yield ev.sse(ev.ERROR, {
                "code": "save_confirmation_failed",
                "message": detail,
            })
        finally:
            if not persisted and not persist_attempted and recorder.rows:
                persist_attempted = True
                persisted = await self._persist_special_cancelled(
                    recorder.rows, topic_id, trip_id,
                )

    async def paused_stream(self) -> AsyncIterator[str]:
        trace_saved = False
        persisted = False
        persist_attempted = False
        intent = self.resolution.intent
        ambiguity = intent.ambiguity
        trace = intent.trace if isinstance(intent.trace, dict) else {}
        reply = str(trace.get("reply") or "需要再确认一下。")
        raw_need_input = trace.get("need_input")
        need_input = (
            raw_need_input
            if isinstance(raw_need_input, dict)
            else {
                "question": ambiguity.question if ambiguity else "请补充信息",
                "options": ambiguity.options if ambiguity else [],
                "field": "topic_mode",
                "input_type": "text",
            }
        )
        normalized_need_input = ev.normalize_need_input(need_input)
        pending = {
            "topic_id": self.topic_id,
            "slot": normalized_need_input.get("field"),
            "field": normalized_need_input.get("field"),
            "question": normalized_need_input.get("question"),
            "options": normalized_need_input.get("options") or [],
            "input_type": normalized_need_input.get("input_type") or "text",
        }
        for key in ("min", "max"):
            if key in normalized_need_input:
                pending[key] = normalized_need_input[key]
        try:
            yield ev.sse(
                ev.SESSION, {"session_id": self.cid, "turn_index": self.tix},
            )
            yield ev.sse(ev.INTENT, self.resolution.event())
            yield ev.sse(ev.TEXT_DELTA, {"agent": "host", "delta": reply})
            if isinstance(self.store, MySQLConversationStore):
                await self.store.set_pending_need_input(
                    self.principal, self.cid, pending, turn_index=self.tix,
                )
            else:
                await self.store.set_pending_need_input(
                    self.principal, self.cid, pending,
                )
            yield ev.sse(ev.NEED_INPUT, normalized_need_input)
            await self.finish(
                [{
                    "role": "assistant",
                    "content": reply,
                    "tool_calls": None,
                    "summary": None,
                }],
                self.topic_id,
                self.trip_id,
            )
            persisted = True
            self.trace.set_outcome("need_input")
            await _persist_turn_trace(self.trace, self.trace_store)
            trace_saved = True
            await self.finalize_resume_task("COMPLETED")
            done_data = {"reason": "need_input"}
            if self.paused_task is not None:
                done_data["paused_task"] = task_payload(self.paused_task)
            yield ev.sse(ev.DONE, done_data)
        except asyncio.CancelledError:
            reason = self.active.reason or "disconnected"
            await self.finalize_resume_task(self.canceled_task_status(reason))
            if not persisted and not persist_attempted:
                persist_attempted = True
                persisted = await self._persist_shielded([])
            self.trace.set_outcome(_cancel_trace_outcome(reason))
            if not trace_saved:
                await _persist_turn_trace(self.trace, self.trace_store)
                trace_saved = True
            raise
        finally:
            if not self.task_finalized and self.active.reason is not None:
                await self.finalize_resume_task(
                    self.canceled_task_status(self.active.reason),
                )
            if not persisted and not persist_attempted:
                persist_attempted = True
                persisted = await self._persist_shielded([])
            if not trace_saved:
                if self.trace.outcome is None:
                    self.trace.set_outcome(
                        _cancel_trace_outcome(self.active.reason),
                    )
                await _persist_turn_trace(self.trace, self.trace_store)

async def resolve_turn(runtime: TurnRuntime) -> TurnRuntime:
    try:
        await runtime.resolve()
    except BaseException:
        await runtime.abort()
        raise
    return runtime


def stream_turn(runtime: TurnRuntime) -> AsyncIterator[str]:
    """Return the SSE iterator for the phase-specific turn variant."""
    streams = {
        "party": runtime.party_stream,
        "route_retry": runtime.route_retry_stream,
        "hotel_stays": runtime.hotel_stays_stream,
        "save_itinerary": runtime.save_itinerary_stream,
        "lock": runtime.lock_stream,
        "memory_answer": runtime.memory_answer_stream,
        "paused": runtime.paused_stream,
        "main": runtime.main_stream,
    }
    return streams[runtime.stream_kind]()

async def prepare_request(
    req: Any,
    principal: str,
    store: Any,
    memory_store: Any,
    runner: AgentRunner,
    trace_store: TurnTraceStore,
) -> TurnRuntime:
    runtime = TurnRuntime(
        req, principal, store, memory_store, runner, trace_store,
    )
    try:
        await runtime.prepare()
    except BaseException:
        await runtime.abort()
        raise
    return runtime
