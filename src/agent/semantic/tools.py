"""Host boundary for travel tool arguments.

Tool choice remains with the model/agent. Before execution, this module checks
required values, supported cities, date windows/order, and whether values came
from the user or a persisted typed constraint. It never fills defaults.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Mapping

from src.agent.travel_state import coerce_travel_state
from src.destinations import resolve_dest


@dataclass(frozen=True)
class ToolBoundaryIssue:
    code: str
    message: str
    field: str
    input_type: str = "text"
    min: str | None = None
    max: str | None = None

    def need_input(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "question": self.message,
            "options": [],
            "field": self.field,
            "input_type": self.input_type,
        }
        if self.min:
            out["min"] = self.min
        if self.max:
            out["max"] = self.max
        return out


def _state_values(state: Any) -> dict[str, Any]:
    try:
        parsed = coerce_travel_state(state)
    except (TypeError, ValueError):
        return {}
    if parsed is None:
        return {}
    out: dict[str, Any] = {}
    for name in (
        "origin", "dest", "destinations", "start_date", "end_date",
        "days", "budget_cny", "interests", "travelers", "rooms", "room_type",
    ):
        value = parsed.get(name)
        if value is not None:
            out[name] = value
    return out


def _value(args: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        if name in args and args[name] is not None:
            return args[name]
    return None


def _iso_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def _single_city_inclusive_end_date(values: Mapping[str, Any]) -> date | None:
    """Derive the inclusive last day from confirmed single-city travel state.

    This helper is not for RouteDraft: its ``return_to_origin=False`` mode
    uses a different end-date rule. Invalid or legacy day counts never ground
    a derived date.
    """
    start = _iso_date(values.get("start_date"))
    days = values.get("days")
    if start is None or type(days) is not int or not 1 <= days <= 30:
        return None
    return start + timedelta(days=days - 1)


def _preference_items(value: Any) -> tuple[str, ...] | None:
    """Return an exact string/list preference shape without semantic expansion."""
    if isinstance(value, str):
        return (value,) if value.strip() else None
    if isinstance(value, (list, tuple)) and all(
        isinstance(item, str) and bool(item.strip()) for item in value
    ):
        return tuple(value)
    return None


def _matches_confirmed_preference(value: Any, confirmed: Any) -> bool:
    proposed_items = _preference_items(value)
    confirmed_items = _preference_items(confirmed)
    return (
        proposed_items is not None
        and confirmed_items is not None
        and proposed_items == confirmed_items
    )


def _grounded_in_text(value: Any, user_text: str) -> bool:
    """Require every proposed preference/value to occur in user text."""
    text = str(user_text or "")
    if isinstance(value, str):
        return value in text
    if isinstance(value, (list, tuple)):
        return bool(value) and all(
            isinstance(item, str) and bool(item.strip()) and item in text
            for item in value
        )
    return str(value) in text


class ToolBoundary:
    """Validate actual tool arguments immediately before a host/plugin call."""

    def validate_transport_call(
        self,
        name: str,
        args: Mapping[str, Any],
        *,
        state: Any,
        user_text: str,
        today: date,
    ) -> ToolBoundaryIssue | None:
        tool = str(name or "").rsplit("__", 1)[-1]
        minimum, maximum = today.isoformat(), (today + timedelta(days=365)).isoformat()
        state_values = _state_values(state)
        known_cities = {
            value for key in ("origin", "dest") if isinstance((value := state_values.get(key)), str)
        }
        destinations = state_values.get("destinations")
        if isinstance(destinations, (list, tuple)):
            known_cities.update(str(item) for item in destinations if isinstance(item, str))

        def missing(field: str, message: str, input_type: str = "text") -> ToolBoundaryIssue:
            return ToolBoundaryIssue(
                code="missing_required_argument",
                message=message,
                field=field,
                input_type=input_type,
                min=minimum if input_type in {"date", "date_range"} else None,
                max=maximum if input_type in {"date", "date_range"} else None,
            )

        def checked_city(raw: Any, field: str, question: str) -> ToolBoundaryIssue | None:
            if raw is None or not str(raw).strip():
                return missing(field, question)
            city = resolve_dest(str(raw))
            if city is None:
                return ToolBoundaryIssue(
                    "unsupported_city", "暂不支持这个城市，请换一个受支持的城市", field,
                )
            if city not in known_cities and city not in str(user_text or ""):
                return ToolBoundaryIssue(
                    "ungrounded_city",
                    "这个城市不是用户本轮提供或当前行程已确认的信息，请先确认。",
                    field,
                )
            return None

        if tool in {"check_flight", "check_train", "search_flights", "check_trip"}:
            origin_raw = _value(args, "ori_cityname", "origin")
            dest_raw = _value(args, "des_cityname", "dest", "destination")
            origin_issue = checked_city(
                origin_raw, "origin", "请问您从哪个城市出发？",
            )
            if origin_issue:
                return origin_issue
            dest_issue = checked_city(dest_raw, "dest", "请问您要去哪个城市？")
            if dest_issue:
                return dest_issue
            raw_date = _value(args, "date", "start_date")
            if raw_date is None or not str(raw_date).strip():
                return missing("start_date", "请问您计划哪天出发？", "date")
            return self._checked_date(raw_date, "start_date", state_values, user_text, today)

        if tool in {"check_hotel", "search_hotels"}:
            city_raw = _value(args, "cityname", "city")
            issue = checked_city(
                city_raw, "city", "请问您想查哪个城市的酒店？",
            )
            if issue:
                return issue
            checkin = _value(args, "datein", "checkin", "start_date")
            checkout = _value(args, "dateout", "checkout", "end_date")
            if checkin is None and checkout is None:
                return missing("start_date", "请问入住和退房分别是哪天？", "date_range")
            if checkin is None:
                return missing("start_date", "请问您哪天入住？", "date")
            issue = self._checked_date(
                checkin, "start_date", state_values, user_text, today,
            )
            if issue:
                return issue
            if checkout is None:
                return missing("end_date", "请问您哪天退房？", "date")
            start, end = _iso_date(checkin), _iso_date(checkout)
            if start and end and end <= start:
                return ToolBoundaryIssue(
                    "date_order", "退房日期必须晚于入住日期。", "end_date", "date",
                    minimum, maximum,
                )
            issue = self._checked_date(
                checkout, "end_date", state_values, user_text, today,
            )
            if issue:
                return issue
            return None

        if tool == "check_weather":
            city_raw = _value(args, "city", "cityname")
            issue = checked_city(
                city_raw, "city", "请问您想查哪个城市的天气？",
            )
            if issue:
                return issue
            raw_date = _value(args, "date", "start_date")
            if raw_date is None:
                return missing("start_date", "请问您想查询哪天的天气？", "date")
            return self._checked_date(
                raw_date, "start_date", state_values, user_text, today,
            )
        return None

    def validate_transport_context(
        self,
        given_context: Any,
        *,
        state: Any,
        user_text: str,
        today: date,
    ) -> ToolBoundaryIssue | None:
        """Check structured transport fields before a sub-agent can rewrite them.

        This is schema-key based, not natural-language classification: only
        keys already present in context are checked, and missing keys remain the
        concrete tool-call boundary's responsibility.
        """
        if not isinstance(given_context, Mapping):
            return None
        state_values = _state_values(state)
        known_cities = {
            value for key in ("origin", "dest") if isinstance((value := state_values.get(key)), str)
        }
        destinations = state_values.get("destinations")
        if isinstance(destinations, (list, tuple)):
            known_cities.update(str(item) for item in destinations if isinstance(item, str))
        origin_keys = {"origin", "from", "departure", "departure_city", "ori_cityname", "出发地", "出发城市"}
        dest_keys = {"dest", "destination", "to", "des_cityname", "到达地", "目的地", "目的地城市"}
        city_keys = dest_keys | {"city", "cityname", "城市", "城市名"}
        date_keys = {"date", "start_date", "出发日期"}
        checkin_keys = {"datein", "checkin", "check_in", "入住日期"}
        checkout_keys = {"dateout", "checkout", "check_out", "退房日期"}
        for key, raw in given_context.items():
            name = str(key).strip().lower()
            if raw in (None, ""):
                continue
            if name in origin_keys | dest_keys | city_keys:
                city = resolve_dest(str(raw))
                field = "origin" if name in origin_keys else (
                    "dest" if name in dest_keys else "city"
                )
                if city is None:
                    return ToolBoundaryIssue(
                        "unsupported_city", "暂不支持这个城市，请换一个受支持的城市", field,
                    )
                if city not in known_cities and city not in str(user_text or ""):
                    return ToolBoundaryIssue(
                        "ungrounded_city",
                        "这个城市不是用户本轮提供或当前行程已确认的信息，请先确认。",
                        field,
                    )
                continue
            if name in date_keys | checkin_keys | checkout_keys:
                field = (
                    "start_date" if name in date_keys | checkin_keys else "end_date"
                )
                issue = self._checked_date(
                    raw, field, state_values, user_text, today,
                )
                if issue is not None:
                    if issue.code in {"ungrounded_date", "invalid_date"}:
                        return ToolBoundaryIssue(
                            "ungrounded_date" if issue.code == "ungrounded_date" else issue.code,
                            (
                                "这个日期不是用户本轮提供或当前行程已确认的信息，请先确认。"
                                if issue.code == "ungrounded_date" else issue.message
                            ),
                            field,
                            "date",
                            issue.min,
                            issue.max,
                        )
                    return issue
        return None

    @staticmethod
    def _checked_date(
        raw: Any,
        field: str,
        state_values: dict[str, Any],
        user_text: str,
        today: date,
    ) -> ToolBoundaryIssue | None:
        parsed = _iso_date(raw)
        maximum_date = today + timedelta(days=365)
        if parsed is None:
            return ToolBoundaryIssue(
                "invalid_date", "日期请使用 YYYY-MM-DD 格式。", field, "date",
                today.isoformat(), maximum_date.isoformat(),
            )
        if parsed < today or parsed > maximum_date:
            return ToolBoundaryIssue(
                "date_out_of_range",
                f"日期必须在 {today.isoformat()} 到 {maximum_date.isoformat()} 之间。",
                field, "date", today.isoformat(), maximum_date.isoformat(),
            )
        state_dates = {
            str(value) for key in ("start_date", "end_date")
            if (value := state_values.get(key))
        }
        derived_end = _single_city_inclusive_end_date(state_values)
        if derived_end is not None:
            state_dates.add(derived_end.isoformat())
        grounded = parsed.isoformat() in state_dates or parsed.isoformat() in str(user_text or "")
        if not grounded:
            return ToolBoundaryIssue(
                "ungrounded_date",
                "这个日期不是用户本轮提供或当前行程已确认的信息，请先确认。",
                field, "date", today.isoformat(), maximum_date.isoformat(),
            )
        return None

    @staticmethod
    def _checks_argument_grounding(
        args: Mapping[str, Any],
        *,
        state: Any,
        user_text: str,
        today: date,
    ) -> ToolBoundaryIssue | None:
        # Delegate constraints are checked by their planner boundary. This
        # helper is intentionally conservative about only the facts the model
        # often fabricates: dates, city roles, counts, and money.
        known = _state_values(state)
        for name in (
            "start_date", "end_date", "days", "days_total", "travelers",
            "rooms", "budget_cny",
        ):
            if name not in args:
                continue
            value = args[name]
            expected_name = "days" if name == "days_total" else name
            expected = known.get(expected_name)
            if expected is not None and value != expected:
                return ToolBoundaryIssue(
                    "argument_conflict",
                    "工具参数与已确认的行程状态不一致，请按当前状态重试。",
                    name,
                )
            if expected is None and str(value) not in str(user_text or ""):
                return ToolBoundaryIssue(
                    "ungrounded_argument",
                    "工具参数不是用户已确认的信息，请先询问。",
                    name,
                )
        return None
def validate_active_tool(
    name: str,
    active_tool_names: Any,
) -> ToolBoundaryIssue | None:
    """Reject calls outside this turn's exposed active tool set."""
    if active_tool_names is None:
        return None
    if name in active_tool_names:
        return None
    return ToolBoundaryIssue(
        code="tool_not_active",
        message=f"工具 {name} 不在本轮可用工具集合中，已拒绝调用。",
        field="tool",
    )


