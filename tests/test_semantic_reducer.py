"""Pure reducer tests: edits, clears, pending, locks, invalidation, versions."""

from __future__ import annotations

from datetime import date

import pytest

from src.agent.route_plan import RouteDraft
from src.agent.semantic.boundaries import BoundaryContext, BoundaryValidator
from src.agent.semantic.reducer import SemanticState, StateReducer
from src.agent.semantic.schemas import Evidence, SemanticTurnPlan, StatePatch
from src.agent.travel_state import AgentTravelState, day_max_value
from src.state.travel_state import FieldStatus, FieldValue

TODAY = date(2026, 12, 27)


def _patch(
    target: str,
    field: str,
    value,
    quote: str,
    *,
    operation: str = "set",
    explicit: bool = False,
) -> StatePatch:
    return StatePatch(
        target=target,
        field=field,
        operation=operation,
        value=value,
        explicit=explicit,
        evidence=Evidence(quote=quote),
    )


def _reduce(snapshot, message, *patches, intent="update_state", expected=None):
    plan = SemanticTurnPlan(intent=intent, patches=list(patches), confidence=0.95)
    boundary = BoundaryValidator().validate(
        plan,
        BoundaryContext(
            message=message,
            today=TODAY,
            travel_state=snapshot.travel_state,
            route_draft=snapshot.route_draft,
            pending_question=snapshot.pending,
            owner_user_id="u",
            topic_user_id="u",
        ),
    )
    return StateReducer().reduce(
        snapshot, plan, boundary, today=TODAY,
        expected_version=snapshot.state_version,
    )


def _state(**values) -> AgentTravelState:
    state = AgentTravelState()
    for name, value in values.items():
        setattr(state, name, FieldValue(
            value=value,
            status=FieldStatus.USER_PROVIDED,
            updated_turn=1,
        ))
    return state


def test_reducer_changes_a_previously_set_field_and_increments_version():
    snapshot = SemanticState(
        travel_state=_state(origin="成都", budget_cny=5000),
        state_version=4,
        topic_id="topic-1",
    )
    result = _reduce(
        snapshot,
        "把出发地改成杭州",
        _patch(
            "travel_state", "origin", "杭州", "把出发地改成杭州",
            operation="replace", explicit=True,
        ),
    )

    assert result.changed is True
    assert result.version_before == 4
    assert result.version_after == 5
    assert result.state.travel_state.get("origin") == "杭州"
    assert result.state.travel_state.get("budget_cny") == 5000
    assert result.applied[0].before == "成都"
    assert result.applied[0].after == "杭州"
    assert result.applied[0].evidence == "把出发地改成杭州"


def test_reducer_applies_multiple_fields_in_one_versioned_turn():
    snapshot = SemanticState(travel_state=_state(dest="成都"))
    result = _reduce(
        snapshot,
        "改去杭州，玩6天，预算8000",
        _patch(
            "travel_state", "dest", "杭州", "改去杭州",
            operation="replace", explicit=True,
        ),
        _patch("travel_state", "days", 6, "玩6天"),
        _patch("travel_state", "budget_cny", 8000, "预算8000"),
    )

    assert result.changed
    assert result.version_after == 1
    assert len(result.applied) == 3
    assert result.state.travel_state.get("dest") == "杭州"
    assert result.state.travel_state.get("days") == 6
    assert result.state.travel_state.get("budget_cny") == 8000
    assert {"final_itinerary", "route_options", "hotels"} <= set(result.invalidated)


def test_reducer_clears_a_field_with_an_audited_reason():
    snapshot = SemanticState(travel_state=_state(budget_cny=8000))
    result = _reduce(
        snapshot,
        "清空预算",
        _patch(
            "travel_state", "budget_cny", None, "清空预算",
            operation="clear", explicit=True,
        ),
    )

    assert result.state.travel_state.get("budget_cny") is None
    assert result.applied[0].operation == "clear"
    assert result.applied[0].before == 8000
    assert result.applied[0].after is None


