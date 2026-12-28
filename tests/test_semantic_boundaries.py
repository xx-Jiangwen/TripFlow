"""Deterministic boundary tests for model-proposed patches."""

from __future__ import annotations

from datetime import date

import pytest

from src.agent.semantic.boundaries import (
    _TRAVEL_FIELDS,
    BoundaryContext,
    BoundaryValidator,
    _canonical_field,
)
from src.agent.semantic.schemas import (
    Evidence,
    SemanticTurnPlan,
    StatePatch,
)
from src.agent.travel_state import AgentTravelState
from src.state.travel_state import FieldStatus, FieldValue

TODAY = date(2026, 12, 27)


def _patch(
    field: str,
    value,
    quote: str,
    *,
    target: str = "travel_state",
    operation: str = "set",
    explicit: bool = False,
) -> StatePatch:
    return StatePatch(
        target=target,
        field=field,
        operation=operation,
        value=value,
        evidence=Evidence(quote=quote),
        explicit=explicit,
    )


def _validate(
    *patches: StatePatch,
    message: str,
    state=None,
    route_draft=None,
    intent: str = "update_state",
    confidence: float = 0.95,
) -> object:
    plan = SemanticTurnPlan(
        intent=intent,
        patches=list(patches),
        confidence=confidence,
    )
    return BoundaryValidator().validate(
        plan,
        BoundaryContext(
            message=message,
            today=TODAY,
            travel_state=state,
            route_draft=route_draft,
            owner_user_id="u",
            topic_user_id="u",
        ),
    )


@pytest.mark.parametrize("city", ["火星", "Atlantis", ""])
def test_boundary_rejects_city_outside_shared_whitelist(city):
    result = _validate(
        _patch("dest", city, "去火星"), message="去火星",
    )
    assert not result.accepted
    assert result.rejected[0].code == "unsupported_city"


def test_boundary_normalizes_supported_city_from_destinations_source():
    result = _validate(
        _patch("dest", "杭州市", "去杭州市"), message="去杭州市",
    )
    assert result.ok
    assert result.accepted[0][1].value == "杭州"


@pytest.mark.parametrize(
    ("value", "code"),
    [
        ("2026-12-26", "date_out_of_range"),
        ("2027-12-28", "date_out_of_range"),
        ("not-a-date", "invalid_date"),
    ],
)
def test_boundary_enforces_date_window_and_format(value, code):
    result = _validate(
        _patch("start_date", value, value), message=value,
    )
    assert not result.accepted
    assert result.rejected[0].code == code


def test_boundary_rejects_end_before_start_atomically():
    result = _validate(
        _patch("start_date", "2027-01-10", "1月10日"),
        _patch("end_date", "2027-01-09", "1月9日"),
        message="1月10日出发，1月9日返程",
    )
    assert not result.accepted
    assert any(issue.code == "date_order" for issue in result.rejected)


@pytest.mark.parametrize("days", [0, 31, -2, True, "5"])
def test_boundary_enforces_day_range(days):
    result = _validate(_patch("days", days, "玩几天"), message="玩几天")
    assert not result.accepted
    assert result.rejected[0].code == "invalid_days"


def test_boundary_checks_days_per_city_length_and_sum():
    route = {
        "destinations": ["成都", "杭州"],
        "days_total": 5,
        "origin": "北京",
        "start_date": "2027-01-01",
        "preferences": "轻松",
    }
    result = _validate(
        _patch(
            "days_per_city", [2, 2], "成都2天杭州2天",
            target="route_draft",
        ),
        message="成都2天杭州2天",
        route_draft=route,
    )
    assert not result.accepted
    assert any(issue.code == "allocation_sum" for issue in result.rejected)


def test_boundary_checks_order_contains_every_destination():
    route = {
        "origin": "北京",
        "destinations": ["成都", "杭州"],
        "days_total": 5,
        "start_date": "2027-01-01",
    }
    result = _validate(
        _patch("order", ["成都"], "先去成都", target="route_draft"),
        message="先去成都",
        route_draft=route,
    )
    assert not result.accepted
    assert any(issue.code == "city_order" for issue in result.rejected)


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("travelers", 0, "invalid_travelers"),
        ("travelers", 10, "invalid_travelers"),
        ("rooms", 0, "invalid_travelers"),
        ("room_type", "", "invalid_room_type"),
        ("budget_cny", 0, "invalid_budget"),
        ("budget_cny", 10_000_001, "invalid_budget"),
    ],
)
def test_boundary_enforces_party_room_and_budget_ranges(field, value, code):
    result = _validate(_patch(field, value, "数值"), message="数值")
    assert not result.accepted
    assert result.rejected[0].code == code