def validate_tool_call(
    name: str,
    args: Mapping[str, Any],
    *,
    state: Any,
    user_text: str,
    today: date,
) -> ToolBoundaryIssue | None:
    """Apply the transport boundary to a concrete host call."""
    issue = ToolBoundary().validate_transport_call(
        name, args, state=state, user_text=user_text, today=today,
    )
    if issue is not None:
        return issue
    tool = str(name or "").rsplit("__", 1)[-1]
    if tool in {"check_flight", "check_train", "search_flights", "check_trip",
                "check_hotel", "search_hotels", "check_weather"}:
        return None
    return ToolBoundary._checks_argument_grounding(
        args, state=state, user_text=user_text, today=today,
    )


def validate_delegate_constraints(
    name: str,
    args: Mapping[str, Any],
    *,
    state: Any,
    route_draft: Any,
    user_text: str,
    today: date,
) -> ToolBoundaryIssue | None:
    """Reject planner constraints that contradict reduced host-owned state."""
    tool = str(name or "")
    if tool not in {"delegate_trip_planner", "delegate_route_planner"}:
        return None
    supplied = args.get("constraints")
    if supplied is None:
        return None
    if not isinstance(supplied, Mapping):
        return ToolBoundaryIssue(
            "invalid_constraints", "行程约束必须是对象。", "constraints",
        )
    known = _state_values(state)
    draft = route_draft if isinstance(route_draft, Mapping) else {}
    expected = {
        **known,
        **dict(draft),
        "days_total": draft.get("days_total", known.get("days")),
        "destinations": draft.get("destinations", known.get("destinations")),
        "order": draft.get("order"),
        "days_per_city": draft.get("days_per_city"),
        "start_date": draft.get("start_date", known.get("start_date")),
        "end_date": draft.get("end_date", known.get("end_date")),
    }
    # For a single-city trip the draft may not exist yet. The inclusive last
    # day is still a host-derived consequence of two confirmed facts, not a
    # new fact supplied by the model.
    if not draft and expected.get("end_date") is None:
        derived_end = _single_city_inclusive_end_date({
            "start_date": expected.get("start_date"),
            "days": expected.get("days_total"),
        })
        expected["end_date"] = (
            derived_end.isoformat() if derived_end is not None else None
        )
    aliases = {
        "dest": ("dest", "city"),
        "city": ("dest", "city"),
        "destination": ("dest", "city"),
        "origin": ("origin",),
        "days": ("days", "days_total"),
        "days_total": ("days_total", "days"),
    }
    confirmed_preference = (
        draft.get("preferences")
        if draft.get("preferences") is not None
        else (known.get("interests") if not draft else None)
    )
    for key, value in supplied.items():
        if key in {"request", "task"} or value is None:
            continue
        if (
            key in {"preferences", "interests"}
            and confirmed_preference is not None
        ):
            if not _matches_confirmed_preference(value, confirmed_preference):
                return ToolBoundaryIssue(
                    "argument_conflict",
                    "工具约束与宿主已归约的状态不一致，请使用当前已确认状态重试。",
                    str(key),
                )
            continue
        candidates = aliases.get(key, (key,))
        host_value = next(
            (expected.get(candidate) for candidate in candidates
             if expected.get(candidate) is not None),
            None,
        )
        if host_value is not None:
            if value != host_value:
                return ToolBoundaryIssue(
                    "argument_conflict",
                    "工具约束与宿主已归约的状态不一致，请使用当前已确认状态重试。",
                    str(key),
                )
            continue
        # Empty collections and schema defaults are not model-created facts.
        # Every other newly invented value needs a user quote; a preference
        # list is grounded item by item rather than by its Python repr.
        is_default = (
            (type(value) is int and value == 1)
            or value == "大床房"
            or (key == "return_to_origin" and value is True)
        )
        if value not in ([], {}, "", None) and not is_default and not _grounded_in_text(
            value, user_text,
        ):
            return ToolBoundaryIssue(
                "ungrounded_argument",
                "工具约束包含用户未提供或状态中未确认的值，请先询问。",
                str(key),
            )
        if key in {"start_date", "end_date", "days", "days_total"}:
            return ToolBoundaryIssue(
                "missing_required_argument",
                "需要先确认这项行程信息。" + (
                    "请告诉我出发日期。" if key in {"start_date", "end_date"}
                    else "请告诉我出行天数。"
                ),
                "start_date" if key in {"start_date", "end_date"} else "days",
                "date" if key in {"start_date", "end_date"} else "text",
                today.isoformat(),
                (today + timedelta(days=365)).isoformat(),
            )
    return None