def test_unrelated_edit_rebuilds_but_does_not_consume_route_pending_question():
    draft = RouteDraft(
        origin="北京",
        destinations=["成都"],
        days_total=5,
    )
    snapshot = SemanticState(
        travel_state=_state(dest="成都"),
        route_draft=draft,
        pending={
            "slot": "route_start_date",
            "field": "route_start_date",
            "question": "哪天出发？",
            "kind": "route",
        },
    )
    result = _reduce(
        snapshot,
        "更喜欢轻松一点",
        _patch(
            "route_draft", "preferences", "轻松慢游", "更喜欢轻松一点",
        ),
    )

    assert result.state.route_draft is not None
    assert result.state.route_draft.preferences == "轻松慢游"
    assert result.state.pending is not None
    assert result.state.pending["field"] == "route_start_date"
    assert result.question is not None
    assert result.question.field == "route_start_date"


def test_route_change_invalidates_old_route_hotel_price_and_final_locks():
    draft = RouteDraft(
        origin="北京",
        destinations=["成都", "杭州"],
        days_total=6,
        start_date=date(2027, 1, 1),
        preferences="经典",
        days_per_city=[3, 3],
        pending_legs=["flight"],
        pending_hotel_keys=[["成都|2027-01-01|2027-01-04"]],
        leg_overrides={"leg": {"price": 1}},
    )
    snapshot = SemanticState(
        route_draft=draft,
        pending={"slot": "route_days_per_city", "field": "route_days_per_city"},
        state_version=2,
    )
    result = _reduce(
        snapshot,
        "改成成都2天、杭州4天",
        _patch(
            "route_draft", "days_per_city", [2, 4],
            "改成成都2天、杭州4天",
            operation="replace", explicit=True,
        ),
    )

    assert result.changed
    assert result.state.pending is None
    assert result.state.route_draft.days_per_city == [2, 4]
    assert result.state.route_draft.pending_legs == []
    assert result.state.route_draft.pending_hotel_keys == []
    assert result.state.route_draft.leg_overrides is None
    assert result.state.route_draft.pending_attraction_artifact_id is None
    assert {"route_options", "flights", "hotels", "attractions", "final_itinerary"} <= set(
        result.invalidated,
    )
    assert any("最终行程已失效" in note for note in result.state.route_draft.notes)


def test_party_change_invalidates_hotel_price_and_final_but_not_route():
    draft = RouteDraft(
        origin="北京",
        destinations=["成都"],
        days_total=5,
        start_date=date(2027, 1, 1),
        preferences="经典",
        days_per_city=[5],
        travelers=2,
        room_type="大床房",
    )
    snapshot = SemanticState(route_draft=draft)
    result = _reduce(
        snapshot,
        "改成4个人，双床房",
        _patch(
            "route_draft", "travelers", 4, "改成4个人",
            operation="replace", explicit=True,
        ),
        _patch(
            "route_draft", "room_type", "双床房", "双床房",
            operation="replace", explicit=True,
        ),
    )

    assert set(result.invalidated) == {"hotels", "prices", "final_itinerary"}
    assert "route_options" not in result.invalidated
    assert result.state.route_draft.travelers == 4
    assert result.state.route_draft.room_type == "双床房"


def test_preference_change_invalidates_only_attraction_draft_and_final():
    snapshot = SemanticState(
        travel_state=_state(dest="成都"),
        route_draft=RouteDraft(
            origin="北京", destinations=["成都"], days_total=4,
            start_date=date(2027, 1, 1), preferences="经典",
            days_per_city=[4],
            pending_attraction_artifact_id="attraction-card",
            pending_hotel_constraints={"stays": [{"city": "成都"}]},
        ),
    )
    result = _reduce(
        snapshot,
        "改成轻松慢游",
        _patch(
            "route_draft", "preferences", "轻松慢游", "改成轻松慢游",
            operation="replace", explicit=True,
        ),
    )
    assert set(result.invalidated) == {"attractions", "final_itinerary"}
    assert result.state.route_draft.pending_attraction_artifact_id is None
    assert result.state.route_draft.pending_hotel_constraints is None


def test_cancel_clears_pending_without_writing_a_fact():
    snapshot = SemanticState(
        travel_state=_state(dest="成都"),
        pending={"field": "days", "slot": "days", "question": "玩几天？"},
        state_version=3,
    )
    result = _reduce(snapshot, "算了，先不用", intent="cancel")

    assert result.applied == []
    assert result.state.pending is None
    assert result.pending_changed is True
    assert result.state.travel_state.get("dest") == "成都"
    assert result.route_resume is False


