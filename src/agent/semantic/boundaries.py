"""Deterministic validation for model-proposed state patches.

The parser only turns language into a proposal. This module is the host-owned
security and business boundary: it normalizes values, enforces supported cities,
date/range constraints, evidence, ownership, locks, and cross-field invariants.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from src.agent.route_plan import RouteDraft, draft_end_date
from src.agent.travel_state import AgentTravelState, coerce_travel_state
from src.destinations import resolve_dest

from .schemas import Clarification, SemanticTurnPlan, StatePatch

_CITY_FIELDS = frozenset({"dest", "destination", "city", "origin"})
_CITY_LIST_FIELDS = frozenset({"destinations", "order"})
_DATE_FIELDS = frozenset({"start_date", "end_date", "date"})
_LIST_FIELDS = frozenset({
    "interests", "preferences", "destinations", "order",
})
_TRAVEL_FIELDS = frozenset({
    "dest", "destination", "city", "destinations", "origin", "start_date",
    "end_date", "date", "days", "days_min", "days_max", "days_per_city",
    "order", "travelers", "people", "members", "rooms", "room_type",
    "budget_cny", "party_confirmed", "interests",
})
_ROUTE_FIELDS = frozenset({
    "dest", "destination", "city", "destinations", "origin", "start_date",
    "end_date", "date", "days", "days_total", "days_per_city", "order",
    "travelers", "people", "rooms", "room_type", "return_to_origin",
    "party_confirmed", "preferences", "leg_action",
})
_TRIP_FIELDS = frozenset({"title"})
_ALIASES = {
    "destination": "dest",
    "city": "dest",
    "date": "start_date",
    "days_total": "days",
    "people": "travelers",
}
_ROUTE_ALIASES = {"days": "days_total"}
_COLLECTION_OPERATIONS = frozenset({"add", "remove"})
_MAX_BUDGET_CNY = 10_000_000


@dataclass
class BoundaryContext:
    message: str
    today: date
    travel_state: Any = None
    route_draft: Any = None
    pending_question: dict[str, Any] | None = None
    history_text: str = ""
    owner_user_id: str | None = None
    topic_user_id: str | None = None
    available_topic_ids: set[str] = field(default_factory=set)
    confidence_threshold: float = 0.65


@dataclass(frozen=True)
class BoundaryIssue:
    code: str
    field: str
    message: str
    patch_index: int | None = None
    value: Any = None
    reask: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "field": self.field,
            "message": self.message,
            "patch_index": self.patch_index,
            "value": self.value,
            "reask": self.reask,
        }


@dataclass
class BoundaryResult:
    accepted: list[tuple[int, StatePatch]] = field(default_factory=list)
    rejected: list[BoundaryIssue] = field(default_factory=list)
    clarification: Clarification | None = None
    normalized_values: dict[int, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.rejected and self.clarification is None

    @property
    def valid_patch_count(self) -> int:
        return len(self.accepted)

    def trace(self) -> dict[str, Any]:
        return {
            "accepted": [
                {
                    "index": index,
                    "target": patch.target,
                    "field": patch.field,
                    "operation": patch.operation,
                }
                for index, patch in self.accepted
            ],
            "rejected": [issue.as_dict() for issue in self.rejected],
            "clarification": (
                self.clarification.model_dump(mode="json")
                if self.clarification is not None else None
            ),
        }


def _norm_text(value: str) -> str:
    return re.sub(r"\s+", "", value or "").casefold()


def _state_dict(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    try:
        state = coerce_travel_state(raw)
    except (TypeError, ValueError):
        return {}
    if state is None:
        return {}
    out: dict[str, Any] = {}
    for name in AgentTravelState.model_fields:
        value = getattr(state, name, None)
        if hasattr(value, "is_set") and value.is_set():
            out[name] = value.value
    return out


def _route_dict(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if isinstance(raw, RouteDraft):
        return raw.model_dump(mode="json")
    if not isinstance(raw, dict):
        return {}
    try:
        return RouteDraft.model_validate(raw).model_dump(mode="json")
    except ValueError:
        return {}


def _canonical_field(target: str, name: str) -> str:
    if target == "route_draft":
        return _ROUTE_ALIASES.get(name, _ALIASES.get(name, name))
    return _ALIASES.get(name, name)


def _collection(value: Any) -> list[Any] | None:
    if isinstance(value, list):
        return list(value)
    if isinstance(value, tuple):
        return list(value)
    return None


class BoundaryValidator:
    """Validate and normalize a proposed plan without mutating any state."""

    def validate(
        self,
        plan: SemanticTurnPlan,
        context: BoundaryContext,
    ) -> BoundaryResult:
        result = BoundaryResult()
        if plan.confidence < context.confidence_threshold:
            result.rejected.append(BoundaryIssue(
                code="low_confidence",
                field="intent",
                message="模型对这条修改的置信度不足",
            ))
            return result
        if context.owner_user_id and context.topic_user_id and (
            context.owner_user_id != context.topic_user_id
        ):
            result.rejected.append(BoundaryIssue(
                code="topic_forbidden",
                field="topic_id",
                message="当前用户不能修改该话题",
            ))
            return result
        if plan.topic_id and plan.topic_id not in context.available_topic_ids:
            result.rejected.append(BoundaryIssue(
                code="topic_not_found",
                field="topic_id",
                message="指定的话题不在当前用户会话中",
                value=plan.topic_id,
            ))
            return result
        if plan.clarification is not None:
            if plan.patches:
                result.rejected.extend(
                    BoundaryIssue(
                        code="clarification_with_patch",
                        field=patch.field,
                        message="存在歧义时不能同时修改状态",
                        patch_index=index,
                    )
                    for index, patch in enumerate(plan.patches)
                )
            else:
                result.clarification = plan.clarification
            return result

        state = _state_dict(context.travel_state)
        route = _route_dict(context.route_draft)
        pending = (
            context.pending_question
            if isinstance(context.pending_question, dict) else {}
        )
        route_pending = str(
            pending.get("field") or pending.get("slot") or ""
        ).startswith("route_")
        entering_route = any(
            patch.target == "route_draft"
            and _canonical_field(
                patch.target, patch.field.strip(),
            ) != "preferences"
            for patch in plan.patches
        )
        route_stage = bool(route) or route_pending or entering_route
        prospective = {"travel_state": dict(state), "route_draft": dict(route),
                       "trip": {}, "preference": {}}
        seen: set[tuple[str, str]] = set()
        current_message = _norm_text(context.message)
        history_text = _norm_text(context.history_text)

        for index, raw_patch in enumerate(plan.patches):
            target = raw_patch.target
            field = _canonical_field(target, raw_patch.field.strip())
            if (
                target == "route_draft"
                and field == "preferences"
                and not route_stage
            ):
                # A standalone preference is not enough to enter route
                # planning. Keep it as a single-trip interest before any
                # lock, evidence, or cross-field validation runs.
                raw_patch = raw_patch.model_copy(update={
                    "target": "travel_state",
                    "field": "interests",
                })
                target = "travel_state"
                field = "interests"
            if target == "preference":
                result.rejected.append(self._issue(
                    index, raw_patch, "memory_scope_forbidden",
                    "长期偏好的写入由 W2 处理；本轮只记录候选",
                ))
                continue
            allowed = {
                "travel_state": _TRAVEL_FIELDS,
                "route_draft": _ROUTE_FIELDS,
                "trip": _TRIP_FIELDS,
                "preference": frozenset(),
            }[target]
            if field not in allowed:
                issue = self._issue(
                    index, raw_patch, "unsupported_field",
                    "这个字段不能由语义修改写入",
                )
                result.rejected.append(issue)
                continue
            if raw_patch.operation in _COLLECTION_OPERATIONS and field not in _LIST_FIELDS:
                result.rejected.append(self._issue(
                    index, raw_patch, "invalid_operation",
                    "该字段不支持 add/remove",
                ))
                continue
            if raw_patch.operation == "replace" and not raw_patch.explicit:
                result.rejected.append(self._issue(
                    index, raw_patch, "implicit_replacement",
                    "修改已有值必须明确标记为 replace",
                ))
                continue
            canonical_key = (
                "route_field" if target == "route_draft" and field in {
                    "origin", "dest", "destinations", "days_total",
                    "start_date", "end_date", "days_per_city", "order",
                    "travelers", "room_type", "budget_cny",
                } else f"{target}:{field}",
                field,
            )
            if canonical_key in seen:
                result.accepted = [
                    item for item in result.accepted
                    if (item[1].target, _canonical_field(item[1].target, item[1].field))
                    != (raw_patch.target, _canonical_field(raw_patch.target, raw_patch.field))
                ]
                result.rejected.append(self._issue(
                    index, raw_patch, "conflicting_patches",
                    "同一字段在本轮被重复修改",
                ))
                continue
            if not self._evidence_grounded(
                raw_patch, context, current_message, history_text,
                prospective[target].get(field),
            ):
                result.rejected.append(self._issue(
                    index, raw_patch, "evidence_required",
                    "关键事实缺少用户原话或当前状态依据",
                    reask=self._reask_for(field, "请确认这项信息"),
                ))
                continue
            normalized, error, value = self._normalize_value(raw_patch, field)
            if error:
                result.rejected.append(self._issue(
                    index, raw_patch, error[0], error[1],
                    value=value,
                    reask=self._reask_for(field, error[1]),
                ))
                continue
            current_value = prospective[target].get(field)
            if (
                raw_patch.evidence.source == "current_state"
                and raw_patch.operation not in {"remove", "clear"}
                and normalized != current_value
            ):
                result.rejected.append(self._issue(
                    index, raw_patch, "evidence_required",
                    "当前状态只能证明已有值，不能证明新的修改；请引用用户原话",
                    reask=self._reask_for(field, "请确认这项修改"),
                ))
                continue
            if self._locked(context, target, raw_patch, field):
                if not (raw_patch.explicit and raw_patch.operation in {
                    "replace", "remove", "clear",
                }):
                    result.rejected.append(self._issue(
                        index, raw_patch, "field_locked",
                        "字段已锁定；只有用户明确要求替换或清除时才能修改",
                    ))
                    continue
            key = (
                "route_field" if target == "route_draft" and field in {
                    "origin", "dest", "destinations", "days_total",
                    "start_date", "end_date", "days_per_city", "order",
                    "travelers", "room_type", "budget_cny",
                } else f"{target}:{field}",
                field,
            )
            seen.add(key)
            result.accepted.append((
                index,
                raw_patch.model_copy(update={"field": field, "value": normalized}),
            ))
            result.normalized_values[index] = normalized
            prospective[target][field] = self._prospective_value(
                prospective[target].get(field), raw_patch.operation, normalized,
            )

        if result.accepted:
            cross = self._validate_cross_field(
                plan, result, context, state, route, prospective,
            )
            if cross:
                # Cross-field constraints are atomic: ambiguous relationships are
                # clarified before any patch is committed.
                result.rejected.extend(cross)
                result.accepted = []
        return result

    @staticmethod
    def _issue(
        index: int,
        patch: StatePatch,
        code: str,
        message: str,
        *,
        value: Any = None,
        reask: dict[str, Any] | None = None,
    ) -> BoundaryIssue:
        return BoundaryIssue(
            code=code,
            field=patch.field,
            message=message,
            patch_index=index,
            value=value,
            reask=reask,
        )

    @staticmethod
    def _reask_for(field: str, message: str) -> dict[str, Any]:
        if field in _DATE_FIELDS:
            input_type = "date"
        elif field in {"travelers", "members", "party_confirmed"}:
            input_type = "party"
        else:
            input_type = "text"
        return {
            "question": message,
            "options": [],
            "field": field,
            "input_type": input_type,
        }

    @staticmethod
    def _evidence_grounded(
        patch: StatePatch,
        context: BoundaryContext,
        current_message: str,
        history_text: str,
        current_value: Any,
    ) -> bool:
        quote = _norm_text(patch.evidence.quote)
        if not quote:
            return False
        if patch.evidence.source == "user":
            return quote in current_message
        if patch.evidence.source == "history":
            return quote in history_text
        if patch.evidence.source == "current_state":
            if current_value is None:
                return False
            rendered = _norm_text(str(current_value))
            return rendered in quote or quote in rendered
        return False

    @staticmethod
    def _locked(
        context: BoundaryContext,
        target: str,
        patch: StatePatch,
        field: str,
    ) -> bool:
        if target in {"travel_state", "route_draft"}:
            try:
                state = coerce_travel_state(context.travel_state)
            except (TypeError, ValueError):
                state = None
            tracked = {
                "dest": ("dest", "destinations"),
                "destination": ("dest", "destinations"),
                "city": ("dest", "destinations"),
                "destinations": ("destinations", "dest"),
                "origin": ("origin",),
                "days": ("days",),
                "days_total": ("days",),
                "start_date": ("start_date",),
                "date": ("start_date",),
                "end_date": ("end_date",),
                "days_min": ("days_min",),
                "days_max": ("days_max",),
                "days_per_city": ("days_per_city",),
                "order": ("order",),
                "travelers": ("travelers",),
                "members": ("members",),
                "rooms": ("rooms",),
                "room_type": ("room_type",),
                "budget_cny": ("budget_cny",),
                "party_confirmed": ("party_confirmed",),
                "interests": ("interests",),
            }.get(field)
            if state is not None and tracked:
                for name in tracked:
                    value = getattr(state, name, None)
                    if getattr(value, "is_locked", False):
                        return True
        route = _route_dict(context.route_draft)
        if field == "party_confirmed" and route.get("party_confirmed"):
            return True
        return False

    @staticmethod
    def _prospective_value(current: Any, operation: str, value: Any) -> Any:
        if operation == "clear":
            return None
        if operation == "remove":
            if isinstance(current, list):
                return [item for item in current if item != value]
            return None
        if operation == "add":
            values = list(current) if isinstance(current, list) else []
            if value not in values:
                values.append(value)
            return values
        return value

    def _normalize_value(
        self,
        patch: StatePatch,
        field: str,
    ) -> tuple[Any, tuple[str, str] | None, Any]:
        operation, value = patch.operation, patch.value
        if operation == "clear":
            return None, None, None
        if operation in {"add", "remove"}:
            if field in _CITY_FIELDS | _CITY_LIST_FIELDS:
                canonical = (
                    resolve_dest(value) if isinstance(value, str) else None
                )
                if canonical is None:
                    return value, (
                        "unsupported_city", "暂不支持这个城市，请换一个受支持的城市",
                    ), value
                return canonical, None, value
            if not isinstance(value, str) or not value.strip():
                return value, ("invalid_list_item", "列表项必须是非空文本"), value
            return value.strip()[:200], None, value
        if field in _CITY_FIELDS:
            canonical = resolve_dest(str(value)) if isinstance(value, str) else None
            if canonical is None:
                return value, (
                    "unsupported_city",
                    "暂不支持这个城市，请换一个受支持的城市",
                ), value
            return canonical, None, value
        if field in _CITY_LIST_FIELDS:
            raw = _collection(value)
            if raw is None or not raw or len(raw) > 20:
                return value, ("invalid_city_list", "城市列表必须是非空数组"), value
            out: list[str] = []
            for item in raw:
                city = resolve_dest(item) if isinstance(item, str) else None
                if city is None:
                    return item, (
                        "unsupported_city", "暂不支持这个城市，请换一个受支持的城市",
                    ), item
                if city not in out:
                    out.append(city)
            return out, None, value
        if field in _DATE_FIELDS:
            raw_text = value.isoformat() if isinstance(value, date) else value
            try:
                parsed = date.fromisoformat(str(raw_text))
            except (TypeError, ValueError):
                return value, ("invalid_date", "日期请使用 YYYY-MM-DD 格式"), value
            return parsed, None, value
        if field in {"days", "days_min", "days_max"}:
            if type(value) is not int or not 1 <= value <= 30:
                return value, ("invalid_days", "天数必须是 1–30 的整数"), value
            return value, None, value
        if field == "days_per_city":
            raw = _collection(value)
            if raw is None or not raw or len(raw) > 30 or any(
                type(item) is not int or not 1 <= item <= 30 for item in raw
            ):
                return value, ("invalid_days_per_city", "每日分配必须是正整数数组"), value
            return list(raw), None, value
        if field in {"travelers", "rooms"}:
            if type(value) is not int or not 1 <= value <= 9:
                return value, ("invalid_travelers", "人数或房间数必须是 1–9 的整数"), value
            return value, None, value
        if field == "members":
            if type(value) is int and 1 <= value <= 20:
                return ["成人"] * value, None, value
            raw = _collection(value)
            if raw is None or not 1 <= len(raw) <= 20 or any(
                not isinstance(item, str) or not item.strip() for item in raw
            ):
                return value, ("invalid_members", "同行成员格式不合法"), value
            return [item.strip()[:20] for item in raw], None, value
        if field == "room_type":
            if not isinstance(value, str) or not 1 <= len(value.strip()) <= 20:
                return value, ("invalid_room_type", "房型不能超过 20 个字符"), value
            return value.strip(), None, value
        if field == "budget_cny":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return value, ("invalid_budget", "预算必须是大于 0 的金额"), value
            if not math.isfinite(float(value)) or not 0 < float(value) <= _MAX_BUDGET_CNY:
                return value, (
                    "invalid_budget", "预算必须大于 0 且不超过 10000000",
                ), value
            return int(value) if float(value).is_integer() else float(value), None, value
        if field in {"return_to_origin", "party_confirmed"}:
            if type(value) is not bool:
                return value, ("invalid_boolean", "该字段必须是布尔值"), value
            return value, None, value
        if field == "leg_action":
            if not isinstance(value, dict):
                return value, (
                    "invalid_leg_action", "缺失交通/酒店动作必须是对象",
                ), value
            action = value.get("action")
            if action not in {
                "train", "retry", "skip", "show_existing", "user_price",
            }:
                return value, (
                    "invalid_leg_action", "不支持的缺失交通/酒店处理动作",
                ), value
            normalized: dict[str, Any] = {"action": action}
            if action == "user_price":
                price = value.get("price_cny")
                if (
                    isinstance(price, bool)
                    or not isinstance(price, (int, float))
                    or not math.isfinite(float(price))
                    or not 1 <= float(price) <= 50_000
                ):
                    return value, (
                        "invalid_leg_price", "用户提供价格必须在 1–50000 元之间",
                    ), value
                normalized["price_cny"] = (
                    int(price) if float(price).is_integer() else float(price)
                )
            elif "price_cny" in value:
                return value, (
                    "invalid_leg_action", "只有 user_price 动作可以携带价格",
                ), value
            return normalized, None, value
        if field in {"interests", "preferences", "title"}:
            if isinstance(value, str):
                cleaned = value.strip()
                return (cleaned[:200], None, value) if cleaned else (
                    value, ("invalid_text", "内容不能为空"), value,
                )
            if field in {"interests", "preferences"}:
                raw = _collection(value)
                if raw is None or any(not isinstance(item, str) or not item.strip() for item in raw):
                    return value, ("invalid_list", "偏好必须是字符串数组"), value
                return [item.strip()[:200] for item in raw], None, value
        return value, None, value

    def _validate_cross_field(
        self,
        plan: SemanticTurnPlan,
        result: BoundaryResult,
        context: BoundaryContext,
        state: dict[str, Any],
        route: dict[str, Any],
        prospective: dict[str, dict[str, Any]],
    ) -> list[BoundaryIssue]:
        issues: list[BoundaryIssue] = []
        min_date, max_date = context.today, context.today + timedelta(days=365)
        for index, patch in result.accepted:
            if patch.field == "leg_action":
                issues.extend(self._validate_route_action(
                    result, route, patch, index,
                ))
                continue
            if patch.field not in _DATE_FIELDS or patch.value is None:
                continue
            parsed = patch.value if isinstance(patch.value, date) else date.fromisoformat(
                str(patch.value),
            )
            if parsed < min_date or parsed > max_date:
                issues.append(self._issue(
                    index, patch, "date_out_of_range",
                    f"日期必须在 {min_date.isoformat()} 到 {max_date.isoformat()} 之间",
                    value=str(parsed),
                    reask=self._reask_for(patch.field, "请选择范围内日期"),
                ))

        patched = {(patch.target, patch.field) for _, patch in result.accepted}
        route_fields = {
            field for target, field in patched if target == "route_draft"
        }
        merged = self._merged_constraints(state, route, prospective)
        # ``route_draft.dest`` replaces the list; list patches were already
        # reduced by operation (add/remove/replace/clear) in ``prospective``.
        dest_override: list[str] | None = None
        for _, patch in result.accepted:
            if patch.target == "route_draft" and patch.field == "dest":
                dest_override = [] if patch.operation == "clear" else [patch.value]
        if dest_override is not None:
            merged["destinations"] = dest_override or []
        else:
            prospective_destinations = prospective["route_draft"].get(
                "destinations",
            )
            if isinstance(prospective_destinations, list):
                merged["destinations"] = list(prospective_destinations)

        start = self._date_or_none(merged.get("start_date"))
        end = self._date_or_none(merged.get("end_date"))
        return_flag = merged.get("return_to_origin", True)
        route_context = bool(route) or "route_draft" in {
            target for target, _ in patched
        }
        if route and route_fields & {
            "start_date", "date", "end_date", "days", "days_total",
        }:
            r_start = self._date_or_none(
                prospective["route_draft"].get("start_date"),
            )
            r_end = self._date_or_none(
                prospective["route_draft"].get("end_date"),
            )
            r_days = prospective["route_draft"].get("days_total")
            r_return = prospective["route_draft"].get("return_to_origin", True)
            start_patch = bool(route_fields & {"start_date", "date"})
            end_patch = "end_date" in route_fields
            if r_start is not None and (
                end_patch or (start_patch and r_days is None)
            ):
                start = r_start
                end = r_end
                if end is not None and end >= r_start:
                    merged["days"] = (
                        (end - r_start).days + (1 if r_return else 0)
                    )
            elif r_start is not None and r_days is not None:
                start = r_start
                end = draft_end_date(r_start, r_days, r_return)
                merged["days"] = r_days
            elif r_start is not None:
                start = r_start
                end = r_end
            return_flag = r_return

        if start and end and end < start:
            issues.append(self._cross_issue(
                result, "end_date", "date_order", "返程/退房日期不能早于出发/入住日期",
            ))
        elif start and end:
            calendar_days = (end - start).days + 1
            trip_days = calendar_days - (
                1 if route_context and return_flag is False else 0
            )
            if trip_days < 1 or trip_days > 30:
                issues.append(self._cross_issue(
                    result, "start_date", "date_span_out_of_range",
                    "行程天数必须在 1–30 天之间，请重新选择出发和返程日期",
                    input_type="date_range",
                ))
        origin = merged.get("origin")
        destinations = self._route_destinations(merged)
        if origin and origin in destinations:
            issues.append(self._cross_issue(
                result, "destinations", "origin_is_destination",
                "出发地不能同时作为目的地，请确认城市角色",
            ))
        days = merged.get("days")
        distribution = merged.get("days_per_city")
        if (
            isinstance(distribution, list)
            and destinations
            and "days_per_city" in {field for _, field in patched}
        ):
            if len(distribution) != len(destinations):
                issues.append(self._cross_issue(
                    result, "days_per_city", "allocation_length",
                    "每日分配数量必须与城市数量一致",
                ))
            if type(days) is int and sum(
                item for item in distribution if type(item) is int
            ) != days:
                issues.append(self._cross_issue(
                    result, "days_per_city", "allocation_sum",
                    "每日分配总和必须等于总天数",
                ))
        order = merged.get("order")
        if (
            isinstance(order, list)
            and destinations
            and "order" in {field for _, field in patched}
            and (len(order) != len(destinations) or set(order) != set(destinations))
        ):
            issues.append(self._cross_issue(
                result, "order", "city_order",
                "游玩顺序必须恰好包含全部目的地且不重复",
            ))
        return issues

    def _validate_route_action(
        self,
        result: BoundaryResult,
        route: dict[str, Any],
        patch: StatePatch,
        index: int,
    ) -> list[BoundaryIssue]:
        pending = str(route.get("pending") or "").removeprefix("route_")
        action = str((patch.value or {}).get("action") or "")
        if pending == "leg":
            raw_keys = route.get("pending_legs")
            keys = [
                str(item) for item in raw_keys
                if isinstance(item, str) and item
            ] if isinstance(raw_keys, list) else []
            single = route.get("pending_leg")
            if isinstance(single, str) and single and single not in keys:
                keys.insert(0, single)
            if not keys:
                return [self._cross_issue(
                    result, "leg_action", "missing_pending_leg",
                    "当前没有待处理的缺失航段",
                )]
            if action in {"skip", "user_price"} and (
                len(keys) != 1 or not isinstance(single, str)
            ):
                return [self._cross_issue(
                    result, "leg_action", "bulk_leg_action",
                    "一次只处理一个缺失航段时才能放弃或输入价格",
                )]
            return []
        if pending == "hotel":
            keys = route.get("pending_hotel_keys")
            if not isinstance(keys, list) or not keys:
                return [self._cross_issue(
                    result, "leg_action", "missing_pending_hotel",
                    "当前没有待处理的酒店查询",
                )]
            if action not in {"retry", "show_existing"}:
                return [self._cross_issue(
                    result, "leg_action", "invalid_hotel_action",
                    "酒店缺失项只支持重查或先看已有结果",
                )]
            return []
        return [self._cross_issue(
            result, "leg_action", "missing_pending_action",
            "当前没有待确认的交通或酒店缺失项",
        )]

    @staticmethod
    def _cross_issue(
        result: BoundaryResult,
        field: str,
        code: str,
        message: str,
        *,
        input_type: str | None = None,
    ) -> BoundaryIssue:
        indexes = [
            index for index, patch in result.accepted if patch.field == field
        ]
        index = indexes[-1] if indexes else None
        return BoundaryIssue(
            code=code,
            field=field,
            message=message,
            patch_index=index,
            reask={
                "question": message,
                "options": [],
                "field": field,
                "input_type": input_type or (
                    "date" if field in _DATE_FIELDS else "text"
                ),
            },
        )

    @staticmethod
    def _date_or_none(value: Any) -> date | None:
        if isinstance(value, date):
            return value
        try:
            return date.fromisoformat(str(value)) if value else None
        except ValueError:
            return None

    @staticmethod
    def _route_destinations(values: dict[str, Any]) -> list[str]:
        raw = values.get("destinations")
        if isinstance(raw, list) and raw:
            return list(raw)
        dest = values.get("dest")
        return [dest] if isinstance(dest, str) and dest else []

    @classmethod
    def _merged_constraints(
        cls,
        state: dict[str, Any],
        route: dict[str, Any],
        prospective: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        merged = {**state, **route}
        merged.update(prospective["travel_state"])
        merged.update(prospective["route_draft"])
        if prospective["route_draft"].get("days_total") is not None:
            merged["days"] = prospective["route_draft"]["days_total"]
        elif prospective["travel_state"].get("days") is not None:
            merged["days"] = prospective["travel_state"]["days"]
        destinations = prospective["route_draft"].get(
            "destinations", prospective["travel_state"].get("destinations"),
        )
        if isinstance(destinations, list) and destinations:
            merged["destinations"] = destinations
        elif prospective["travel_state"].get("dest") or prospective["route_draft"].get("dest"):
            merged["destinations"] = [
                prospective["travel_state"].get("dest")
                or prospective["route_draft"].get("dest")
            ]
        return merged
