"""Deterministic state reduction, invalidations, audit, and pending updates."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from pydantic import ValidationError

from src.agent.route_plan import RouteDraft, build_candidates
from src.agent.travel_state import AgentTravelState, coerce_travel_state
from src.state.travel_state import FieldStatus, FieldValue

from .boundaries import BoundaryIssue, BoundaryResult
from .questions import QuestionPlan, plan_question
from .schemas import SemanticTurnPlan, StatePatch

INVALIDATION_MATRIX: dict[str, frozenset[str]] = {
    "origin": frozenset({"route_options", "flights", "trains", "hotels", "attractions", "prices", "final_itinerary"}),
    "dest": frozenset({"route_options", "flights", "trains", "hotels", "attractions", "prices", "final_itinerary"}),
    "destinations": frozenset({"route_options", "flights", "trains", "hotels", "attractions", "prices", "final_itinerary"}),
    "order": frozenset({"route_options", "flights", "trains", "hotels", "attractions", "prices", "final_itinerary"}),
    "start_date": frozenset({"route_options", "flights", "trains", "hotels", "attractions", "prices", "final_itinerary"}),
    "end_date": frozenset({"route_options", "flights", "trains", "hotels", "attractions", "prices", "final_itinerary"}),
    "days": frozenset({"route_options", "flights", "trains", "hotels", "attractions", "prices", "final_itinerary"}),
    "days_total": frozenset({"route_options", "flights", "trains", "hotels", "attractions", "prices", "final_itinerary"}),
    "days_per_city": frozenset({"route_options", "flights", "trains", "hotels", "attractions", "prices", "final_itinerary"}),
    "travelers": frozenset({"hotels", "prices", "final_itinerary"}),
    "members": frozenset({"hotels", "prices", "final_itinerary"}),
    "rooms": frozenset({"hotels", "prices", "final_itinerary"}),
    "room_type": frozenset({"hotels", "prices", "final_itinerary"}),
    "budget_cny": frozenset({"route_options", "flights", "trains", "hotels", "final_itinerary"}),
    "preferences": frozenset({"attractions", "final_itinerary"}),
    "interests": frozenset({"attractions", "final_itinerary"}),
    "party_confirmed": frozenset({"hotels", "prices", "final_itinerary"}),
}


@dataclass
class SemanticState:
    travel_state: AgentTravelState = field(default_factory=AgentTravelState)
    route_draft: RouteDraft | None = None
    pending: dict[str, Any] | None = None
    state_version: int = 0
    topic_id: str | None = None
    topic_owner_id: str | None = None
    route_refresh_keys: list[list[str]] = field(default_factory=list)

    @classmethod
    def from_store(
        cls,
        *,
        travel_state: Any = None,
        route_draft: Any = None,
        pending: dict[str, Any] | None = None,
        state_version: int = 0,
        topic_id: str | None = None,
        topic_owner_id: str | None = None,
    ) -> "SemanticState":
        try:
            state = coerce_travel_state(travel_state) or AgentTravelState()
        except (TypeError, ValueError):
            state = AgentTravelState()
        draft: RouteDraft | None
        try:
            draft = None if route_draft is None else (
                route_draft if isinstance(route_draft, RouteDraft)
                else RouteDraft.model_validate(route_draft)
            )
        except ValidationError:
            draft = None
        return cls(
            travel_state=state.model_copy(deep=True),
            route_draft=draft.model_copy(deep=True) if draft is not None else None,
            pending=copy.deepcopy(pending),
            state_version=int(state_version or 0),
            topic_id=topic_id,
            topic_owner_id=topic_owner_id,
        )


@dataclass(frozen=True)
class PatchAudit:
    target: str
    field: str
    operation: str
    before: Any
    after: Any
    evidence: str
    accepted: bool
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "target": self.target,
            "field": self.field,
            "operation": self.operation,
            "before": self.before,
            "after": self.after,
            "evidence": self.evidence,
            "accepted": self.accepted,
            "reason": self.reason,
        }


@dataclass
class ReductionResult:
    state: SemanticState
    changed: bool = False
    applied: list[PatchAudit] = field(default_factory=list)
    rejected: list[PatchAudit] = field(default_factory=list)
    invalidated: list[str] = field(default_factory=list)
    version_before: int = 0
    version_after: int = 0
    question: QuestionPlan | None = None
    pending_changed: bool = False
    route_resume: bool = False
    version_conflict: bool = False
    message: str = ""
    topic_title: str | None = None
    route_refresh_keys: list[list[str]] = field(default_factory=list)

    def trace(self) -> dict[str, Any]:
        return {
            "changed": self.changed,
            "applied": [item.as_dict() for item in self.applied],
            "rejected": [item.as_dict() for item in self.rejected],
            "invalidated": list(self.invalidated),
            "state_version_before": self.version_before,
            "state_version_after": self.version_after,
            "question": (
                {
                    "field": self.question.field,
                    "kind": self.question.kind,
                    "input_type": self.question.input_type,
                }
                if self.question is not None else None
            ),
            "pending_changed": self.pending_changed,
        }


def _as_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def _route_default(name: str) -> Any:
    info = RouteDraft.model_fields[name]
    if info.default_factory is not None:
        return info.default_factory()  # type: ignore[call-arg]
    return copy.deepcopy(info.default)


def _route_get(draft: RouteDraft, name: str) -> Any:
    if name == "days":
        return draft.days_total
    return getattr(draft, name, None)


def _route_before(draft: RouteDraft | None, name: str) -> Any:
    if draft is None:
        return None
    value = _route_get(draft, name)
    return value.isoformat() if isinstance(value, date) else value


def _assign_route(draft: RouteDraft, name: str, value: Any) -> None:
    if name == "days":
        name = "days_total"
    if name == "preferences" and isinstance(value, list):
        value = "、".join(value)
    setattr(draft, name, value)


def _apply_collection(current: Any, operation: str, value: Any) -> Any:
    values = list(current) if isinstance(current, list) else []
    if operation == "add":
        if value not in values:
            values.append(value)
        return values
    if operation == "remove":
        return [item for item in values if item != value]
    return value


class StateReducer:
    """Apply validated patches and own every derived-state invalidation."""

    def reduce(
        self,
        snapshot: SemanticState,
        plan: SemanticTurnPlan,
        boundary: BoundaryResult,
        *,
        today: date,
        route_phase: bool | None = None,
        expected_version: int | None = None,
    ) -> ReductionResult:
        state = SemanticState.from_store(
            travel_state=snapshot.travel_state.model_dump(mode="python"),
            route_draft=(
                snapshot.route_draft.model_dump(mode="python")
                if snapshot.route_draft is not None else None
            ),
            pending=snapshot.pending,
            state_version=snapshot.state_version,
            topic_id=snapshot.topic_id,
            topic_owner_id=snapshot.topic_owner_id,
        )
        result = ReductionResult(
            state=state,
            version_before=state.state_version,
            version_after=state.state_version,
        )
        if expected_version is not None and expected_version != state.state_version:
            result.version_conflict = True
            result.message = "行程状态已被更新，请刷新后再试；本轮没有覆盖较新的状态。"
            result.rejected.extend(self._rejections(boundary.rejected))
            return result

        old_pending = copy.deepcopy(state.pending)
        pending_field = str(
            (old_pending or {}).get("field") or (old_pending or {}).get("slot") or ""
        ).removeprefix("route_")
        route_phase = (
            bool(route_phase)
            if route_phase is not None
            else state.route_draft is not None
        )
        invalidated: set[str] = set()
        touched: set[str] = set()
        travel_touched: set[str] = set()
        answered_pending = False
        if plan.intent == "cancel":
            state.pending = None
            answered_pending = bool(old_pending)

        for index, patch in boundary.accepted:
            if (
                patch.target == "route_draft"
                and patch.field == "preferences"
                and state.route_draft is None
                and not route_phase
            ):
                # Defense in depth for non-standard hosts: a lone preference
                # must not create a RouteDraft and switch a single-city trip
                # into route planning.
                patch = patch.model_copy(update={
                    "target": "travel_state",
                    "field": "interests",
                })
            accepted_flag = True
            reason = ""
            audit_before: Any = None
            audit_after: Any = None
            try:
                if patch.target == "travel_state":
                    audit_before, audit_after = self._apply_travel_patch(
                        state.travel_state, patch, today,
                    )
                elif patch.target == "route_draft":
                    if state.route_draft is None:
                        state.route_draft = RouteDraft()
                    if patch.field == "leg_action":
                        audit_before, audit_after = self._apply_route_action(
                            state, state.route_draft, patch,
                        )
                    else:
                        audit_before, audit_after = self._apply_route_patch(
                            state.route_draft, patch,
                        )
                    route_phase = True
                elif patch.target == "trip":
                    # Titles are topic metadata, not travel constraints. The host
                    # persists an accepted title in a separate owned operation.
                    audit_before = None
                    audit_after = patch.value
                    result.topic_title = str(patch.value)[:200]
                else:
                    accepted_flag = False
                    reason = "W1 不写入长期偏好"
            except (ValueError, TypeError, ValidationError) as exc:
                accepted_flag = False
                reason = type(exc).__name__
            if not accepted_flag:
                result.rejected.append(self._audit(
                    patch, audit_before, None, accepted_flag=False, reason=reason,
                ))
                continue
            result.applied.append(
                self._audit(patch, audit_before, audit_after, accepted_flag=True),
            )
            touched.add(patch.field)
            if patch.target == "travel_state":
                travel_touched.add(patch.field)
            if patch.target in {"travel_state", "route_draft"}:
                invalidated.update(INVALIDATION_MATRIX.get(patch.field, ()))

            # When a pending question is explicitly answered, its old prompt is
            # consumed. An unrelated edit leaves it in place for the host planner.
            pending_answers = {
                pending_field,
                {
                    "party": "travelers", "date_range": "start_date",
                    "days_mismatch": "days", "too_many": "destinations",
                }.get(pending_field, pending_field),
            }
            if old_pending and pending_field in {"party", "date_range", "days_mismatch"}:
                pending_answers.update({
                    "party": {"travelers", "room_type", "rooms", "party_confirmed"},
                    "date_range": {"start_date", "end_date", "days", "days_total"},
                    "days_mismatch": {"days", "days_total", "days_per_city"},
                }[pending_field])
            if patch.field == "leg_action" and patch.target == "route_draft":
                # The action itself clears the typed draft.pending keys; the
                # conversation-level pending prompt must be consumed with it.
                pending_answers.update({"leg", "hotel"})
            answered_field = (
                "leg" if patch.field == "leg_action"
                else patch.field.removeprefix("route_")
            )
            if patch.target == "route_draft":
                if answered_field in {"dest", "destination", "city"}:
                    answered_field = "destinations"
                elif answered_field == "days":
                    answered_field = "days_total"
            if old_pending and answered_field in pending_answers:
                state.pending = None
                answered_pending = True

        if state.route_draft is not None:
            self._derive_route_days(state.route_draft, touched, result)
        # Single-city day derivation must only react to patches that actually
        # targeted travel_state; route_draft field names share the broader
        # touched set used for invalidation.
        self._derive_travel_days(state.travel_state, travel_touched, result)
        touched.update(travel_touched)
        result.rejected.extend(self._rejections(boundary.rejected))
        if state.route_draft is not None and invalidated:
            self._invalidate_route_results(
                state.route_draft,
                touched,
                preserve_hotel_pending=bool(
                    answered_pending and pending_field == "party"
                ),
            )
        result.invalidated = sorted(invalidated) if result.applied else []
        result.changed = bool(result.applied or invalidated)
        if result.changed:
            state.state_version += 1

        reask = boundary.clarification.model_dump(mode="json") if (
            boundary.clarification is not None
        ) else next(
            (
                issue.reask for issue in boundary.rejected
                if isinstance(issue.reask, dict)
            ),
            None,
        )
        question = plan_question(
            travel_state=state.travel_state,
            route_draft=state.route_draft,
            today=today,
            route_phase=route_phase,
            validation_reask=reask,
        )
        result.question = question
        route_constraint_touched = touched & {
            "origin", "dest", "destinations", "start_date", "end_date",
            "days", "days_total", "days_per_city", "order", "travelers",
            "members", "rooms", "room_type", "budget_cny",
        }
        preserve_leg_pending = bool(
            old_pending
            and pending_field in {"leg", "hotel"}
            and not answered_pending
            and not boundary.rejected
            and not route_constraint_touched
            and state.route_draft is not None
            and str(state.route_draft.pending or "").removeprefix("route_")
            in {"leg", "hotel"}
        )
        if preserve_leg_pending:
            state.pending = copy.deepcopy(old_pending)
            result.question = None
        elif (
            state.route_draft is not None
            and route_phase
            and (result.applied or answered_pending)
        ):
            pending_name = (
                question.field.removeprefix("route_") if question is not None else None
            )
            state.route_draft.pending = pending_name if pending_name in {
                "origin", "destinations", "too_many", "date_range",
                "start_date", "end_date", "too_few_days", "preferences",
                "days_per_city", "days_mismatch", "party", "leg", "hotel",
            } else None

        # A targeted invalid-answer reask or explicit ambiguity never commits
        # patches. Existing pending state is preserved on invalid reask.
        if preserve_leg_pending:
            pass
        elif boundary.clarification is not None or (
            boundary.rejected and not result.applied
        ):
            if state.pending is None and question is not None:
                state.pending = question.pending(state.topic_id)
            elif boundary.clarification is not None and question is not None:
                state.pending = question.pending(state.topic_id)
        elif plan.intent != "cancel" and (
            answered_pending or (
                result.applied and (route_phase or old_pending is not None)
            )
        ):
            state.pending = (
                question.pending(state.topic_id) if question is not None else None
            )
        elif old_pending is None and question is not None and route_phase:
            state.pending = question.pending(state.topic_id)
        result.pending_changed = state.pending != old_pending

        result.route_resume = bool(
            plan.intent != "cancel" and old_pending and answered_pending
        )
        result.state = state
        result.version_after = state.state_version
        result.route_refresh_keys = copy.deepcopy(state.route_refresh_keys)
        if invalidated and result.applied:
            result.message = (
                "约束已更新，旧路线/景点/酒店/价格和最终行程结果不能继续作为当前结果使用。"
            )
        elif result.applied:
            result.message = "行程约束已更新。"
        elif boundary.rejected:
            result.message = boundary.rejected[0].message
        return result

    @staticmethod
    def _audit(
        patch: StatePatch,
        before: Any,
        after: Any,
        *,
        accepted: bool | None = None,
        accepted_flag: bool | None = None,
        reason: str = "",
    ) -> PatchAudit:
        is_accepted = accepted if accepted is not None else bool(accepted_flag)
        return PatchAudit(
            target=patch.target,
            field=patch.field,
            operation=patch.operation,
            before=before,
            after=after,
            evidence=patch.evidence.quote,
            accepted=is_accepted,
            reason=reason,
        )

    def _rejections(self, issues: list[BoundaryIssue]) -> list[PatchAudit]:
        return [
            PatchAudit(
                target="proposal",
                field=issue.field,
                operation="reject",
                before=None,
                after=issue.value,
                evidence="",
                accepted=False,
                reason=issue.code,
            )
            for issue in issues
        ]

    @staticmethod
    def _apply_travel_patch(
        state: AgentTravelState,
        patch: StatePatch,
        today: date,
    ) -> tuple[Any, Any]:
        field = patch.field
        if field == "days_total":
            field = "days"
        if field in {"destination", "city"}:
            field = "dest"
        if field == "date":
            field = "start_date"
        if field == "people":
            field = "travelers"
        if field not in AgentTravelState.model_fields:
            raise ValueError(f"unsupported travel field: {field}")
        current_field = getattr(state, field)
        before = current_field.value if isinstance(current_field, FieldValue) else current_field
        if patch.operation == "clear":
            after = None
            setattr(state, field, FieldValue())
        else:
            after = patch.value
            if patch.operation in {"add", "remove"}:
                after = _apply_collection(before, patch.operation, patch.value)
            if isinstance(after, date):
                after = after.isoformat()
            if not isinstance(current_field, FieldValue):
                raise ValueError(f"field is not a tracked value: {field}")
            setattr(state, field, FieldValue(
                value=after,
                status=FieldStatus.USER_PROVIDED,
                source=f"semantic proposal: {patch.evidence.quote}",
                updated_turn=state.turn + 1,
                locked=current_field.locked and patch.operation not in {"replace", "clear"},
            ))
        state.turn += 1
        return before, after

    @staticmethod
    def _apply_route_patch(
        draft: RouteDraft,
        patch: StatePatch,
    ) -> tuple[Any, Any]:
        field = patch.field
        if field == "days":
            field = "days_total"
        if field in {"destination", "city"}:
            field = "dest"
        if field == "date":
            field = "start_date"
        if field == "people":
            field = "travelers"
        if field == "dest":
            before = list(draft.destinations or [])
            after = [patch.value] if patch.operation != "clear" else None
            if draft.days_per_city is not None and len(draft.days_per_city) != len(after or []):
                draft.days_per_city = None
            draft.destinations = after
            return before, after
        if field not in RouteDraft.model_fields:
            raise ValueError(f"unsupported route field: {field}")
        before = _route_before(draft, field)
        if patch.operation == "clear":
            after = None if RouteDraft.model_fields[field].default is None and (
                RouteDraft.model_fields[field].default_factory is None
            ) else _route_default(field)
        else:
            after = patch.value
            if patch.operation in {"add", "remove"}:
                after = _apply_collection(before, patch.operation, patch.value)
        previous_days_total = draft.days_total
        if field == "end_date" and patch.operation != "clear":
            # The user's explicit return date wins over a duration carried over
            # from the previous range.  RouteDraft's model validator otherwise
            # recomputes end_date from start_date + the stale days_total before
            # the reducer gets a chance to derive the new duration.
            draft.days_total = None
        _assign_route(draft, field, after)
        if field in {"origin", "destinations", "order"}:
            destinations = list(draft.destinations or [])
            if draft.origin:
                destinations = [city for city in destinations if city != draft.origin]
            if (
                draft.days_per_city is not None
                and len(draft.days_per_city) != len(destinations)
            ):
                # The per-city allocation belonged to the previous city set.
                draft.days_per_city = None
        # Re-validate cross field invariants and recompute RouteDraft.end_date.
        updated = RouteDraft.model_validate(draft.model_dump(mode="python"))
        for name in RouteDraft.model_fields:
            setattr(draft, name, getattr(updated, name))
        if (
            field == "end_date"
            and patch.operation != "clear"
            and draft.start_date is not None
        ):
            # Keep the previous duration available to _derive_route_days so
            # its audit records the actual before → after replacement. Without
            # a start date the old duration is stale and must stay cleared
            # until a later start-date patch lets the date range derive it.
            draft.days_total = previous_days_total
        return before, _route_before(draft, field)

    @staticmethod
    def _derive_route_days(
        draft: RouteDraft,
        touched: set[str],
        result: ReductionResult,
    ) -> None:
        if draft.start_date is None or draft.end_date is None:
            return
        if not (
            "end_date" in touched
            or ("start_date" in touched and draft.days_total is None)
        ):
            return
        days = (draft.end_date - draft.start_date).days + (
            1 if draft.return_to_origin else 0
        )
        if not 1 <= days <= 30:
            return
        before = draft.days_total
        if before == days:
            return
        draft.days_total = days
        updated = RouteDraft.model_validate(draft.model_dump(mode="python"))
        for name in RouteDraft.model_fields:
            setattr(draft, name, getattr(updated, name))
        result.applied.append(PatchAudit(
            target="route_draft",
            field="days_total",
            operation="derive",
            before=before,
            after=draft.days_total,
            evidence="由出发/返程日期推导",
            accepted=True,
            reason="date_range",
        ))
        touched.add("days_total")

    @staticmethod
    def _derive_travel_days(
        state: AgentTravelState,
        touched: set[str],
        result: ReductionResult,
    ) -> None:
        if "days" in touched:
            return
        start = _as_date(state.get("start_date"))
        end = _as_date(state.get("end_date"))
        if start is None or end is None:
            current = state.days
            if (
                end is not None
                and "end_date" in touched
                and current.is_set()
                and not current.is_locked
            ):
                # A duration carried over without a start date is stale once
                # an explicit end date arrives. Clear it so the later start
                # date can derive the actual range, while an explicit days
                # patch in this turn remains authoritative via the guard above.
                setattr(state, "days", FieldValue())
                for name in ("days_min", "days_max"):
                    if not getattr(state, name).is_locked:
                        setattr(state, name, FieldValue())
            return
        if not (
            "end_date" in touched
            or ("start_date" in touched and state.get("days") is None)
        ):
            return
        days = (end - start).days + 1
        if not 1 <= days <= 30:
            return
        current = state.days
        if current.is_locked:
            return
        before = state.get("days")
        if before == days:
            return
        derived = FieldValue(
            value=days,
            status=FieldStatus.USER_PROVIDED,
            source="derived from date range",
            updated_turn=state.turn + 1,
        )
        setattr(state, "days", derived)
        for name in ("days_min", "days_max"):
            if not getattr(state, name).is_locked:
                setattr(state, name, derived.model_copy())
        result.applied.append(PatchAudit(
            target="travel_state",
            field="days",
            operation="derive",
            before=before,
            after=days,
            evidence="由出发/返程日期推导",
            accepted=True,
            reason="date_range",
        ))
        touched.add("days")

    @staticmethod
    def _apply_route_action(
        state: SemanticState,
        draft: RouteDraft,
        patch: StatePatch,
    ) -> tuple[Any, Any]:
        payload = dict(patch.value)
        action = str(payload["action"])
        pending = str(draft.pending or "").removeprefix("route_")
        keys = [
            item for item in (draft.pending_legs or []) if isinstance(item, str)
        ]
        if draft.pending_leg and draft.pending_leg not in keys:
            keys.insert(0, draft.pending_leg)
        hotel_keys = [
            list(item) for item in (draft.pending_hotel_keys or [])
            if isinstance(item, list) and len(item) == 3
        ]
        before = {
            "pending": draft.pending,
            "pending_leg": draft.pending_leg,
            "pending_legs": list(draft.pending_legs or []),
            "pending_hotel_keys": copy.deepcopy(draft.pending_hotel_keys or []),
        }
        if action == "retry":
            if pending == "hotel":
                state.route_refresh_keys = [
                    ["hotel", *item] for item in hotel_keys
                ]
            else:
                state.route_refresh_keys = StateReducer._retry_route_keys(
                    draft, keys,
                )
        elif action == "show_existing":
            draft.suppress_missing_questions = True
        elif action in {"train", "skip", "user_price"}:
            overrides = copy.deepcopy(draft.leg_overrides or {})
            for key in keys:
                if action == "train":
                    overrides[key] = {"mode": "train"}
                elif action == "skip":
                    overrides[key] = {"mode": "skip"}
                else:
                    overrides[key] = {
                        "mode": "user",
                        "price_cny": payload["price_cny"],
                    }
            draft.leg_overrides = overrides
            draft.asked_legs = [
                item for item in (draft.asked_legs or []) if item not in keys
            ]
        draft.pending = None
        draft.pending_leg = None
        draft.pending_legs = []
        draft.pending_hotel_keys = []
        draft.answer_error = None
        draft.date_error = None
        return before, {"action": action, "keys": keys or hotel_keys}

    @staticmethod
    def _retry_route_keys(
        draft: RouteDraft,
        leg_keys: list[str],
    ) -> list[list[str]]:
        overrides = draft.leg_overrides or {}
        found: set[str] = set()
        keys: list[list[str]] = []
        seen: set[tuple[str, ...]] = set()
        for candidate in build_candidates(draft):
            for leg in candidate.legs:
                if leg.key not in leg_keys:
                    continue
                found.add(leg.key)
                override = overrides.get(leg.key)
                mode = override.get("mode") if isinstance(override, dict) else None
                query = (
                    "train" if mode == "train" else "flight",
                    leg.origin, leg.dest, leg.date,
                )
                if query not in seen:
                    seen.add(query)
                    keys.append(list(query))
        for key in leg_keys:
            if key in found:
                continue
            try:
                origin, dest, travel_date = key.split("-", 2)
            except ValueError:
                continue
            override = overrides.get(key)
            mode = override.get("mode") if isinstance(override, dict) else None
            query = (
                "train" if mode == "train" else "flight",
                origin, dest, travel_date,
            )
            if query not in seen:
                seen.add(query)
                keys.append(list(query))
        return keys

    @staticmethod
    def _invalidate_route_results(
        draft: RouteDraft,
        touched: set[str],
        *,
        preserve_hotel_pending: bool = False,
    ) -> None:
        route_changed = bool(touched & {
            "origin", "dest", "destinations", "start_date", "end_date",
            "days", "days_total", "days_per_city", "order", "travelers",
            "rooms", "room_type", "budget_cny",
        })
        if route_changed:
            draft.leg_overrides = None
            draft.pending_leg = None
            draft.pending_legs = []
            draft.pending_hotel_keys = []
            if not preserve_hotel_pending:
                draft.pending_attraction_artifact_id = None
                draft.pending_hotel_constraints = None
            draft.asked_legs = []
            draft.many_legs_asked = False
            draft.hotel_question_asked = False
            draft.date_error = None
            draft.answer_error = None
            draft.destination_error = None
            note = "用户修改了行程约束，旧路线、景点、酒店、价格及最终行程已失效。"
            if note not in draft.notes:
                draft.notes.append(note)
        if touched & {"preferences", "interests"}:
            draft.pending_attraction_artifact_id = None
            draft.pending_hotel_constraints = None
            draft.hotel_question_asked = False
            note = "用户修改了游玩偏好，旧景点、酒店和最终行程已失效。"
            if note not in draft.notes:
                draft.notes.append(note)