def test_reducer_rejects_a_stale_expected_version_without_writes():
    snapshot = SemanticState(travel_state=_state(origin="成都"), state_version=4)
    plan = SemanticTurnPlan(intent="change_state", patches=[StatePatch(
        target="travel_state",
        field="origin",
        operation="replace",
        value="杭州",
        explicit=True,
        evidence=Evidence(quote="改成杭州"),
    )], confidence=0.95)
    boundary = BoundaryValidator().validate(
        plan,
        BoundaryContext(
            message="改成杭州", today=TODAY,
            travel_state=snapshot.travel_state,
            owner_user_id="u", topic_user_id="u",
        ),
    )
    stale = StateReducer().reduce(
        snapshot, plan, boundary, today=TODAY, expected_version=3,
    )
    assert stale.version_conflict is True
    assert stale.applied == []
    assert stale.state.travel_state.get("origin") == "成都"


def test_reducer_retry_leg_action_refreshes_only_the_pending_leg():
    draft = RouteDraft(
        origin="成都",
        destinations=["北京"],
        days_total=2,
        start_date=date(2027, 1, 1),
        preferences="经典",
        days_per_city=[2],
        pending="leg",
        pending_leg="成都-北京-2027-01-01",
        pending_legs=["成都-北京-2027-01-01"],
    )
    snapshot = SemanticState(route_draft=draft)
    result = _reduce(
        snapshot,
        "稍后重试",
        _patch(
            "route_draft", "leg_action", {"action": "retry"}, "稍后重试",
        ),
    )

    assert result.changed
    assert result.state.route_draft.pending is None
    assert result.state.route_draft.pending_leg is None
    assert result.route_refresh_keys == [
        ["flight", "成都", "北京", "2027-01-01"],
    ]
    assert result.state.route_draft.leg_overrides is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (
            {"action": "train"},
            {"成都-北京-2027-01-01": {"mode": "train"}},
        ),
        (
            {"action": "skip"},
            {"成都-北京-2027-01-01": {"mode": "skip"}},
        ),
        (
            {"action": "user_price", "price_cny": 800},
            {"成都-北京-2027-01-01": {"mode": "user", "price_cny": 800}},
        ),
    ],
)
def test_reducer_applies_typed_pending_leg_choices(value, expected):
    draft = RouteDraft(
        origin="成都",
        destinations=["北京"],
        days_total=2,
        start_date=date(2027, 1, 1),
        preferences="经典",
        days_per_city=[2],
        pending="leg",
        pending_leg="成都-北京-2027-01-01",
        pending_legs=["成都-北京-2027-01-01"],
    )
    result = _reduce(
        SemanticState(route_draft=draft),
        "按这个选项处理",
        _patch(
            "route_draft", "leg_action", value, "按这个选项处理",
        ),
    )
    assert result.state.route_draft.pending is None
    assert result.state.route_draft.leg_overrides == expected


def test_route_date_range_patches_derive_total_days_and_next_question():
    draft = RouteDraft(
        origin="北京",
        destinations=["成都"],
        preferences="经典",
        pending="date_range",
    )
    snapshot = SemanticState(
        route_draft=draft,
        pending={
            "field": "route_date_range",
            "slot": "route_date_range",
            "question": "哪天出发、哪天返程？",
        },
    )
    result = _reduce(
        snapshot,
        "1月10日出发，1月15日返程",
        _patch("route_draft", "start_date", "2027-01-10", "1月10日出发"),
        _patch("route_draft", "end_date", "2027-01-15", "1月15日返程"),
    )

    assert result.changed
    assert result.state.route_draft.days_total == 6
    assert result.state.route_draft.end_date == date(2027, 1, 15)
    assert result.question is not None
    assert result.question.field == "route_days_per_city"
    assert result.state.pending["field"] == "route_days_per_city"
    assert any(
        audit.operation == "derive" and audit.field == "days_total"
        for audit in result.applied
    )