def test_boundary_requires_exact_user_evidence_for_a_new_fact():
    result = _validate(
        _patch("origin", "杭州", "从杭州出发"), message="去成都",
    )
    assert not result.accepted
    assert result.rejected[0].code == "evidence_required"


def test_boundary_allows_current_state_as_evidence_for_retaining_a_fact():
    state = AgentTravelState(
        origin=FieldValue(
            value="杭州", status=FieldStatus.USER_PROVIDED,
        ),
    )
    result = _validate(
        _patch("origin", "杭州", "杭州", operation="replace", explicit=True),
        message="预算改成6000",
        state=state,
    )
    # The quote was deliberately marked as user evidence by the helper and did
    # not appear in this message, so it cannot be reused as new user evidence.
    assert not result.accepted
    patch = result_plan = SemanticTurnPlan(
        intent="update_state",
        patches=[StatePatch(
            target="travel_state",
            field="origin",
            operation="replace",
            value="杭州",
            explicit=True,
            evidence=Evidence(quote="杭州", source="current_state"),
        )],
        confidence=0.95,
    )
    retried = BoundaryValidator().validate(
        result_plan,
        BoundaryContext(
            message="预算改成6000", today=TODAY, travel_state=state,
            owner_user_id="u", topic_user_id="u",
        ),
    )
    assert retried.ok


def test_boundary_rejects_conflicting_patch_duplicates():
    result = _validate(
        _patch("days", 5, "5天"),
        _patch("days", 6, "5天"),
        message="5天",
    )
    assert not result.accepted
    assert any(issue.code == "conflicting_patches" for issue in result.rejected)


def test_boundary_rejects_implicit_change_to_locked_field():
    state = AgentTravelState(
        start_date=FieldValue(
            value="2027-01-10",
            status=FieldStatus.BOOKED,
            locked=True,
        ),
    )
    result = _validate(
        _patch("start_date", "2027-01-11", "改成1月11日"),
        message="改成1月11日",
        state=state,
    )
    assert not result.accepted
    assert result.rejected[0].code == "field_locked"


def test_boundary_rejects_another_users_target_topic():
    plan = SemanticTurnPlan(
        intent="switch_topic",
        topic_id="topic-other",
        confidence=0.95,
    )
    result = BoundaryValidator().validate(
        plan,
        BoundaryContext(
            message="回到另一个话题",
            today=TODAY,
            owner_user_id="u1",
            topic_user_id="u2",
            available_topic_ids={"topic-other"},
        ),
    )
    assert result.rejected[0].code == "topic_forbidden"


def test_boundary_adds_and_removes_one_canonical_city_list_item():
    state = AgentTravelState(
        destinations=FieldValue(
            value=["成都"],
            status=FieldStatus.USER_PROVIDED,
        ),
    )
    added = _validate(
        _patch(
            "destinations", "南京市", "加上南京市",
            operation="add",
        ),
        message="加上南京市",
        state=state,
    )
    assert added.ok
    assert added.accepted[0][1].value == "南京"

    state = AgentTravelState(
        destinations=FieldValue(
            value=["成都", "南京"],
            status=FieldStatus.USER_PROVIDED,
        ),
    )
    removed = _validate(
        _patch(
            "destinations", "成都市", "去掉成都市",
            operation="remove",
        ),
        message="去掉成都市",
        state=state,
    )
    assert removed.ok
    assert removed.accepted[0][1].value == "成都"


def test_boundary_validates_destination_add_with_allocation_and_order():
    route = {
        "origin": "北京",
        "destinations": ["成都"],
        "days_total": 5,
        "days_per_city": [5],
        "order": ["成都"],
    }
    result = _validate(
        _patch(
            "destinations", "杭州", "加上杭州",
            target="route_draft", operation="add",
        ),
        _patch(
            "days_per_city", [2, 3], "杭州2天、成都3天",
            target="route_draft", operation="replace", explicit=True,
        ),
        _patch(
            "order", ["杭州", "成都"], "按杭州再到成都玩",
            target="route_draft", operation="replace", explicit=True,
        ),
        message="加上杭州，杭州2天、成都3天，按杭州再到成都玩",
        route_draft=route,
    )

    assert result.ok, [issue.code for issue in result.rejected]
    assert result.accepted[0][1].value == "杭州"


