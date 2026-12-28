"""Travel tool arguments are checked before a plugin or planner can execute."""

from __future__ import annotations

from datetime import date

import pytest

from src.agent.semantic.tools import validate_delegate_constraints, validate_tool_call
from src.agent.travel_state import AgentTravelState
from src.state.travel_state import FieldStatus, FieldValue

TODAY = date(2026, 12, 27)


def _state(**values):
    state = AgentTravelState()
    for name, value in values.items():
        setattr(state, name, FieldValue(
            value=value,
            status=FieldStatus.USER_PROVIDED,
        ))
    return state


def test_transport_rejects_missing_flight_date_and_city():
    issue = validate_tool_call(
        "flight_hotel_mock__search_flights",
        {"origin": "北京", "dest": "成都"},
        state=_state(origin="北京", dest="成都"),
        user_text="查北京到成都的航班",
        today=TODAY,
    )
    assert issue is not None
    assert issue.code == "missing_required_argument"
    assert issue.field == "start_date"
    assert issue.input_type == "date"

    city = validate_tool_call(
        "tianyi_travel__check_flight",
        {"ori_cityname": "北京", "des_cityname": "成都", "date": "2027-01-10"},
        state=_state(origin="北京", start_date="2027-01-10"),
        user_text="1月10日查航班",
        today=TODAY,
    )
    assert city is not None
    assert city.code == "ungrounded_city"
    assert city.field == "dest"


def test_transport_rejects_model_invented_date_not_in_state_or_message():
    issue = validate_tool_call(
        "tianyi_travel__check_flight",
        {
            "ori_cityname": "北京",
            "des_cityname": "成都",
            "date": "2027-02-01",
        },
        state=_state(origin="北京", dest="成都", start_date="2027-01-10"),
        user_text="查北京到成都的航班",
        today=TODAY,
    )
    assert issue is not None
    assert issue.code == "ungrounded_date"


def test_transport_accepts_only_user_or_reduced_state_values():
    issue = validate_tool_call(
        "tianyi_travel__check_flight",
        {
            "ori_cityname": "北京",
            "des_cityname": "成都",
            "date": "2027-01-10",
        },
        state=_state(origin="北京", dest="成都", start_date="2027-01-10"),
        user_text="1月10日出发去成都",
        today=TODAY,
    )
    assert issue is None


def test_hotel_boundary_requires_both_dates_and_ordered_stay():
    missing = validate_tool_call(
        "tianyi_travel__check_hotel",
        {"cityname": "成都", "datein": "2027-01-10"},
        state=_state(dest="成都", start_date="2027-01-10"),
        user_text="住成都",
        today=TODAY,
    )
    assert missing is not None
    assert missing.code == "missing_required_argument"
    assert missing.field == "end_date"

    backwards = validate_tool_call(
        "tianyi_travel__check_hotel",
        {
            "cityname": "成都",
            "datein": "2027-01-10",
            "dateout": "2027-01-09",
        },
        state=_state(dest="成都", start_date="2027-01-10"),
        user_text="住成都",
        today=TODAY,
    )
    assert backwards is not None
    assert backwards.code == "date_order"


def test_transport_rejects_dates_outside_the_supported_window():
    issue = validate_tool_call(
        "tianyi_travel__check_weather",
        {"city": "成都", "date": "2027-12-28"},
        state=_state(dest="成都"),
        user_text="2027-12-28 成都天气",
        today=TODAY,
    )
    assert issue is not None
    assert issue.code == "date_out_of_range"


def test_planner_constraints_cannot_contradict_reduced_state():
    issue = validate_delegate_constraints(
        "delegate_route_planner",
        {"constraints": {"start_date": "2027-01-11", "days_total": 5}},
        state=_state(origin="北京", dest="成都"),
        route_draft={"start_date": "2027-01-10", "days_total": 5},
        user_text="1月10日出发玩5天",
        today=TODAY,
    )
    assert issue is not None
    assert issue.code == "argument_conflict"
    assert issue.field == "start_date"


def test_planner_constraints_cannot_fill_an_unconfirmed_missing_value():
    issue = validate_delegate_constraints(
        "delegate_route_planner",
        {"constraints": {"start_date": "2027-02-01", "days_total": 5}},
        state=_state(origin="北京", dest="成都"),
        route_draft={"days_total": 5},
        user_text="去成都玩5天",
        today=TODAY,
    )
    assert issue is not None
    assert issue.code in {"ungrounded_argument", "missing_required_argument"}