def test_route_end_date_answer_derives_total_days():
    draft = RouteDraft(
        origin="北京",
        destinations=["成都"],
        start_date=date(2027, 1, 10),
        preferences="经典",
        pending="end_date",
    )
    snapshot = SemanticState(
        route_draft=draft,
        pending={
            "field": "route_end_date",
            "slot": "route_end_date",
            "question": "哪天返程？",
        },
    )
    result = _reduce(
        snapshot,
        "1月15日返程",
        _patch("route_draft", "end_date", "2027-01-15", "1月15日返程"),
    )

    assert result.state.route_draft.days_total == 6
    assert result.state.route_draft.end_date == date(2027, 1, 15)
    assert result.question is not None
    assert result.question.field == "route_days_per_city"


def test_travel_date_range_patches_derive_days_once():
    result = _reduce(
        SemanticState(),
        "1月10日出发，1月15日返程",
        _patch("travel_state", "start_date", "2027-01-10", "1月10日出发"),
        _patch("travel_state", "end_date", "2027-01-15", "1月15日返程"),
    )

    assert result.state.travel_state.get("days") == 6
    assert result.state.travel_state.get("start_date") == "2027-01-10"
    assert result.state.travel_state.get("end_date") == "2027-01-15"


def test_travel_end_date_without_start_clears_stale_days_for_later_range():
    snapshot = SemanticState(travel_state=_state(days=5))

    end_only = _reduce(
        snapshot,
        "1月6日返程",
        _patch("travel_state", "end_date", "2027-01-06", "1月6日返程"),
    )
    assert end_only.state.travel_state.get("start_date") is None
    assert end_only.state.travel_state.get("end_date") == "2027-01-06"
    assert end_only.state.travel_state.get("days") is None

    with_start = _reduce(
        end_only.state,
        "1月1日出发",
        _patch("travel_state", "start_date", "2027-01-01", "1月1日出发"),
    )
    assert with_start.state.travel_state.get("start_date") == "2027-01-01"
    assert with_start.state.travel_state.get("end_date") == "2027-01-06"
    assert with_start.state.travel_state.get("days") == 6
    assert any(
        audit.target == "travel_state"
        and audit.field == "days"
        and audit.operation == "derive"
        and audit.before is None
        and audit.after == 6
        for audit in with_start.applied
    )


def test_travel_end_date_keeps_explicit_days_from_same_turn():
    snapshot = SemanticState(travel_state=_state(days=5))
    result = _reduce(
        snapshot,
        "1月6日返程，玩4天",
        _patch("travel_state", "end_date", "2027-01-06", "1月6日返程"),
        _patch("travel_state", "days", 4, "玩4天"),
    )

    assert result.state.travel_state.get("end_date") == "2027-01-06"
    assert result.state.travel_state.get("days") == 4


def test_travel_date_range_clears_and_syncs_day_bounds():
    snapshot = SemanticState(
        travel_state=_state(days=5, days_min=5, days_max=5),
    )
    end_only = _reduce(
        snapshot,
        "1月6日返程",
        _patch("travel_state", "end_date", "2027-01-06", "1月6日返程"),
    )
    middle = end_only.state.travel_state
    assert middle.get("days") is None
    assert middle.get("days_min") is None
    assert middle.get("days_max") is None
    assert day_max_value(middle) is None

    with_start = _reduce(
        end_only.state,
        "1月1日出发",
        _patch("travel_state", "start_date", "2027-01-01", "1月1日出发"),
    )
    final = with_start.state.travel_state
    assert final.get("days") == 6
    assert final.get("days_min") == 6
    assert final.get("days_max") == 6
    assert day_max_value(final) == 6


def test_route_end_date_patch_does_not_clear_single_city_travel_days():
    travel = _state(end_date="2027-01-06", days=5)
    draft = RouteDraft(
        origin="北京",
        destinations=["成都"],
        days_total=5,
        start_date=date(2027, 1, 1),
        preferences="经典",
    )
    snapshot = SemanticState(travel_state=travel, route_draft=draft)
    travel_days_before = travel.days.model_dump()
    result = _reduce(
        snapshot,
        "路线改成1月8日返程",
        _patch("route_draft", "end_date", "2027-01-08", "1月8日返程"),
    )

    assert result.state.travel_state.get("start_date") is None
    assert result.state.travel_state.get("end_date") == "2027-01-06"
    assert result.state.travel_state.get("days") == 5
    assert result.state.travel_state.days.model_dump() == travel_days_before
    assert result.rejected == []
    assert not any(
        audit.target == "travel_state"
        for audit in [*result.applied, *result.rejected]
    )
    assert result.state.route_draft.start_date == date(2027, 1, 1)
    assert result.state.route_draft.end_date == date(2027, 1, 8)
    assert result.state.route_draft.days_total == 8
    assert any(
        audit.target == "route_draft"
        and audit.field == "days_total"
        and audit.operation == "derive"
        and audit.before == 5
        and audit.after == 8
        for audit in result.applied
    )