def test_boundary_validates_destination_remove_with_allocation_and_order():
    route = {
        "origin": "北京",
        "destinations": ["成都", "杭州"],
        "days_total": 5,
        "days_per_city": [2, 3],
        "order": ["成都", "杭州"],
    }
    result = _validate(
        _patch(
            "destinations", "成都", "去掉成都",
            target="route_draft", operation="remove",
        ),
        _patch(
            "days_per_city", [5], "杭州5天",
            target="route_draft", operation="replace", explicit=True,
        ),
        _patch(
            "order", ["杭州"], "只去杭州",
            target="route_draft", operation="replace", explicit=True,
        ),
        message="去掉成都，杭州5天，只去杭州",
        route_draft=route,
    )

    assert result.ok, [issue.code for issue in result.rejected]
    assert result.accepted[0][1].value == "成都"


def test_boundary_added_destination_cannot_duplicate_origin():
    result = _validate(
        _patch(
            "destinations", "杭州", "加上杭州",
            target="route_draft", operation="add",
        ),
        message="加上杭州",
        route_draft={"origin": "杭州", "destinations": ["成都"]},
    )

    assert not result.accepted
    assert any(issue.code == "origin_is_destination" for issue in result.rejected)


def test_reducible_travel_fields_are_exactly_supported_by_reducer():
    instance = AgentTravelState()
    writable = {
        name for name in AgentTravelState.model_fields
        if isinstance(getattr(instance, name), FieldValue)
    }
    boundary_writable = {
        _canonical_field("travel_state", field) for field in _TRAVEL_FIELDS
    }

    assert boundary_writable <= writable
    assert "preferences" not in boundary_writable


def test_boundary_forbids_the_w1_long_term_preference_target():
    result = _validate(
        _patch(
            "preferences", "不吃海鲜", "我不吃海鲜", target="preference",
        ),
        message="我不吃海鲜",
    )
    assert not result.accepted
    assert result.rejected[0].code == "memory_scope_forbidden"


def test_boundary_rejects_origin_as_the_same_destination_atomically():
    result = _validate(
        _patch("origin", "杭州", "从杭州"),
        _patch("dest", "杭州", "去杭州"),
        message="从杭州去杭州",
    )
    assert not result.accepted
    assert any(issue.code == "origin_is_destination" for issue in result.rejected)


def _locked_state(name: str, value):
    state = AgentTravelState()
    setattr(state, name, FieldValue(
        value=value, status=FieldStatus.USER_PROVIDED, locked=True,
    ))
    return state


@pytest.mark.parametrize(
    ("field", "locked_field", "current", "replacement", "route"),
    [
        (
            "origin", "origin", "北京", "杭州",
            {"origin": "北京", "destinations": ["成都"]},
        ),
        (
            "dest", "dest", "成都", "杭州",
            {"origin": "北京", "destinations": ["成都"]},
        ),
        (
            "destinations", "destinations", ["成都"], ["杭州"],
            {"origin": "北京", "destinations": ["成都"]},
        ),
        (
            "start_date", "start_date", "2027-01-01", "2027-01-02",
            {
                "origin": "北京", "destinations": ["成都"], "days_total": 5,
                "start_date": "2027-01-01",
            },
        ),
        (
            "end_date", "end_date", "2027-01-05", "2027-01-06",
            {
                "origin": "北京", "destinations": ["成都"], "days_total": 5,
                "start_date": "2027-01-01", "end_date": "2027-01-05",
            },
        ),
        (
            "days_total", "days", 5, 6,
            {
                "origin": "北京", "destinations": ["成都"], "days_total": 5,
                "start_date": "2027-01-01",
            },
        ),
    ],
)
def test_route_draft_shared_field_respects_travel_state_lock(
    field, locked_field, current, replacement, route,
):
    message = f"把{field}改成{replacement}"
    result = _validate(
        _patch(field, replacement, message, target="route_draft"),
        message=message,
        state=_locked_state(locked_field, current),
        route_draft=route,
    )

    assert not result.accepted
    assert result.rejected[0].code == "field_locked"


