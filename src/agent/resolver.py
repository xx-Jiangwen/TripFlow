"""Host orchestration around the semantic state machine.

Natural-language interpretation belongs to :mod:`src.agent.semantic.parser`.
This module only supplies owned context, persists an accepted reduction, and
translates the result into the existing ``TurnIntent`` transport contract.
"""

from __future__ import annotations

import copy
import logging
import time
from dataclasses import dataclass
from typing import Any

from src.destinations import resolve_dest

from .intent import Ambiguity, GuideQuery, TurnIntent
from .semantic.boundaries import BoundaryContext, BoundaryValidator
from .semantic.parser import SemanticParser, SemanticParserConfig, SemanticParseResult
from .semantic.reducer import ReductionResult, SemanticState, StateReducer
from .semantic.schemas import SemanticTurnPlan
from .store import ResolverContext
from .travel_state import AgentTravelState

logger = logging.getLogger("tripflow")


@dataclass(frozen=True)
class ResolverConfig:
    confidence_threshold: float = 0.65
    timeout_s: float = 8.0
    max_topics: int = 20


@dataclass
class TurnResolution:
    intent: TurnIntent
    topic: dict[str, Any] | None
    topics: list[dict[str, Any]]
    switched: bool = False
    paused: bool = False
    route_retry_artifact_id: str | None = None
    route_draft: dict[str, Any] | None = None
    route_resume: bool = False
    resumed_route_party: bool = False
    semantic_plan: dict[str, Any] | None = None
    semantic_trace: dict[str, Any] | None = None
    route_refresh_keys: list[list[str]] | None = None

    @property
    def topic_id(self) -> str | None:
        return self.topic.get("topic_id") if self.topic else self.intent.topic_id

    @property
    def trip_id(self) -> str | None:
        return self.topic.get("trip_id") if self.topic else None

    def event(self) -> dict[str, Any]:
        return {
            "kind": self.intent.kind,
            "topic_id": self.topic_id,
            "topic_title": self.topic.get("title") if self.topic else None,
            "switched": self.switched,
        }


def _raw_tail(history: list[dict[str, Any]], turns: int = 3) -> list[dict[str, Any]]:
    indexes = sorted({int(row.get("turn_index", 0)) for row in history})[-turns:]
    return [row for row in history if int(row.get("turn_index", 0)) in indexes]


def _history_text(history: list[dict[str, Any]]) -> str:
    # Assistant suggestions are not confirmed facts.
    return "\n".join(
        str(row.get("content") or "")
        for row in history
        if row.get("role") == "user"
    )


def _question_payload(question: Any) -> dict[str, Any]:
    return {
        "question": question.question,
        "options": list(question.options),
        "field": question.field,
        "input_type": question.input_type,
        **({"min": question.min} if question.min else {}),
        **({"max": question.max} if question.max else {}),
    }


def _safe_pause(
    *,
    topic: dict[str, Any] | None,
    topics: list[dict[str, Any]],
    message: str,
    reply: str,
    need_input: dict[str, Any],
    source: str,
    confidence: float = 1.0,
    trace: dict[str, Any] | None = None,
) -> TurnResolution:
    intent = TurnIntent(
        kind="answer_rejected",
        topic_id=topic.get("topic_id") if topic else None,
        trip_ref=topic.get("trip_id") if topic else None,
        rewritten=message,
        confidence=confidence,
        source=source,
        ambiguity=Ambiguity(
            question=str(need_input["question"]),
            options=[str(item) for item in need_input.get("options") or []],
        ),
        trace={
            "reply": reply,
            "need_input": need_input,
            "model_used": source == "model",
            **(trace or {}),
        },
    )
    return TurnResolution(
        intent=intent,
        topic=topic,
        topics=topics,
        paused=True,
        semantic_trace=trace,
    )