def test_route_start_date_change_keeps_duration_and_recomputes_end():
    draft = RouteDraft(
        origin="成都",
        destinations=["北京"],
        days_total=5,
        start_date=date(2027, 1, 1),
        preferences="经典",
    )
    assert draft.end_date == date(2027, 1, 5)
    result = _reduce(
        SemanticState(route_draft=draft),
        "2月1日出发",
        _patch("route_draft", "start_date", "2027-02-01", "2月1日出发"),
    )

    assert result.state.route_draft.days_total == 5
    assert result.state.route_draft.start_date == date(2027, 2, 1)
    assert result.state.route_draft.end_date == date(2027, 2, 5)


def test_explicit_route_end_date_replaces_existing_duration():
    draft = RouteDraft(
        origin="成都",
        destinations=["北京"],
        days_total=5,
        start_date=date(2027, 1, 1),
        end_date=date(2027, 1, 5),
        preferences="经典",
    )
    result = _reduce(
        SemanticState(route_draft=draft),
        "1月15日返程",
        _patch("route_draft", "end_date", "2027-01-15", "1月15日返程"),
    )

    assert result.changed
    assert result.state.route_draft.start_date == date(2027, 1, 1)
    assert result.state.route_draft.end_date == date(2027, 1, 15)
    assert result.state.route_draft.days_total == 15
    end_audit = next(
        audit for audit in result.applied
        if audit.target == "route_draft" and audit.field == "end_date"
    )
    assert end_audit.after == "2027-01-15"
    assert any(
        audit.target == "route_draft"
        and audit.field == "days_total"
        and audit.operation == "derive"
        and audit.before == 5
        and audit.after == 15
        for audit in result.applied
    )


def test_route_end_date_without_start_survives_later_start_date():
    draft = RouteDraft(
        origin="成都",
        destinations=["北京"],
        days_total=5,
        preferences="经典",
    )
    snapshot = SemanticState(route_draft=draft)

    end_only = _reduce(
        snapshot,
        "1月15日返程",
        _patch("route_draft", "end_date", "2027-01-15", "1月15日返程"),
    )
    assert end_only.state.route_draft.start_date is None
    assert end_only.state.route_draft.end_date == date(2027, 1, 15)
    assert end_only.state.route_draft.days_total is None

    with_start = _reduce(
        end_only.state,
        "1月10日出发",
        _patch("route_draft", "start_date", "2027-01-10", "1月10日出发"),
    )
    assert with_start.state.route_draft.start_date == date(2027, 1, 10)
    assert with_start.state.route_draft.end_date == date(2027, 1, 15)
    assert with_start.state.route_draft.days_total == 6
    assert any(
        audit.target == "route_draft"
        and audit.field == "days_total"
        and audit.operation == "derive"
        and audit.before is None
        and audit.after == 6
        for audit in with_start.applied
    )


def test_explicit_route_date_range_replaces_existing_duration():
    draft = RouteDraft(
        origin="成都",
        destinations=["北京"],
        days_total=5,
        start_date=date(2027, 1, 1),
        end_date=date(2027, 1, 5),
        preferences="经典",
    )
    result = _reduce(
        SemanticState(route_draft=draft),
        "1月10日出发，1月15日返程",
        _patch("route_draft", "start_date", "2027-01-10", "1月10日出发"),
        _patch("route_draft", "end_date", "2027-01-15", "1月15日返程"),
    )

    assert result.changed
    assert result.state.route_draft.start_date == date(2027, 1, 10)
    assert result.state.route_draft.end_date == date(2027, 1, 15)
    assert result.state.route_draft.days_total == 6
    end_audit = next(
        audit for audit in result.applied
        if audit.target == "route_draft" and audit.field == "end_date"
    )
    assert end_audit.after == "2027-01-15"
    assert any(
        audit.target == "route_draft"
        and audit.field == "days_total"
        and audit.operation == "derive"
        and audit.before == 5
        and audit.after == 6
        for audit in result.applied
    )