@pytest.mark.parametrize(
    ("field", "locked_field", "current", "replacement", "route"),
    [
        (
            "origin", "origin", "北京", "杭州",
            {"origin": "北京", "destinations": ["成都"]},
        ),
        (
            "dest", "dest", "成都", "杭州",
            {"origin": "北京", "destinations": ["成都"]},
        ),
        (
            "destinations", "destinations", ["成都"], ["杭州"],
            {"origin": "北京", "destinations": ["成都"]},
        ),
        (
            "start_date", "start_date", "2027-01-01", "2027-01-02",
            {
                "origin": "北京", "destinations": ["成都"], "days_total": 5,
                "start_date": "2027-01-01",
            },
        ),
        (
            "end_date", "end_date", "2027-01-05", "2027-01-06",
            {
                "origin": "北京", "destinations": ["成都"], "days_total": 5,
                "start_date": "2027-01-01", "end_date": "2027-01-05",
            },
        ),
        (
            "days_total", "days", 5, 6,
            {
                "origin": "北京", "destinations": ["成都"], "days_total": 5,
                "start_date": "2027-01-01",
            },
        ),
    ],
)
def test_route_draft_explicit_replace_can_override_travel_state_lock(
    field, locked_field, current, replacement, route,
):
    message = f"把{field}换成{replacement}"
    result = _validate(
        _patch(
            field, replacement, message,
            target="route_draft", operation="replace", explicit=True,
        ),
        message=message,
        state=_locked_state(locked_field, current),
        route_draft=route,
    )

    assert result.ok, [issue.code for issue in result.rejected]


def _pending_leg_route(**updates):
    route = {
        "origin": "成都",
        "destinations": ["北京"],
        "days_total": 2,
        "start_date": "2027-01-01",
        "days_per_city": [2],
        "pending": "leg",
        "pending_leg": "成都-北京-2027-01-01",
        "pending_legs": ["成都-北京-2027-01-01"],
    }
    route.update(updates)
    return route


def test_boundary_accepts_a_typed_pending_leg_action():
    result = _validate(
        _patch(
            "leg_action", {"action": "retry"}, "重试",
            target="route_draft",
        ),
        message="重试",
        route_draft=_pending_leg_route(),
    )
    assert result.ok
    assert result.accepted[0][1].value == {"action": "retry"}


def test_boundary_rejects_a_leg_action_without_a_pending_leg():
    result = _validate(
        _patch(
            "leg_action", {"action": "retry"}, "重试",
            target="route_draft",
        ),
        message="重试",
        route_draft={"origin": "成都", "destinations": ["北京"]},
    )
    assert not result.accepted
    assert result.rejected[0].code == "missing_pending_action"


def test_boundary_bounds_a_user_supplied_leg_price():
    result = _validate(
        _patch(
            "leg_action",
            {"action": "user_price", "price_cny": 50_001},
            "五万元",
            target="route_draft",
        ),
        message="五万元",
        route_draft=_pending_leg_route(),
    )
    assert not result.accepted
    assert result.rejected[0].code == "invalid_leg_price"


def test_boundary_rejects_a_date_range_longer_than_thirty_days():
    result = _validate(
        _patch("start_date", "2027-01-01", "1月1日出发"),
        _patch("end_date", "2027-02-15", "2月15日返程"),
        message="2027年1月1日出发，2月15日返程",
    )
    assert not result.accepted
    issue = next(
        item for item in result.rejected
        if item.code == "date_span_out_of_range"
    )
    assert issue.reask["input_type"] == "date_range"


def test_boundary_recomputes_route_end_when_start_date_changes():
    route = {
        "origin": "成都",
        "destinations": ["北京"],
        "days_total": 5,
        "start_date": "2027-01-01",
        "end_date": "2027-01-05",
        "preferences": "经典",
    }
    result = _validate(
        _patch(
            "start_date", "2027-02-01", "2月1日出发",
            target="route_draft",
        ),
        message="2月1日出发",
        route_draft=route,
    )
    assert result.ok, [issue.code for issue in result.rejected]


def test_boundary_checks_allocation_against_a_patched_date_range():
    route = {
        "origin": "北京",
        "destinations": ["成都"],
        "days_total": 5,
        "start_date": "2027-01-01",
        "end_date": "2027-01-05",
    }
    result = _validate(
        _patch("start_date", "2027-02-01", "2月1日", target="route_draft"),
        _patch("end_date", "2027-02-06", "2月6日", target="route_draft"),
        _patch("days_per_city", [4], "成都4天", target="route_draft"),
        message="2月1日到2月6日，成都4天",
        route_draft=route,
    )
    assert not result.accepted
    assert any(issue.code == "allocation_sum" for issue in result.rejected)