class TurnResolver:
    """Run parse -> boundary -> reduce -> deterministic question planning."""

    def __init__(
        self,
        store: Any,
        llm: Any = None,
        config: ResolverConfig | None = None,
        history_index: Any = None,
        *,
        semantic_parser: SemanticParser | None = None,
        validator: BoundaryValidator | None = None,
        reducer: StateReducer | None = None,
    ):
        self.store = store
        self.llm = llm
        self.config = config or ResolverConfig()
        self.history_index = history_index
        self.parser = semantic_parser or SemanticParser(
            llm,
            SemanticParserConfig(
                confidence_threshold=self.config.confidence_threshold,
                timeout_s=self.config.timeout_s,
            ),
        )
        self.validator = validator or BoundaryValidator()
        self.reducer = reducer or StateReducer()

    async def resolve(
        self,
        user_id: str,
        conversation_id: str,
        *,
        message: str,
        turn_index: int,
        history: list[dict[str, Any]],
        answer_to: str | None = None,
    ) -> TurnResolution:
        started = time.monotonic()
        ctx = await self.store.resolver_context(user_id, conversation_id)
        pending = await self.store.get_pending_need_input(user_id, conversation_id)
        if isinstance(pending, dict) and pending.get("kind") == "memory":
            pending = None
        current = ctx.current_topic
        previous_route_draft = await self._route_draft(
            user_id, conversation_id,
        )
        parsed = await self.parser.parse(
            message=message,
            travel_state=(current or {}).get("travel_state"),
            route_draft=previous_route_draft,
            pending_question=pending,
            recent_history=_raw_tail(history),
            allowed_actions=[
                "delegate_trip_planner", "delegate_route_planner",
                "delegate_transport", "artifact_get",
                "route_choice", "attraction_confirm", "hotel_choice",
                "hotel_select_nights", "hotel_stay", "save_itinerary",
                "route_retry", "party", "lock",
            ],
            reference_date=ctx.conversation_date,
            topics=ctx.topics,
        )
        if not parsed.ok or parsed.plan is None:
            reply = parsed.message or "没能可靠解析，本轮没有修改行程状态。"
            resolution = _safe_pause(
                topic=current,
                topics=ctx.topics,
                message=message,
                reply=reply,
                need_input={
                    "question": "请换一种更明确的说法重试",
                    "options": [],
                    "field": "message",
                    "input_type": "text",
                },
                source="fallback",
                confidence=0.0,
                trace=parsed.trace,
            )
            resolution.semantic_trace = {
                **parsed.trace,
                "parser_error": parsed.error_code,
                "resolver_latency_ms": int((time.monotonic() - started) * 1000),
            }
            await self._record(user_id, conversation_id, turn_index, resolution)
            return resolution

        plan = parsed.plan
        topic = current
        switched = False
        create_new_topic = False
        pending_slot = str(
            (pending or {}).get("field") or (pending or {}).get("slot") or ""
        )
        if plan.intent == "switch_topic" and plan.topic_id:
            if plan.topic_id not in {str(row.get("topic_id")) for row in ctx.topics}:
                return await self._finish_pause(
                    user_id, conversation_id, turn_index, message, current, ctx,
                    parsed, reply="指定的话题不属于当前会话，本轮没有切换话题。",
                    need_input={
                        "question": "请选择当前会话中的话题",
                        "options": [
                            str(row.get("title") or row.get("topic_id"))
                            for row in ctx.topics[:10]
                        ],
                        "field": "topic_id",
                        "input_type": "text",
                    },
                    started=started,
                )
            topic = await self.store.switch_topic(
                user_id, conversation_id, plan.topic_id,
            )
            switched = bool(current and current["topic_id"] != topic["topic_id"])
            previous_route_draft = None
        elif plan.intent == "new_trip" or (
            current is None
            and plan.intent in {"continue", "update_state", "change_state", "answer"}
            and previous_route_draft is None
            and not pending_slot.startswith("route_")
        ):
            create_new_topic = True
            topic = None
            switched = bool(current)
            previous_route_draft = None
        elif plan.intent == "chitchat" and current is None:
            topic = await self.store.create_topic(
                user_id, conversation_id, turn_index=turn_index,
                title="闲聊", reuse_chitchat=True,
            )

        snapshot = await self._snapshot(
            user_id, conversation_id, topic,
            route_draft=previous_route_draft,
            pending=pending,
        )
        context = BoundaryContext(
            message=message,
            today=ctx.conversation_date,
            travel_state=snapshot.travel_state,
            route_draft=snapshot.route_draft,
            pending_question=pending,
            history_text=_history_text(history),
            owner_user_id=user_id,
            topic_user_id=(
                str(topic.get("user_id")) if topic and topic.get("user_id") else None
            ),
            available_topic_ids={str(row["topic_id"]) for row in ctx.topics},
            confidence_threshold=self.config.confidence_threshold,
        )
        boundary = self.validator.validate(plan, context)
        pending_field = str(
            (pending or {}).get("field") or (pending or {}).get("slot") or ""
        )
        route_phase = bool(
            previous_route_draft is not None
            or pending_field.startswith("route_")
            or any(
                patch.target == "route_draft"
                for _, patch in boundary.accepted
            )
        )
        reduced = self.reducer.reduce(
            snapshot,
            plan,
            boundary,
            today=ctx.conversation_date,
            route_phase=route_phase,
            expected_version=snapshot.state_version,
        )
        if reduced.version_conflict:
            return await self._finish_pause(
                user_id, conversation_id, turn_index, message, topic, ctx, parsed,
                reply=reduced.message,
                need_input={
                    "question": "请刷新当前会话后重新说明这次修改",
                    "options": [], "field": "message", "input_type": "text",
                },
                started=started,
            )

        needs_reask = bool(plan.clarification is not None or boundary.rejected)
        if create_new_topic and (reduced.applied or not needs_reask):
            topic = await self.store.create_topic(
                user_id, conversation_id, turn_index=turn_index,
                title=self._title(plan, message), destination=None,
                start_date=None,
            )
            reduced.state.topic_id = str(topic["topic_id"])
            reduced.state.topic_owner_id = user_id
            if isinstance(reduced.state.pending, dict):
                reduced.state.pending["topic_id"] = str(topic["topic_id"])

        if reduced.changed or reduced.pending_changed or plan.intent == "new_trip":
            persisted = await self._persist_reduction(
                user_id, conversation_id, turn_index, reduced,
            )
            if not persisted:
                return await self._finish_pause(
                    user_id, conversation_id, turn_index, message, topic, ctx, parsed,
                    reply="行程状态刚刚被更新，本轮没有覆盖较新的内容，请重试。",
                    need_input={
                        "question": "请重新确认这次修改",
                        "options": [], "field": "message", "input_type": "text",
                    },
                    started=started,
                    reduced=reduced,
                )

        if plan.intent == "cancel":
            cancellation = "已取消当前待回答问题，旅行状态没有新增修改。"
            intent = self._intent(plan, message, topic)
            intent.kind = "answer_rejected"
            intent.trace.update({
                "reply": cancellation,
                "host_reply": cancellation,
                **reduced.trace(),
            })
            resolution = TurnResolution(
                intent=intent, topic=topic, topics=ctx.topics,
                switched=switched, route_draft=self._draft_payload(reduced),
                route_refresh_keys=(
                    reduced.route_refresh_keys or None
                ),
                semantic_plan=plan.model_dump(mode="json"),
                semantic_trace={
                    **parsed.trace, **reduced.trace(),
                    "resolver_latency_ms": int((time.monotonic() - started) * 1000),
                },
            )
            await self._record(user_id, conversation_id, turn_index, resolution)
            return resolution

        if needs_reask:
            need_input = (
                _question_payload(reduced.question)
                if reduced.question is not None else {
                    "question": plan.clarification.question if plan.clarification else (
                        boundary.rejected[0].message if boundary.rejected else "请确认"
                    ),
                    "options": [], "field": "message", "input_type": "text",
                }
            )
            reply = (
                "已应用能够确认的修改，但还有一项需要澄清。"
                if reduced.applied else
                (plan.clarification.question if plan.clarification else
                 (boundary.rejected[0].message if boundary.rejected else "请确认"))
            )
            return await self._finish_pause(
                user_id, conversation_id, turn_index, message, topic, ctx, parsed,
                reply=reply,
                need_input=need_input,
                started=started,
                reduced=reduced,
            )

        if plan.intent == "route_retry":
            artifact_id = await self.recent_route_retry_artifact(
                user_id, conversation_id,
            )
            if artifact_id:
                intent = self._intent(plan, message, topic)
                intent.trace["route_retry_artifact_id"] = artifact_id
                resolution = TurnResolution(
                    intent=intent, topic=topic, topics=ctx.topics,
                    switched=switched, route_retry_artifact_id=artifact_id,
                    route_draft=self._draft_payload(reduced),
                    route_refresh_keys=(
                        reduced.route_refresh_keys or None
                    ),
                    semantic_plan=plan.model_dump(mode="json"),
                    semantic_trace={
                        **parsed.trace, **reduced.trace(),
                        "resolver_latency_ms": int((time.monotonic() - started) * 1000),
                    },
                )
                await self._record(user_id, conversation_id, turn_index, resolution)
                return resolution

        intent = self._intent(plan, message, topic)
        intent.guide_queries = self._guides(plan, message, snapshot.travel_state)
        intent.trace.update({
            "semantic_intent": plan.intent,
            "model_used": True,
            "parser_attempts": parsed.attempts,
            **reduced.trace(),
            "resolver_latency_ms": int((time.monotonic() - started) * 1000),
        })
        route_resume = bool(
            route_phase
            and (
                reduced.route_resume
                or plan.intent in {
                    "answer", "update_state", "change_state", "continue",
                }
            )
        )
        resolution = TurnResolution(
            intent=intent,
            topic=topic,
            topics=ctx.topics,
            switched=switched,
            route_draft=self._draft_payload(reduced),
            route_refresh_keys=reduced.route_refresh_keys or None,
            route_resume=route_resume,
            resumed_route_party=bool(
                reduced.route_resume
                and pending_field.removeprefix("route_") == "party"
                and reduced.state.route_draft is not None
                and reduced.state.route_draft.pending_attraction_artifact_id
            ),
            semantic_plan=plan.model_dump(mode="json"),
            semantic_trace={
                **parsed.trace, **reduced.trace(),
                "resolver_latency_ms": int((time.monotonic() - started) * 1000),
            },
        )
        await self._record(user_id, conversation_id, turn_index, resolution)
        return resolution

    async def _finish_pause(
        self,
        user_id: str,
        conversation_id: str,
        turn_index: int,
        message: str,
        topic: dict[str, Any] | None,
        ctx: ResolverContext,
        parsed: SemanticParseResult,
        *,
        reply: str,
        need_input: dict[str, Any],
        started: float,
        reduced: ReductionResult | None = None,
    ) -> TurnResolution:
        trace = {
            **parsed.trace,
            **((reduced.trace()) if reduced is not None else {}),
            "resolver_latency_ms": int((time.monotonic() - started) * 1000),
        }
        intent = TurnIntent(
            kind="answer_rejected",
            topic_id=topic.get("topic_id") if topic else None,
            trip_ref=topic.get("trip_id") if topic else None,
            rewritten=message,
            confidence=parsed.plan.confidence if parsed.plan else 0.0,
            source="model",
            ambiguity=Ambiguity(
                question=str(need_input.get("question") or "请补充信息"),
                options=[str(item) for item in need_input.get("options") or []],
            ),
            trace={
                "reply": reply.rstrip("。") + "。",
                "need_input": need_input,
                "model_used": True,
                **trace,
            },
        )
        resolution = TurnResolution(
            intent=intent,
            topic=topic,
            topics=ctx.topics,
            paused=True,
            route_draft=self._draft_payload(reduced),
            semantic_plan=(
                parsed.plan.model_dump(mode="json") if parsed.plan else None
            ),
            semantic_trace=trace,
        )
        await self._record(user_id, conversation_id, turn_index, resolution)
        return resolution

    @staticmethod
    def _intent(
        plan: SemanticTurnPlan,
        message: str,
        topic: dict[str, Any] | None,
    ) -> TurnIntent:
        kind = {
            "answer": "answer_pending",
            "update_state": "continue",
            "change_state": "continue",
            "continue": "continue",
            "new_trip": "new_topic",
            "switch_topic": "switch_topic",
            "chitchat": "chitchat",
            "route_retry": "continue",
            "cancel": "continue",
        }[plan.intent]
        return TurnIntent(
            kind=kind,
            topic_id=topic.get("topic_id") if topic else None,
            trip_ref=topic.get("trip_id") if topic else None,
            rewritten=(plan.rewritten or "").strip() or message,
            confidence=plan.confidence,
            source="model",
            needs_history=plan.needs_history,
        )

    @staticmethod
    def _guides(
        plan: SemanticTurnPlan,
        message: str,
        state: AgentTravelState,
    ) -> list[GuideQuery]:
        out: list[GuideQuery] = []
        current = str(state.get("dest") or "")
        for raw in plan.guide_queries:
            if not isinstance(raw, dict):
                continue
            city = resolve_dest(str(raw.get("city") or ""))
            if city is None or (city != current and city not in message):
                continue
            topic = raw.get("topic")
            topic = (
                topic.strip()[:80]
                if isinstance(topic, str) and topic.strip() else None
            )
            query = GuideQuery(city=city, topic=topic)
            if query not in out:
                out.append(query)
        return out[:3]

    @staticmethod
    def _title(plan: SemanticTurnPlan, message: str) -> str:
        for patch in plan.patches:
            if patch.field in {"dest", "destination", "city"} and isinstance(patch.value, str):
                destination = resolve_dest(patch.value)
                if destination:
                    return f"{destination}旅行"
        return message.strip().splitlines()[0][:30] or "新话题"

    async def _route_draft(
        self,
        user_id: str,
        conversation_id: str,
    ) -> dict[str, Any] | None:
        getter = getattr(self.store, "get_route_draft", None)
        if not callable(getter):
            return None
        try:
            value = await getter(user_id, conversation_id)
        except Exception:  # noqa: BLE001
            return None
        return copy.deepcopy(value) if isinstance(value, dict) else None

    async def _snapshot(
        self,
        user_id: str,
        conversation_id: str,
        topic: dict[str, Any] | None,
        *,
        route_draft: dict[str, Any] | None,
        pending: dict[str, Any] | None,
    ) -> SemanticState:
        state_version = 0
        travel_state = (topic or {}).get("travel_state")
        if topic:
            try:
                current = await self.store.current_context(user_id, conversation_id)
                state_version = int(current.get("state_version") or 0)
                travel_state = current.get("travel_state")
            except Exception:  # noqa: BLE001
                pass
        return SemanticState.from_store(
            travel_state=travel_state,
            route_draft=route_draft,
            pending=pending,
            state_version=state_version,
            topic_id=str(topic["topic_id"]) if topic else None,
            topic_owner_id=(
                str(topic.get("user_id")) if topic and topic.get("user_id") else None
            ),
        )

    async def _persist_reduction(
        self,
        user_id: str,
        conversation_id: str,
        turn_index: int,
        reduced: ReductionResult,
    ) -> bool:
        state = reduced.state
        payload = state.travel_state.model_dump(mode="json")
        draft = self._draft_payload(reduced)
        pending = copy.deepcopy(state.pending)
        applier = getattr(self.store, "apply_semantic_state", None)
        if callable(applier):
            changed, current_version = await applier(
                user_id,
                conversation_id,
                state.topic_id,
                expected_version=reduced.version_before,
                travel_state=payload,
                route_draft=draft,
                pending_need_input=pending,
                title=reduced.topic_title,
                turn_index=turn_index,
            )
            if not changed:
                reduced.version_conflict = True
                reduced.version_after = current_version
                return False
            reduced.version_after = current_version
            return True

        setter = getattr(self.store, "set_route_draft", None)
        if callable(setter) and draft is not None:
            try:
                await setter(user_id, conversation_id, draft)
            except TypeError:
                await setter(user_id, conversation_id, draft, turn_index=turn_index)
        pending_setter = getattr(self.store, "set_pending_need_input", None)
        if pending and callable(pending_setter):
            await pending_setter(user_id, conversation_id, pending)
        elif reduced.pending_changed and not pending:
            pending_clearer = getattr(
                self.store, "clear_pending_need_input", None,
            )
            if callable(pending_clearer):
                await pending_clearer(user_id, conversation_id)
        return True

    @staticmethod
    def _draft_payload(reduced: ReductionResult | None) -> dict[str, Any] | None:
        if reduced is None or reduced.state.route_draft is None:
            return None
        return reduced.state.route_draft.model_dump(mode="json")

    async def _record(
        self,
        user_id: str,
        conversation_id: str,
        turn_index: int,
        resolution: TurnResolution,
    ) -> None:
        recorder = getattr(self.store, "record_turn_intent", None)
        if not callable(recorder):
            return
        await recorder(
            user_id,
            conversation_id,
            turn_index,
            topic_id=resolution.topic_id,
            trip_id=resolution.trip_id,
            intent=resolution.intent.model_dump(mode="json"),
        )

    async def recent_route_retry_artifact(
        self,
        user_id: str,
        conversation_id: str,
        message: str = "",
    ) -> str | None:
        """Find the newest retryable owned route card after a semantic proposal."""
        from .route.actions import _itinerary_city_order, _retryable_route_legs

        lister = getattr(self.store, "artifact_cards", None)
        if callable(lister):
            cards = await lister(user_id, conversation_id, limit=30)
        else:
            raw = getattr(self.store, "artifacts", [])
            cards = sorted(
                (
                    card for card in raw
                    if card.get("user_id") == user_id
                    and card.get("conversation_id") == conversation_id
                ),
                key=lambda card: int(card.get("turn_index") or 0),
                reverse=True,
            )[:30]
        for card in cards:
            renderer = card.get("renderer")
            provenance = card.get("provenance")
            provenance = provenance if isinstance(provenance, dict) else {}
            if renderer == "itinerary" and provenance.get("stage") != "final":
                continue
            if renderer not in {"route-compare", "itinerary"}:
                continue
            try:
                entry = await self.store.get_artifact_for_conversation(
                    user_id, conversation_id, str(card.get("id") or ""),
                )
            except Exception:  # noqa: BLE001
                continue
            entry_provenance = entry.get("provenance")
            entry_provenance = (
                entry_provenance if isinstance(entry_provenance, dict) else {}
            )
            if renderer == "route-compare":
                if _retryable_route_legs(entry.get("data")):
                    return str(entry.get("id") or card.get("id"))
                continue
            route_id = entry_provenance.get("route_artifact_id")
            route_index = entry_provenance.get("route_index")
            if not isinstance(route_id, str) or not route_id:
                continue
            try:
                route_artifact = await self.store.get_artifact_for_conversation(
                    user_id, conversation_id, route_id,
                )
            except Exception:  # noqa: BLE001
                continue
            if route_artifact.get("renderer") != "route-compare":
                continue
            order = _itinerary_city_order(entry.get("data"))
            if _retryable_route_legs(
                route_artifact.get("data"),
                route_index if type(route_index) is int else None,
                order,
            ):
                return str(entry.get("id") or card.get("id"))
        return None