def test_single_city_preferences_only_write_route_draft():
    snapshot = SemanticState(route_draft=RouteDraft(
        origin="北京",
        destinations=["成都"],
        days_total=4,
        start_date=date(2027, 1, 1),
        preferences="经典",
        days_per_city=[4],
    ))

    wrong_target = _reduce(
        snapshot,
        "更喜欢轻松慢游",
        _patch(
            "travel_state", "preferences", "轻松慢游", "更喜欢轻松慢游",
            operation="replace", explicit=True,
        ),
    )
    assert wrong_target.applied == []
    assert wrong_target.rejected[0].reason == "unsupported_field"
    assert wrong_target.state.route_draft.preferences == "经典"

    route_target = _reduce(
        snapshot,
        "改成轻松慢游",
        _patch(
            "route_draft", "preferences", "轻松慢游", "改成轻松慢游",
            operation="replace", explicit=True,
        ),
    )
    assert route_target.changed
    assert route_target.state.route_draft.preferences == "轻松慢游"
    assert any(
        audit.target == "route_draft"
        and audit.field == "preferences"
        and audit.after == "轻松慢游"
        for audit in route_target.applied
    )


def test_single_city_preferences_without_route_draft_stay_in_travel_interests():
    snapshot = SemanticState(travel_state=_state(
        origin="北京",
        dest="成都",
        start_date="2027-01-01",
        days=4,
    ))

    result = _reduce(
        snapshot,
        "想轻松一点，喜欢博物馆",
        _patch(
            "route_draft",
            "preferences",
            "轻松慢游、博物馆",
            "想轻松一点，喜欢博物馆",
        ),
    )

    assert result.state.route_draft is None
    assert result.state.travel_state.get("origin") == "北京"
    assert (
        result.state.travel_state.get("interests")
        == "轻松慢游、博物馆"
    )
    assert result.route_resume is False
    assert result.question is None
    assert result.pending_changed is False
    assert any(
        audit.target == "travel_state"
        and audit.field == "interests"
        and audit.after == "轻松慢游、博物馆"
        and audit.accepted
        for audit in result.applied
    )


def test_route_destination_change_clears_stale_daily_allocation():
    draft = RouteDraft(
        origin="北京",
        destinations=["成都", "杭州"],
        days_total=5,
        start_date=date(2027, 1, 1),
        preferences="经典",
        days_per_city=[2, 3],
    )
    result = _reduce(
        SemanticState(route_draft=draft),
        "只去成都",
        _patch("route_draft", "destinations", ["成都"], "只去成都"),
    )

    assert result.state.route_draft.destinations == ["成都"]
    assert result.state.route_draft.days_per_city is None
    assert result.question is not None
    assert result.question.field == "route_days_per_city"


def test_unrelated_preference_edit_preserves_pending_leg_prompt():
    draft = RouteDraft(
        origin="成都",
        destinations=["北京"],
        days_total=2,
        start_date=date(2027, 1, 1),
        preferences="经典",
        days_per_city=[2],
        pending="leg",
        pending_leg="成都-北京-2027-01-01",
        pending_legs=["成都-北京-2027-01-01"],
    )
    pending = {
        "topic_id": "topic-1",
        "slot": "route_leg",
        "field": "route_leg",
        "question": "要重试还是改用火车？",
    }
    result = _reduce(
        SemanticState(route_draft=draft, pending=pending),
        "换成轻松慢游",
        _patch(
            "route_draft", "preferences", "轻松慢游", "换成轻松慢游",
            operation="replace", explicit=True,
        ),
    )

    assert result.state.route_draft.pending == "leg"
    assert result.state.route_draft.pending_leg == "成都-北京-2027-01-01"
    assert result.state.pending == pending
    assert result.pending_changed is False
    assert result.question is None