def test_planner_constraints_accept_confirmed_aliases_and_derived_end_date():
    issue = validate_delegate_constraints(
        "delegate_trip_planner",
        {
            "request": "按已确认信息生成广州 4 天逐日行程",
            "constraints": {
                "city": "广州",
                "dest": "广州",
                "origin": "成都",
                "days": 4,
                "days_total": 4,
                "start_date": "2027-01-10",
                "end_date": "2027-01-13",
                "travelers": 1,
                "preferences": ["不吃辣"],
                "return_to_origin": True,
            },
        },
        state=_state(
            origin="成都",
            dest="广州",
            start_date="2027-01-10",
            days=4,
        ),
        route_draft=None,
        user_text="成都出发，2027-01-10 出发，4 天行程，1 人出行，不吃辣",
        today=TODAY,
    )
    assert issue is None


@pytest.mark.parametrize(
    ("field", "value", "expected_code"),
    [
        ("end_date", "2027-01-14", "argument_conflict"),
        ("preferences", ["海鲜"], "ungrounded_argument"),
    ],
)
def test_planner_constraints_still_reject_unconfirmed_values(
    field, value, expected_code,
):
    issue = validate_delegate_constraints(
        "delegate_trip_planner",
        {"constraints": {field: value}},
        state=_state(
            origin="成都",
            dest="广州",
            start_date="2027-01-10",
            days=4,
        ),
        route_draft=None,
        user_text="成都出发，2027-01-10 出发，4 天行程，1 人出行，不吃辣",
        today=TODAY,
    )
    assert issue is not None
    assert issue.code == expected_code
    assert issue.field == field


def test_planner_request_text_is_not_evidence_for_an_unconfirmed_preference():
    issue = validate_delegate_constraints(
        "delegate_trip_planner",
        {
            "request": "按适中节奏安排，不吃辣",
            "constraints": {"preferences": ["不吃辣"]},
        },
        state=_state(
            origin="成都",
            dest="广州",
            start_date="2027-01-10",
            days=4,
        ),
        route_draft=None,
        user_text="成都出发，2027-01-10 出发，4 天行程",
        today=TODAY,
    )
    assert issue is not None
    assert issue.code == "ungrounded_argument"
    assert issue.field == "preferences"


@pytest.mark.parametrize(
    "confirmed",
    ["轻松慢游", ["轻松慢游", "博物馆"]],
)
def test_planner_constraints_accept_equal_confirmed_travel_interests(confirmed):
    proposed = [confirmed] if isinstance(confirmed, str) else confirmed
    issue = validate_delegate_constraints(
        "delegate_trip_planner",
        {"constraints": {"preferences": proposed}},
        state=_state(
            origin="成都",
            dest="广州",
            interests=confirmed,
        ),
        route_draft=None,
        user_text="想轻松一点",
        today=TODAY,
    )
    assert issue is None


def test_planner_constraints_reject_preference_not_matching_confirmed_interests():
    issue = validate_delegate_constraints(
        "delegate_trip_planner",
        {"constraints": {"preferences": ["海边度假"]}},
        state=_state(
            origin="成都",
            dest="广州",
            interests="轻松慢游",
        ),
        route_draft=None,
        user_text="想轻松一点",
        today=TODAY,
    )
    assert issue is not None
    assert issue.code == "argument_conflict"
    assert issue.field == "preferences"


@pytest.mark.parametrize(
    ("days", "end_date"),
    [
        (0, "2027-01-10"),
        (31, "2027-02-09"),
        ("4", "2027-01-13"),
    ],
)
def test_planner_constraints_do_not_derive_end_date_from_invalid_days(
    days, end_date,
):
    issue = validate_delegate_constraints(
        "delegate_trip_planner",
        {"constraints": {"end_date": end_date}},
        state=_state(start_date="2027-01-10", days=days),
        route_draft=None,
        user_text="成都出发，1 月 10 日走",
        today=TODAY,
    )
    assert issue is not None
    assert issue.code == "ungrounded_argument"
    assert issue.field == "end_date"


@pytest.mark.parametrize("tool", ["artifact_get", "memory_propose", "load_skill"])
def test_non_transport_builtin_calls_do_not_get_travel_defaults(tool):
    assert validate_tool_call(
        tool,
        {"id": "a", "category": "preference", "evidence": "轻松", "name": "x"},
        state=_state(origin="北京"),
        user_text="轻松",
        today=TODAY,
    ) is None
