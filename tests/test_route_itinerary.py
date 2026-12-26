"""Multi-city itinerary merge: pure planning, merge, and host execution tests."""

from __future__ import annotations

import asyncio
import copy
import json
import time
from datetime import date
from typing import Any

import pytest

from src.agent.loop import AgentConfig, AgentRunner
from src.agent.route_itinerary import (
    HotelStay,
    RouteItineraryPlan,
    city_params,
    city_request,
    compose_final_itinerary,
    hotel_stays,
    is_multi_city_request,
    itinerary_anchor_keywords,
    itinerary_hotel_stays,
    merge_itineraries,
    resolve_plan,
)
from src.agent.subagents import DELEGATE_SPECS
from src.llm import ToolCall
from src.models import DayPlan, Itinerary, ParamResult, PlanItem
from src.agent.planner import PlannerResult
from src.plugin_host.outcome import Artifact, ToolOutcome, ToolStatus
from types import SimpleNamespace
from src.progress import get_progress, init_progress
from src.agent.transcript import TurnRecorder
from tests.agent_fakes import ScriptedLLM, call
from tests.test_agent_host import FakeHost

TODAY = date(2026, 12, 21)

FULL_CONSTRAINTS: dict[str, Any] = {
    "origin": "成都",
    "destinations": ["广州", "上海", "北京"],
    "order": ["广州", "上海", "北京"],
    "start_date": "2026-12-22",
    "end_date": "2026-12-31",
    "days_total": 10,
    "days_per_city": {"广州": 3, "上海": 2, "北京": 5},
    "preferences": "走走吃吃",
    "travelers": 1,
    "return_to_origin": True,
}

ROUTE_DRAFT: dict[str, Any] = {
    "origin": "成都",
    "destinations": ["北京", "上海", "广州"],
    "days_total": 10,
    "start_date": "2026-12-22",
    "end_date": "2026-12-31",
    "preferences": "走走吃吃",
    "days_per_city": [5, 2, 3],
    "order": None,
    "return_to_origin": True,
    "travelers": 1,
}


def _plan(constraints: dict[str, Any] | None = None, draft: Any = None):
    return resolve_plan(constraints or FULL_CONSTRAINTS, draft, TODAY)


@pytest.mark.parametrize(
    "constraints, expected",
    [
        (FULL_CONSTRAINTS, True),
        ({
            "city": "上海",
            "start_date": "2026-12-25",
            "end_date": "2026-12-26",
            "days": 2,
            "route_order": ["广州", "上海", "北京"],
        }, True),
        ({"destinations": ["广州", "上海"], "days": 5}, True),
        ({"days_per_city": {"广州": 3, "上海": 2}}, True),
        ({"dest": "东京", "days": 4}, False),
        ({"order": ["广州"]}, False),
        ({"order": [], "destinations": ["广州"]}, False),
        ({}, False),
        ("bad", False),
    ],
)
def test_is_multi_city_request_detects_all_three_call_shapes(constraints, expected):
    assert is_multi_city_request(constraints) is expected


def test_resolve_plan_full_constraints_and_segments():
    plan, errors = _plan()

    assert errors == []
    assert isinstance(plan, RouteItineraryPlan)
    assert plan.order == ["广州", "上海", "北京"]
    assert plan.days_per_city == {"广州": 3, "上海": 2, "北京": 5}
    assert plan.total_days == 10
    assert plan.start_date == date(2026, 12, 22)
    assert plan.end_date == date(2026, 12, 31)
    assert plan.origin == "成都"
    assert plan.preferences == "走走吃吃"
    assert plan.travelers == 1
    assert plan.return_to_origin is True

    segments = plan.segments()
    assert [(s.city, s.days, s.start_date, s.end_date, s.start_index, s.end_index) for s in segments] == [
        ("广州", 3, date(2026, 12, 22), date(2026, 12, 24), 0, 2),
        ("上海", 2, date(2026, 12, 25), date(2026, 12, 26), 3, 4),
        ("北京", 5, date(2026, 12, 27), date(2026, 12, 31), 5, 9),
    ]


def test_resolve_plan_order_only_with_route_draft_reorders_days():
    plan, errors = resolve_plan(
        {"order": ["广州", "上海", "北京"]}, ROUTE_DRAFT, TODAY,
    )

    assert errors == []
    assert plan is not None
    assert plan.order == ["广州", "上海", "北京"]
    assert plan.days_per_city == {"广州": 3, "上海": 2, "北京": 5}
    assert plan.total_days == 10
    assert plan.origin == "成都"
    assert plan.preferences == "走走吃吃"
    assert plan.start_date == date(2026, 12, 22)
    assert plan.end_date == date(2026, 12, 31)


def test_resolve_plan_route_order_single_city_shape_uses_draft_days():
    constraints = {
        "city": "上海",
        "days": 2,
        "route_order": ["广州", "上海", "北京"],
        "travelers": 1,
    }
    draft = {key: ROUTE_DRAFT[key] for key in (
        "origin", "destinations", "days_per_city", "start_date", "end_date",
        "days_total", "preferences",
    )}

    plan, errors = resolve_plan(constraints, draft, TODAY)

    assert errors == []
    assert plan is not None
    assert plan.order == ["广州", "上海", "北京"]
    assert plan.days_per_city == {"北京": 5, "上海": 2, "广州": 3}
    assert plan.total_days == 10
    assert [s.days for s in plan.segments()] == [3, 2, 5]


def test_resolve_plan_normalizes_city_names_and_derives_end_date():
    constraints = copy.deepcopy(FULL_CONSTRAINTS)
    constraints["order"] = [" 广州市 ", "上海市", "北京"]
    constraints["destinations"] = ["广州市", "上海市", "北京市"]
    constraints["days_per_city"] = {"广州市": 3, "上海市": 2, "北京市": 5}
    constraints.pop("end_date")
    constraints.pop("days_total")

    plan, errors = resolve_plan(constraints, None, TODAY)

    assert errors == []
    assert plan is not None
    assert plan.order == ["广州", "上海", "北京"]
    assert plan.start_date == date(2026, 12, 22)
    assert plan.end_date == date(2026, 12, 31)
    assert plan.total_days == 10


def test_resolve_plan_independent_call_missing_days_and_dates_lists_errors():
    plan, errors = resolve_plan(
        {"order": ["广州", "上海"]}, None, TODAY,
    )
    assert plan is None
    assert any("缺少每城天数" in error for error in errors)
    assert any("缺少出发日期" in error for error in errors)
    assert any("缺少返程日期或总天数" in error for error in errors)

    plan, errors = resolve_plan(
        {
            "order": ["广州", "上海"],
            "days_per_city": {"广州": 3, "上海": 2},
            "end_date": "2026-12-26",
        },
        None,
        TODAY,
    )
    assert plan is None
    assert any("缺少出发日期" in error for error in errors)


@pytest.mark.parametrize(
    "overrides, expected_fragment",
    [
        ({"order": ["广州"]}, "至少需要 2 个"),
        ({"order": ["广州", "上海", "北京", "深圳"]}, "最多支持 3 个"),
        ({"order": ["广州", "上海", "广州"]}, "重复城市"),
        ({"order": ["广州", "上海", "深圳"]}, "未确认的城市：深圳"),
        ({"order": ["广州", "上海"]}, "缺少已确认的城市：北京"),
        ({"days_per_city": {"广州": 0, "上海": 2, "北京": 5}}, "每城天数必须是正整数"),
        ({"days_per_city": {"广州": -1, "上海": 2, "北京": 5}}, "每城天数必须是正整数"),
        ({"days_per_city": {"广州": True, "上海": 2, "北京": 5}}, "每城天数必须是正整数"),
        ({"days_per_city": {"广州": "3", "上海": 2, "北京": 5}}, "每城天数必须是正整数"),
        ({"days_per_city": "3,3,4"}, "每城天数必须是正整数"),
        ({"days_per_city": {"广州": 3, "上海": 2}}, "每城天数缺少城市：北京"),
        ({"days_per_city": {"广州": 3, "上海": 2, "北京": 5, "深圳": 1}}, "每城天数包含路线外城市：深圳"),
        ({"days_per_city": {"广州": 3, "上海": 2, "北京": 4}}, "合计为 9 天，与总天数 10 天不一致"),
        ({"end_date": "2026-12-30"}, "总天数与日期不一致"),
        ({"days_total": 9}, "总天数与日期不一致"),
        (
            {
                "end_date": "2027-02-01",
                "days_total": None,
                "days_per_city": {"广州": 20, "上海": 10, "北京": 12},
            },
            "总天数必须在 1–30 天之间",
        ),
        ({"start_date": "2026-12-20", "end_date": "2026-12-29"}, "出发日期不能早于今天"),
        ({"travelers": 0}, "同行人数"),
        ({"travelers": 10}, "同行人数"),
        ({"travelers": True}, "同行人数"),
        ({"travelers": "2"}, "同行人数"),
        ({"return_to_origin": "yes"}, "return_to_origin"),
    ],
)
def test_resolve_plan_error_matrix(overrides, expected_fragment):
    constraints = copy.deepcopy(FULL_CONSTRAINTS)
    if overrides.get("days_total") is None and "days_total" in overrides:
        constraints.pop("days_total", None)
    for key, value in overrides.items():
        if key == "days_total" and value is None:
            continue
        constraints[key] = value
    if overrides.get("order") in (
        ["广州", "上海", "深圳"], ["广州", "上海"],
    ):
        constraints["days_per_city"] = {"广州": 3, "上海": 2}

    draft = None
    if overrides.get("order") in (
        ["广州", "上海", "深圳"], ["广州", "上海"],
    ):
        draft = ROUTE_DRAFT
    plan, errors = resolve_plan(constraints, draft, TODAY)

    assert plan is None
    assert any(expected_fragment in error for error in errors), errors


def test_resolve_plan_cross_checks_draft_days_and_dates_with_both_values():
    constraints = copy.deepcopy(FULL_CONSTRAINTS)
    constraints["days_per_city"] = {"广州": 3, "上海": 3, "北京": 4}
    plan, errors = resolve_plan(constraints, ROUTE_DRAFT, TODAY)
    assert plan is None
    assert any("上海 模型 3 天 / 草稿 2 天" in error for error in errors)
    assert any("北京 模型 4 天 / 草稿 5 天" in error for error in errors)

    constraints = copy.deepcopy(FULL_CONSTRAINTS)
    constraints["start_date"] = "2026-12-23"
    constraints["end_date"] = "2027-01-01"
    plan, errors = resolve_plan(constraints, ROUTE_DRAFT, TODAY)
    assert plan is None
    assert any(
        "出发日期与已确认路线不一致：模型 2026-12-23 / 草稿 2026-12-22" in error
        for error in errors
    )
    assert any(
        "返程日期与已确认路线不一致：模型 2027-01-01 / 草稿 2026-12-31" in error
        for error in errors
    )

    constraints = copy.deepcopy(FULL_CONSTRAINTS)
    constraints.pop("days_total")
    constraints["days_total"] = 9
    plan, errors = resolve_plan(constraints, ROUTE_DRAFT, TODAY)
    assert plan is None
    assert any(
        "总天数与已确认路线不一致：模型 9 天 / 草稿 10 天" in error
        for error in errors
    )


def test_resolve_plan_rejects_non_object_constraints_and_bad_draft():
    plan, errors = resolve_plan("bad", None, TODAY)
    assert plan is None
    assert errors == ["多城行程的 constraints 必须是对象"]

    plan, errors = resolve_plan(FULL_CONSTRAINTS, "not-a-draft", TODAY)
    assert plan is None
    assert any("路线草稿结构非法" in error for error in errors)


def test_city_request_and_params_contain_required_context_without_prices():
    plan, _ = _plan()
    segment = plan.segments()[0]

    request = city_request(plan, segment)
    assert request == (
        "为「广州」安排 3 天逐日行程（本趟共 10 天，第 1–3 天，"
        "2026-12-22 至 2026-12-24）。出发地：成都；同行：1 人；偏好：走走吃吃。"
    )
    assert "¥" not in request and "机票" not in request and "酒店" not in request
    assert city_params(plan, segment) == {
        "dest": "广州",
        "days": 3,
        "start_date": "2026-12-22",
        "interests": ["走走吃吃"],
        "origin": "成都",
    }


def _city_itinerary(city: str, days: int, *, cost: float = 100, status: str = "ok") -> Itinerary:
    return Itinerary(
        title=f"{city}行程",
        total_cost_estimate=cost,
        days=[
            DayPlan(
                day_index=index + 1,
                theme=f"{city}主题{index + 1}",
                date="1999-01-01",
                items=[PlanItem(
                    type="poi",
                    name=f"{city}景点{index + 1}",
                    source="test",
                )],
            )
            for index in range(days)
        ],
        status=status,
    )


def test_merge_itineraries_builds_one_continuous_ten_day_itinerary():
    plan, _ = _plan()
    guangzhou = _city_itinerary("广州", 3, cost=300)
    shanghai = _city_itinerary("上海", 2, cost=200, status="partial")
    beijing = _city_itinerary("北京", 5, cost=500)
    results = {"广州": guangzhou, "上海": shanghai, "北京": beijing}

    merged, errors = merge_itineraries(plan, results)

    assert errors == []
    assert merged is not None
    assert merged.title == "广州→上海→北京 · 10 天行程"
    assert merged.total_cost_estimate == 1000
    assert merged.status == "partial"
    assert len(merged.days) == 10
    assert [day.day_index for day in merged.days] == list(range(1, 11))
    assert [day.city for day in merged.days] == ["广州"] * 3 + ["上海"] * 2 + ["北京"] * 5
    assert [day.date for day in merged.days] == [
        f"2026-12-{day:02d}" for day in range(22, 32)
    ]
    assert merged.days[0].theme == "广州主题1"
    assert merged.days[3].theme == "上海主题1"
    assert merged.days[5].theme == "北京主题1"
    # Inputs are not mutated by the merge.
    assert guangzhou.days[0].day_index == 1
    assert guangzhou.days[0].city is None
    assert guangzhou.days[0].date == "1999-01-01"


def test_merge_itineraries_reports_missing_error_and_wrong_day_counts():
    plan, _ = _plan()

    merged, errors = merge_itineraries(plan, {
        "广州": _city_itinerary("广州", 2),
        "上海": _city_itinerary("上海", 2, status="error"),
    })
    assert merged is None
    assert any("广州：行程天数不符（预期 3 天，实际 2 天）" in error for error in errors)
    assert any("上海：行程生成失败" in error for error in errors)
    assert any("北京：缺少行程结果" in error for error in errors)

    merged, errors = merge_itineraries(plan, {
        "广州": _city_itinerary("广州", 4),
        "上海": _city_itinerary("上海", 2),
        "北京": _city_itinerary("北京", 5),
    })
    assert merged is None
    assert errors == ["广州：行程天数不符（预期 3 天，实际 4 天）"]


class SharedPlannerState:
    def __init__(self, *, delay: float = 0.0, behaviors: dict[str, str] | None = None):
        self.delay = delay
        self.behaviors = behaviors or {}
        self.calls: list[dict[str, Any]] = []
        self.factory_calls = 0
        self.active = 0
        self.peak = 0
        self.cancelled = 0


class FakeCityPlanner:
    def __init__(self, shared: SharedPlannerState):
        self.shared = shared

    async def run(self, query: str, **kwargs: Any) -> PlannerResult:
        params = kwargs.get("accumulated_params") or {}
        dest = str(params.get("dest") or "未知")
        self.shared.calls.append({
            "query": query,
            "params": copy.deepcopy(params),
            "request_id": kwargs.get("request_id"),
            "thread_id": kwargs.get("thread_id"),
            "skip_transport": kwargs.get("skip_transport"),
            "previous_itinerary": kwargs.get("previous_itinerary"),
            "travel_state": kwargs.get("travel_state"),
            "user_id": kwargs.get("user_id"),
            "session_id": kwargs.get("session_id"),
        })
        init_progress(kwargs["request_id"])
        self.shared.active += 1
        self.shared.peak = max(self.shared.peak, self.shared.active)
        try:
            if self.shared.delay:
                await asyncio.sleep(self.shared.delay)
        except asyncio.CancelledError:
            self.shared.cancelled += 1
            raise
        finally:
            self.shared.active -= 1

        behavior = self.shared.behaviors.get(dest, "ok")
        if behavior == "raise":
            raise RuntimeError(f"{dest} planner boom")
        if behavior == "incomplete":
            return PlannerResult(
                request_id=kwargs["request_id"],
                raw_query=query,
                param_result=ParamResult(
                    complete=False, reply="还需要补充出发日期",
                ),
            )
        if behavior == "error_status":
            return PlannerResult(
                request_id=kwargs["request_id"],
                raw_query=query,
                itinerary=_city_itinerary(dest, int(params.get("days") or 1), status="error"),
            )
        days = int(params.get("days") or 1)
        if behavior == "bad_days":
            days = max(0, days - 1)
        status = "partial" if behavior == "partial" else "ok"
        return PlannerResult(
            request_id=kwargs["request_id"],
            raw_query=query,
            itinerary=_city_itinerary(dest, days, cost=100 * days, status=status),
        )


def _factory(shared: SharedPlannerState):
    def factory(disable_thinking: bool = True) -> FakeCityPlanner:
        shared.factory_calls += 1
        return FakeCityPlanner(shared)

    return factory


def _context(**extra: Any) -> dict[str, Any]:
    return {
        "user_id": "u1",
        "conversation_id": "c1",
        "today": TODAY,
        **extra,
    }


def _main_call(
    constraints: dict[str, Any],
    *,
    request: str = "生成广州上海北京10天逐日行程",
    call_id: str = "plan-1",
):
    return call(
        "delegate_trip_planner",
        {"request": request, "constraints": constraints},
        call_id,
    )


@pytest.mark.asyncio
async def test_runner_multi_city_emits_one_card_and_main_sees_digest_with_cities():
    shared = SharedPlannerState(delay=0.02)
    main = ScriptedLLM([
        _main_call(FULL_CONSTRAINTS),
        "行程已生成。",
    ])
    runner = AgentRunner(
        main,
        FakeHost(),
        AgentConfig(max_steps=3),
        planner_factory=_factory(shared),
    )
    events = [
        item async for item in runner.run(
            [{"role": "system", "content": "s"}, {"role": "user", "content": "可以，生成行程"}],
            TurnRecorder(),
            context=_context(),
        )
    ]

    artifacts = [data for event, data in events if event == "artifact"]
    assert len(artifacts) == 1
    artifact = artifacts[0]
    assert artifact["renderer"] == "itinerary"
    assert artifact["title"] == "广州→上海→北京 · 10 天行程"
    assert artifact["provenance"] == {
        "plugin": "trip_planner",
        "tool": "route_plan",
        "demo": False,
        "fallback": False,
    }
    days = artifact["data"]["days"]
    assert len(days) == 10
    assert [day["city"] for day in days] == ["广州"] * 3 + ["上海"] * 2 + ["北京"] * 5
    assert [day["date"] for day in days] == [
        f"2026-12-{day:02d}" for day in range(22, 32)
    ]
    assert [day["day_index"] for day in days] == list(range(1, 11))

    result = next(
        data for event, data in events
        if event == "tool_result" and data.get("call_id") == "plan-1"
    )
    assert result["status"] == "OK"
    assert result["summary"] == "已生成10天多城行程（广州→上海→北京）"

    tool_message = next(
        message for message in main.calls[1]["messages"]
        if message.get("role") == "tool" and message.get("tool_call_id") == "plan-1"
    )
    report_text, digest = tool_message["content"].split("\n\n", 1)
    report = json.loads(report_text[len("[DELEGATE] "):])
    assert report["status"] == "OK"
    assert report["artifacts"] == [artifact["id"]]
    assert "广州→上海→北京 · 10 天行程" in digest
    for day_number, city_name, date_text in (
        (1, "广州", "2026-12-22"),
        (4, "上海", "2026-12-25"),
        (6, "北京", "2026-12-27"),
        (10, "北京", "2026-12-31"),
    ):
        assert f"第{day_number}天 {city_name}" in digest
        assert date_text in digest
    assert len(shared.calls) == 3


@pytest.mark.asyncio
async def test_multi_city_orchestrators_run_in_parallel_with_independent_contexts():
    shared = SharedPlannerState(delay=0.08)
    runner = AgentRunner(
        ScriptedLLM([]),
        FakeHost(),
        AgentConfig(),
        planner_factory=_factory(shared),
    )
    spec = DELEGATE_SPECS["trip_planner"]
    outcome, nested = await runner._run_trip_planner(
        spec,
        {"request": "生成整条路线", "constraints": copy.deepcopy(FULL_CONSTRAINTS)},
        _context(planner_thread_id="turnthread"),
        "plan-parallel",
        deadline=time.monotonic() + 3.0,
    )

    assert outcome.status is ToolStatus.OK
    assert outcome.artifact is not None
    assert outcome.extra["artifact_already_emitted"] is True
    assert outcome.error_code is None
    assert shared.factory_calls == 3
    assert shared.peak >= 2, "city planners should run concurrently"
    assert len(shared.calls) == 3

    by_city = {row["params"]["dest"]: row for row in shared.calls}
    assert set(by_city) == {"广州", "上海", "北京"}
    expected = {
        "广州": (3, "2026-12-22"),
        "上海": (2, "2026-12-25"),
        "北京": (5, "2026-12-27"),
    }
    for city, (days, start_date) in expected.items():
        row = by_city[city]
        assert row["params"] == {
            "dest": city,
            "days": days,
            "start_date": start_date,
            "interests": ["走走吃吃"],
            "origin": "成都",
        }
        assert row["skip_transport"] is True
        assert row["previous_itinerary"] is None
        assert row["travel_state"] is None
        assert row["user_id"] == "u1"
        assert row["session_id"] == "c1"
        assert city in row["query"]
        assert f"安排 {days} 天" in row["query"]
        assert start_date in row["query"]

    request_ids = {row["request_id"] for row in shared.calls}
    thread_ids = {row["thread_id"] for row in shared.calls}
    assert len(request_ids) == 3
    assert len(thread_ids) == 3
    assert all(rid.startswith("planner_") for rid in request_ids)
    assert thread_ids == {"turnthread_0", "turnthread_1", "turnthread_2"}

    artifacts = [data for event, data in nested if event == "artifact"]
    assert len(artifacts) == 1
    assert artifacts[0]["call_id"] == "plan-parallel"
    assert artifacts[0]["parent_call_id"] == "plan-parallel"

    progress = [data for event, data in nested if event == "progress"]
    assert len(progress) >= 2
    assert all(data["call_id"] == "plan-parallel" for data in progress)
    final_steps = progress[-1]["steps"]
    assert [step["name"] for step in final_steps] == ["广州", "上海", "北京"]
    assert [step["status"] for step in final_steps] == ["done", "done", "done"]
    # Success cleanup must not leave per-city progress entries behind.
    for rid in request_ids:
        assert get_progress(rid) is None


@pytest.mark.asyncio
async def test_multi_city_fills_from_confirmed_route_draft_when_only_order_given():
    shared = SharedPlannerState(delay=0.01)
    main = ScriptedLLM([
        _main_call({"order": ["广州", "上海", "北京"]}, request="按路线生成逐日行程"),
        "完成。",
    ])
    runner = AgentRunner(
        main,
        FakeHost(),
        AgentConfig(max_steps=3),
        planner_factory=_factory(shared),
    )
    events = [
        item async for item in runner.run(
            [{"role": "user", "content": "按这条路线生成行程"}],
            TurnRecorder(),
            context=_context(route_draft=copy.deepcopy(ROUTE_DRAFT)),
        )
    ]

    artifacts = [data for event, data in events if event == "artifact"]
    assert len(artifacts) == 1
    data = artifacts[0]["data"]
    assert artifacts[0]["title"] == "广州→上海→北京 · 10 天行程"
    assert len(data["days"]) == 10
    assert [day["city"] for day in data["days"]] == ["广州"] * 3 + ["上海"] * 2 + ["北京"] * 5
    assert data["days"][0]["date"] == "2026-12-22"
    assert data["days"][-1]["date"] == "2026-12-31"
    assert {row["params"]["dest"] for row in shared.calls} == {"广州", "上海", "北京"}


@pytest.mark.asyncio
async def test_route_order_single_city_shape_triggers_full_route_merge():
    shared = SharedPlannerState(delay=0.01)
    draft = {key: ROUTE_DRAFT[key] for key in (
        "origin", "destinations", "days_per_city", "start_date", "end_date",
        "days_total", "preferences",
    )}
    constraints = {
        "city": "上海",
        "days": 2,
        "route_order": ["广州", "上海", "北京"],
        "travelers": 1,
    }
    runner = AgentRunner(
        ScriptedLLM([]),
        FakeHost(),
        AgentConfig(),
        planner_factory=_factory(shared),
    )
    spec = DELEGATE_SPECS["trip_planner"]
    outcome, nested = await runner._run_trip_planner(
        spec,
        {"request": "只是上海吗", "constraints": constraints},
        _context(route_draft=draft),
        "plan-route-order",
        deadline=time.monotonic() + 3.0,
    )

    assert outcome.status is ToolStatus.OK
    assert outcome.artifact is not None
    assert outcome.artifact.title == "广州→上海→北京 · 10 天行程"
    assert len(outcome.artifact.data["days"]) == 10
    assert len(shared.calls) == 3
    assert {row["params"]["dest"] for row in shared.calls} == {"广州", "上海", "北京"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "behavior, expected_fragment",
    [
        ("raise", "广州：行程生成失败"),
        ("incomplete", "广州：还需要补充出发日期"),
        ("error_status", "广州：行程生成失败"),
        ("bad_days", "广州：行程天数不符（预期 3 天，实际 2 天）"),
    ],
)
async def test_multi_city_failure_is_explicit_without_artifact_and_cleans_progress(
    behavior, expected_fragment,
):
    shared = SharedPlannerState(delay=0.01, behaviors={"广州": behavior})
    runner = AgentRunner(
        ScriptedLLM([]),
        FakeHost(),
        AgentConfig(),
        planner_factory=_factory(shared),
    )
    spec = DELEGATE_SPECS["trip_planner"]
    outcome, nested = await runner._run_trip_planner(
        spec,
        {"request": "生成路线", "constraints": copy.deepcopy(FULL_CONSTRAINTS)},
        _context(),
        "plan-fail",
        deadline=time.monotonic() + 3.0,
    )

    assert outcome.status is ToolStatus.ERROR
    assert outcome.error_code == "route_itinerary_failed"
    assert expected_fragment in outcome.content
    assert "广州" in outcome.content
    assert outcome.artifact is None
    assert not [data for event, data in nested if event == "artifact"]
    assert runner._call_state.route_itinerary_cities == []
    request_ids = {row["request_id"] for row in shared.calls}
    assert len(request_ids) == 3
    for rid in request_ids:
        assert get_progress(rid) is None


@pytest.mark.asyncio
async def test_multi_city_timeout_cancels_city_tasks_and_emits_no_artifact():
    shared = SharedPlannerState(delay=5.0)
    runner = AgentRunner(
        ScriptedLLM([]),
        FakeHost(),
        AgentConfig(),
        planner_factory=_factory(shared),
    )
    spec = DELEGATE_SPECS["trip_planner"]
    started = time.monotonic()
    outcome, nested = await runner._run_trip_planner(
        spec,
        {"request": "生成路线", "constraints": copy.deepcopy(FULL_CONSTRAINTS)},
        _context(),
        "plan-timeout",
        deadline=started + 0.08,
    )

    assert time.monotonic() - started < 1.0
    assert outcome.status is ToolStatus.TIMEOUT
    assert outcome.error_code == "turn_timeout"
    assert "已取消" in outcome.content
    assert outcome.artifact is None
    assert not [data for event, data in nested if event == "artifact"]
    assert shared.cancelled == 3
    for row in shared.calls:
        assert get_progress(row["request_id"]) is None


@pytest.mark.asyncio
async def test_bad_multi_city_constraints_return_error_without_calling_planner():
    shared = SharedPlannerState()
    runner = AgentRunner(
        ScriptedLLM([]),
        FakeHost(),
        AgentConfig(),
        planner_factory=_factory(shared),
    )
    spec = DELEGATE_SPECS["trip_planner"]
    constraints = copy.deepcopy(FULL_CONSTRAINTS)
    constraints["days_per_city"] = {"广州": 3}
    outcome, nested = await runner._run_trip_planner(
        spec,
        {"request": "生成路线", "constraints": constraints},
        _context(),
        "plan-bad",
        deadline=time.monotonic() + 1.0,
    )

    assert outcome.status is ToolStatus.ERROR
    assert outcome.error_code == "bad_constraints"
    assert outcome.content.startswith("[ERROR] 多城行程约束有问题：")
    assert "每城天数缺少城市" in outcome.content
    assert shared.factory_calls == 0
    assert not shared.calls
    assert outcome.artifact is None
    assert not [data for event, data in nested if event == "artifact"]


@pytest.mark.asyncio
async def test_same_turn_duplicate_trip_planner_call_is_skipped_but_new_turn_allows_it():
    shared = SharedPlannerState(delay=0.01)
    main = ScriptedLLM([
        _main_call(FULL_CONSTRAINTS, call_id="plan-multi"),
        call(
            "delegate_trip_planner",
            {"request": "广州3天", "constraints": {"dest": "广州", "days": 3}},
            "plan-gz",
        ),
        call(
            "delegate_trip_planner",
            {"request": "杭州2天", "constraints": {"dest": "杭州", "days": 2}},
            "plan-hz",
        ),
        "已完成。",
    ])
    runner = AgentRunner(
        main,
        FakeHost(),
        AgentConfig(max_steps=6),
        planner_factory=_factory(shared),
    )
    recorder = TurnRecorder()
    events = [
        item async for item in runner.run(
            [{"role": "user", "content": "生成行程"}],
            recorder,
            context=_context(),
        )
    ]

    assert len(shared.calls) == 4  # 3 multi-city + 杭州 single-city
    skipped = next(
        data for event, data in events
        if event == "tool_result" and data.get("call_id") == "plan-gz"
    )
    assert skipped["status"] == "SKIPPED"
    assert skipped["summary"] == "本轮已生成多城行程，跳过重复的城市行程"
    hangzhou = next(
        data for event, data in events
        if event == "tool_result" and data.get("call_id") == "plan-hz"
    )
    assert hangzhou["status"] == "OK"
    artifacts = [data for event, data in events if event == "artifact"]
    assert len(artifacts) == 2  # one multi-city card + one independent 杭州 card
    assert artifacts[0]["title"] == "广州→上海→北京 · 10 天行程"
    assert artifacts[1]["title"] == "杭州行程"

    # A new turn clears the duplicate-call guard, so 广州 is allowed again.
    main.calls.clear()
    runner.llm = ScriptedLLM([
        call(
            "delegate_trip_planner",
            {"request": "广州3天", "constraints": {"dest": "广州", "days": 3}},
            "plan-gz-2",
        ),
        "可以。",
    ])
    events = [
        item async for item in runner.run(
            [{"role": "user", "content": "重新排广州"}],
            TurnRecorder(),
            context=_context(),
        )
    ]
    assert len(shared.calls) == 5
    result = next(
        data for event, data in events
        if event == "tool_result" and data.get("call_id") == "plan-gz-2"
    )
    assert result["status"] == "OK"


def test_trip_planner_description_requires_single_multi_city_call():
    description = DELEGATE_SPECS["trip_planner"].description
    assert len(description) <= 1024
    for key in ("order", "days_per_city", "start_date", "end_date", "days_total"):
        assert key in description
    assert "不要按城市分多次调用" in description
    assert "只调用一次" in description

    from src.agent.loop import BASE_PROMPT
    assert "只调用一次" in BASE_PROMPT
    assert "不要按城市拆成多次调用" in BASE_PROMPT
    assert "宿主会合并成一张多城行程卡片" in BASE_PROMPT

def test_hotel_stays_match_route_candidate_stay_dates():
    plan, errors = _plan()
    assert errors == []
    stays = hotel_stays(plan)
    assert stays == [
        HotelStay("广州", "2026-12-22", "2026-12-25", 3),
        HotelStay("上海", "2026-12-25", "2026-12-27", 2),
        HotelStay("北京", "2026-12-27", "2026-12-31", 4),
    ]

    no_return, errors = resolve_plan(
        {**FULL_CONSTRAINTS, "return_to_origin": False},
        None,
        TODAY,
    )
    assert errors == []
    no_return_stays = hotel_stays(no_return)
    assert no_return_stays[-1] == HotelStay(
        "北京", "2026-12-27", "2027-01-01", 5,
    )


def test_itinerary_anchor_keywords_prefers_first_poi_per_city():
    itinerary = Itinerary(
        title="测试行程",
        days=[
            DayPlan(
                day_index=1,
                city="广州",
                theme="城市漫步",
                items=[
                    PlanItem(type="transport", name="地铁", source="llm:推理"),
                    PlanItem(type="poi", name="广州塔", source="rag:test"),
                    PlanItem(type="poi", name="沙面", source="rag:test"),
                ],
            ),
            DayPlan(
                day_index=2,
                city="上海",
                theme="城市漫步",
                items=[
                    PlanItem(type="poi", name="外滩", source="rag:test"),
                    PlanItem(type="poi", name="豫园", source="rag:test"),
                ],
            ),
            DayPlan(
                day_index=3,
                city="北京",
                theme="城市漫步",
                items=[
                    PlanItem(type="transport", name="机场快线", source="llm:推理"),
                    PlanItem(type="meal", name="烤鸭", source="llm:推理"),
                    PlanItem(type="poi", name="故宫博物院", source="rag:test"),
                ],
            ),
        ],
    )

    assert itinerary_anchor_keywords(itinerary) == {
        "广州": "广州塔",
        "上海": "外滩",
        "北京": "故宫博物院",
    }


def _mock_hotel_outcome(city: str, hotels: list[dict[str, Any]]) -> ToolOutcome:
    return ToolOutcome(
        ToolStatus.OK,
        "酒店结果已展示",
        artifact=Artifact(
            id=f"hotel-{city}",
            renderer="hotel-list",
            title="演示酒店",
            data={"hotels": hotels},
            provenance={
                "plugin": "flight-hotel-mock",
                "tool": "search_hotels",
                "demo": True,
            },
        ),
    )


class HotelStageHost:
    def __init__(self, responder: Any):
        self.responder = responder
        self.calls: list[dict[str, Any]] = []

    async def tools_for_async(self, mount: str, user_id: str | None = None):
        if mount == "transport":
            return [
                SimpleNamespace(name="flight_hotel_mock__search_flights"),
                SimpleNamespace(name="flight_hotel_mock__search_hotels"),
            ]
        return []

    def entry(self, name: str):
        return SimpleNamespace(display_name=name, plugin=name.split("__")[0])

    async def call(self, name: str, args: dict[str, Any], *, mount: str, **kwargs: Any):
        self.calls.append({"name": name, "args": copy.deepcopy(args), "mount": mount})
        assert name == "flight_hotel_mock__search_hotels"
        return self.responder(args)


@pytest.mark.asyncio
async def test_multi_city_itinerary_queries_hotels_by_itinerary_landmark_with_city_fallback():
    shared = SharedPlannerState(delay=0.005)
    host = HotelStageHost(lambda args: (
        _mock_hotel_outcome("广州", [{
            "name": "广州塔附近酒店",
            "price_cny_per_night": 400,
            "rating": 4.8,
            "star": 4,
            "area": "广州塔",
            "link": "https://example.test/hotel/gz",
            "image": "https://example.test/hotel/gz.jpg",
            "summary": "步行到广州塔",
            "tags": ["含早餐", "近地铁"],
        }])
        if args["city"] == "广州" and args.get("keyword")
        else ToolOutcome(ToolStatus.EMPTY, "[EMPTY] 未查到酒店")
        if args["city"] == "上海" and args.get("keyword")
        else _mock_hotel_outcome("上海", [{
            "name": "上海城市酒店",
            "price_cny_per_night": 300,
            "area": "人民广场",
        }])
        if args["city"] == "上海"
        else ToolOutcome(ToolStatus.ERROR, "[ERROR] 查询失败")
    ))
    runner = AgentRunner(
        ScriptedLLM([]),
        host,
        AgentConfig(),
        planner_factory=_factory(shared),
    )

    outcome, nested = await runner._run_trip_planner(
        DELEGATE_SPECS["trip_planner"],
        {"request": "生成逐日行程", "constraints": copy.deepcopy(FULL_CONSTRAINTS)},
        _context(),
        "plan-hotel",
    )

    assert outcome.status is ToolStatus.OK
    assert outcome.artifact is not None
    assert outcome.artifact.renderer == "itinerary"
    artifacts = [data for event, data in nested if event == "artifact"]
    assert [item["renderer"] for item in artifacts] == ["itinerary", "hotel-list"]
    assert artifacts[0]["call_id"] == "plan-hotel"
    hotel_artifact = artifacts[1]
    assert hotel_artifact["call_id"] == "plan-hotel:hotels"
    assert hotel_artifact["parent_call_id"] == "plan-hotel"
    assert hotel_artifact["title"] == "行程酒店推荐"
    assert hotel_artifact["provenance"]["plugin"] == "flight-hotel-mock"
    assert hotel_artifact["provenance"]["demo"] is True
    data = hotel_artifact["data"]
    stays = data["stays"]
    assert [stay["city"] for stay in stays] == ["广州", "上海", "北京"]
    guangzhou, shanghai, beijing = stays
    assert guangzhou["status"] == "ok"
    assert guangzhou["anchor"] == "广州景点1"
    assert guangzhou["anchor_matched"] is True
    assert guangzhou["anchor_fallback"] is False
    assert guangzhou["nights"] == 3
    assert guangzhou["price_cny_per_night"] == 400
    assert guangzhou["total_cny"] == 1200
    assert guangzhou["hotels"] == [{
        "name": "广州塔附近酒店",
        "price_cny_per_night": 400,
        "rating": 4.8,
        "star": 4,
        "area": "广州塔",
        "link": "https://example.test/hotel/gz",
        "image": "https://example.test/hotel/gz.jpg",
        "summary": "步行到广州塔",
        "tags": ["含早餐", "近地铁"],
        "city": "广州",
        "checkin": "2026-12-22",
        "checkout": "2026-12-25",
        "stayKey": "广州|2026-12-22|2026-12-25",
        "anchor": "广州景点1",
    }]
    assert shanghai["status"] == "ok"
    assert shanghai["anchor"] == "上海景点1"
    assert shanghai["anchor_matched"] is False
    assert shanghai["anchor_fallback"] is True
    assert shanghai["price_cny_per_night"] == 300
    assert shanghai["total_cny"] == 600
    assert [hotel["name"] for hotel in shanghai["hotels"]] == ["上海城市酒店"]
    assert "anchor" not in shanghai["hotels"][0]
    assert beijing["status"] == "error"
    assert beijing["message"] == "查询失败"
    assert beijing["hotels"] == []
    assert [hotel["name"] for hotel in data["hotels"]] == [
        "广州塔附近酒店", "上海城市酒店",
    ]
    assert any(
        hotel["city"] == "上海" and hotel["stayKey"] == "上海|2026-12-25|2026-12-27"
        for hotel in data["hotels"]
    )
    assert any(
        "演示数据" in note for note in data["notes"]
    )
    # Landmark keyword first, then a city-only fallback; no fallback after error.
    calls = [(call["args"]["city"], call["args"].get("keyword")) for call in host.calls]
    assert calls.count(("广州", "广州景点1")) == 1
    assert calls.count(("上海", "上海景点1")) == 1
    assert calls.count(("上海", None)) == 1
    assert calls.count(("北京", "北京景点1")) == 1
    assert len(calls) == 4
    # Progress includes the hotel stage and finishes cleanly.
    hotel_progress = [
        data for event, data in nested
        if event == "progress" and any(
            step["name"] == "按行程景点查酒店" for step in data["steps"]
        )
    ]
    assert hotel_progress
    assert hotel_progress[-1]["steps"][0]["status"] == "done"
    # Report exposes both artifacts and summarizes the hotel stage.
    report = outcome.extra["report"]
    assert report["artifacts"] == [
        outcome.artifact.id, hotel_artifact["id"],
    ]
    assert "已按行程景点推荐酒店" in report["summary"]
    assert "酒店推荐" in outcome.content
    assert "广州景点1" in outcome.content
    assert "北京：查询未成功" in outcome.content


@pytest.mark.asyncio
async def test_hotel_auth_failure_does_not_fail_itinerary_or_query_other_cities():
    shared = SharedPlannerState(delay=0.005)
    host = HotelStageHost(
        lambda args: ToolOutcome(
            ToolStatus.NEEDS_AUTH,
            "[NEEDS_AUTH] 需要连接授权",
            extra={"summary": "需要先连接授权"},
        ),
    )
    runner = AgentRunner(
        ScriptedLLM([]),
        host,
        AgentConfig(),
        planner_factory=_factory(shared),
    )

    outcome, nested = await runner._run_trip_planner(
        DELEGATE_SPECS["trip_planner"],
        {"request": "生成逐日行程", "constraints": copy.deepcopy(FULL_CONSTRAINTS)},
        _context(),
        "plan-auth",
    )

    assert outcome.status is ToolStatus.OK
    assert outcome.artifact is not None
    assert outcome.artifact.renderer == "itinerary"
    artifacts = [data for event, data in nested if event == "artifact"]
    assert [item["renderer"] for item in artifacts] == ["itinerary", "hotel-list"]
    stays = artifacts[1]["data"]["stays"]
    assert [stay["status"] for stay in stays] == ["auth", "auth", "auth"]
    assert all(stay["message"] == "需要先连接授权" for stay in stays)
    assert artifacts[1]["data"]["hotels"] == []
    assert len(host.calls) == 1
    assert "需要先连接授权" in outcome.content
    assert "酒店查询未完成" in " ".join(artifacts[1]["data"]["notes"])


@pytest.mark.asyncio
async def test_hotel_rate_limit_note_names_the_real_source(monkeypatch):
    from src.agent.route import stages

    monkeypatch.setattr(stages, "ROUTE_PLUGIN_MIN_INTERVAL_S", 0.0)
    shared = SharedPlannerState(delay=0.005)
    host = HotelStageHost(
        lambda args: ToolOutcome(
            ToolStatus.ERROR,
            "[ERROR] 请求过于频繁，请稍后重试",
            error_code="rate_limited",
            extra={"retry_after_s": 0, "summary": "请求过于频繁，请稍后重试"},
        ),
    )
    runner = AgentRunner(
        ScriptedLLM([]),
        host,
        AgentConfig(),
        planner_factory=_factory(shared),
    )

    outcome, nested = await runner._run_trip_planner(
        DELEGATE_SPECS["trip_planner"],
        {"request": "生成逐日行程", "constraints": copy.deepcopy(FULL_CONSTRAINTS)},
        _context(),
        "plan-hotel-rate-limit",
    )

    assert outcome.status is ToolStatus.OK
    artifacts = [data for event, data in nested if event == "artifact"]
    assert [item["renderer"] for item in artifacts] == ["itinerary", "hotel-list"]
    hotel_data = artifacts[1]["data"]
    assert [stay["status"] for stay in hotel_data["stays"]] == ["error"] * 3
    assert all(
        stay["message"] == "演示交通请求过于频繁，已暂停查询，请稍后重试"
        for stay in hotel_data["stays"]
    )
    assert "演示交通请求过于频繁，已暂停查询，请稍后重试。" in hotel_data["notes"]
    assert not any("天翼出行" in note for note in hotel_data["notes"])


def test_itinerary_hotel_stays_and_anchors_work_from_serialized_artifact_data():
    itinerary = Itinerary(
        title="广州上海北京",
        days=[
            DayPlan(
                day_index=1,
                city="广州",
                date="2026-12-22",
                theme="广州",
                items=[PlanItem(type="poi", name="广州塔", source="rag:test")],
            ),
            DayPlan(day_index=2, city="广州", date="2026-12-23", theme="广州"),
            DayPlan(day_index=3, city="上海", date="2026-12-24", theme="上海"),
            DayPlan(
                day_index=4,
                city="上海",
                date="2026-12-25",
                theme="上海",
                items=[PlanItem(type="poi", name="外滩", source="rag:test")],
            ),
        ],
    )
    data = itinerary.model_dump()

    assert itinerary_hotel_stays(data) == [
        HotelStay("广州", "2026-12-22", "2026-12-24", 2),
        HotelStay("上海", "2026-12-24", "2026-12-25", 1),
    ]
    assert itinerary_hotel_stays(data, return_to_origin=False) == [
        HotelStay("广州", "2026-12-22", "2026-12-24", 2),
        HotelStay("上海", "2026-12-24", "2026-12-26", 2),
    ]
    assert itinerary_anchor_keywords(data) == {"广州": "广州塔", "上海": "外滩"}


def test_compose_final_itinerary_adds_flights_hotels_and_keeps_selected_rows():
    draft = Itinerary(
        title="广州→上海 · 3 天行程",
        days=[
            DayPlan(
                day_index=1,
                city="广州",
                date="2026-12-23",
                theme="广州",
                items=[PlanItem(type="poi", name="广州塔", source="rag:test")],
            ),
            DayPlan(day_index=2, city="广州", date="2026-12-24", theme="广州"),
            DayPlan(day_index=3, city="上海", date="2026-12-25", theme="上海"),
        ],
    )
    selected = [
        {
            "city": "广州",
            "checkin": "2026-12-23",
            "checkout": "2026-12-25",
            "nights": 2,
            "stayKey": "广州|2026-12-23|2026-12-25",
            "anchor": "广州塔",
            "hotel": {
                "name": "广州塔酒店",
                "area": "海珠区",
                "price_cny_per_night": 400,
                "link": "https://example.test/hotel",
                "tags": ["近地铁"],
            },
        },
        {
            "city": "上海",
            "checkin": "2026-12-25",
            "checkout": "2026-12-25",
            "nights": 0,
            "stayKey": "上海|2026-12-25|2026-12-25",
            "hotel": {"name": "不该出现", "price_cny_per_night": 100},
        },
    ]
    flights = [
        {
            "origin": "成都",
            "dest": "广州",
            "date": "2026-12-23",
            "status": "ok",
            "mode": "flight",
            "carrier": "中国国航 CA1234",
            "dep_time": "08:00",
            "arr_time": "10:50",
            "dep_place": "双流T2",
            "arr_place": "白云T2",
            "duration_min": 170,
            "price_cny": 760,
            "url": "https://example.test/flight",
        },
        {
            "origin": "广州",
            "dest": "上海",
            "date": "2026-12-25",
            "status": "empty",
            "mode": "flight",
        },
    ]

    final, hotels, flight_rows = compose_final_itinerary(
        draft, selected_hotels=selected, flights=flights,
    )

    assert final.title == "广州→上海 · 3 天行程 · 最终版"
    assert final.total_cost_estimate == 1560.0
    assert final.days[0].items[0].type == "transport"
    assert final.days[0].items[0].name == "中国国航 CA1234 成都 08:00 → 广州 10:50"
    assert final.days[0].items[0].time == "08:00"
    assert final.days[0].items[0].end_time == "10:50"
    assert final.days[0].items[0].cost == 760
    assert any(
        item.type == "stay" and item.name == "广州塔酒店"
        and item.source == "confirmed:hotel" and item.cost == 800
        for item in final.days[0].items
    )
    assert all(item.name != "不该出现" for day in final.days for item in day.items)
    assert hotels == [{
        "name": "广州塔酒店",
        "area": "海珠区",
        "price_cny_per_night": 400,
        "link": "https://example.test/hotel",
        "tags": ["近地铁"],
        "city": "广州",
        "checkin": "2026-12-23",
        "checkout": "2026-12-25",
        "nights": 2,
        "stayKey": "广州|2026-12-23|2026-12-25",
        "anchor": "广州塔",
        "total_cny": 800,
    }]
    assert flight_rows == [{
        "airline": "中国国航 CA1234",
        "depart": "08:00",
        "arrive": "10:50",
        "duration_min": 170,
        "price_cny": 760,
        "origin": "成都",
        "dest": "广州",
        "date": "2026-12-23",
        "link": "https://example.test/flight",
        "fromCity": "成都",
        "toCity": "广州",
    }]


def test_compose_moves_early_arrival_day_activities_to_later_same_city_day():
    draft = Itinerary(
        title="北京·成都→北京",
        days=[
            DayPlan(
                day_index=1, city="北京", date="2027-12-21",
                theme="中轴线开篇：天安门—故宫—景山—什刹海",
                items=[
                    PlanItem(
                        type="transport", name="地铁前往天安门东站",
                        time="07:30", duration_min=30, source="llm:推理",
                    ),
                    PlanItem(
                        type="poi", name="天安门广场", time="08:00",
                        duration_min=60, source="search:osm",
                    ),
                    PlanItem(
                        type="poi", name="故宫", time="10:00",
                        duration_min=120, source="search:osm",
                    ),
                    PlanItem(
                        type="poi", name="景山", time="15:30",
                        duration_min=90, source="search:osm",
                    ),
                ],
            ),
            DayPlan(
                day_index=2, city="北京", date="2027-12-22",
                theme="皇城深度",
                items=[PlanItem(
                    type="poi", name="什刹海", time="16:00",
                    duration_min=90, source="search:osm",
                )],
            ),
        ],
    )
    final, _, _ = compose_final_itinerary(
        draft,
        selected_hotels=[],
        flights=[{
            "origin": "成都", "dest": "北京", "date": "2027-12-21",
            "status": "ok", "mode": "flight",
            "carrier": "东航 MU6644",
            "dep_time": "11:50", "arr_time": "14:30",
            "duration_min": 160, "price_cny": 800,
        }],
    )

    arrival_day = final.days[0]
    assert [(item.name, item.time, item.end_time) for item in arrival_day.items] == [
        ("东航 MU6644 成都 11:50 → 北京 14:30", "11:50", "14:30"),
        ("景山", "15:30", None),
    ]
    assert arrival_day.theme == "抵达日：景山"

    later = final.days[1]
    assert [(item.name, item.time) for item in later.items] == [
        ("地铁前往天安门东站", "07:30"),
        ("天安门广场", "08:00"),
        ("故宫", "10:00"),
        ("什刹海", "16:00"),
    ]
    assert later.theme == "皇城深度 · 补排：地铁前往天安门东站、天安门广场、故宫"


def test_compose_infers_arrival_from_duration_and_drops_when_no_capacity():
    draft = Itinerary(
        title="抵达日",
        days=[
            DayPlan(
                day_index=1, city="北京", date="2027-12-21", theme="天安门",
                items=[PlanItem(
                    type="poi", name="天安门广场", time="08:00",
                    duration_min=60, source="search:osm",
                )],
            ),
            DayPlan(
                day_index=2, city="北京", date="2027-12-22", theme="故宫",
                items=[PlanItem(
                    type="poi", name="故宫", time="08:30",
                    duration_min=60, source="search:osm",
                )],
            ),
        ],
    )
    final, _, flights = compose_final_itinerary(
        draft,
        selected_hotels=[],
        flights=[{
            "origin": "成都", "dest": "北京", "date": "2027-12-21",
            "status": "ok", "mode": "flight", "carrier": "东航 MU6644",
            "dep_time": "11:50", "duration_min": 160, "price_cny": 800,
        }],
    )

    flight = final.days[0].items[0]
    assert (flight.time, flight.end_time) == ("11:50", "14:30")
    assert flight.name == "东航 MU6644 成都 11:50 → 北京 14:30"
    assert flights[0]["arrive"] == "14:30"
    assert [item.name for item in final.days[0].items] == [
        "东航 MU6644 成都 11:50 → 北京 14:30",
    ]
    assert final.days[0].theme == "抵达日"
    assert [item.name for item in final.days[1].items] == ["故宫"]


def test_compose_unknown_arrival_conservatively_clears_timed_local_activities():
    draft = Itinerary(
        title="抵达日",
        days=[DayPlan(
            day_index=1, city="北京", date="2027-12-21", theme="上午中轴线",
            items=[
                PlanItem(
                    type="poi", name="天安门广场", time="08:00",
                    source="search:osm",
                ),
                PlanItem(
                    type="poi", name="弹性散步", source="llm:推理",
                ),
            ],
        )],
    )
    final, _, _ = compose_final_itinerary(
        draft,
        selected_hotels=[],
        flights=[{
            "origin": "成都", "dest": "北京", "date": "2027-12-21",
            "status": "ok", "mode": "flight", "carrier": "待定航班",
            "dep_time": "11:50", "price_cny": 800,
        }],
    )

    assert [(item.type, item.name, item.time, item.end_time) for item in final.days[0].items] == [
        ("transport", "待定航班 成都 11:50 → 北京 到达待定", "11:50", None),
        ("poi", "弹性散步", None, None),
    ]
    assert final.days[0].theme == "抵达日：弹性散步"


def test_compose_arrival_only_uses_arrival_as_start_without_equal_end():
    draft = Itinerary(
        title="抵达日",
        days=[DayPlan(
            day_index=1, city="北京", date="2027-12-21", theme="上午与下午",
            items=[
                PlanItem(
                    type="poi", name="上午景点", time="09:00",
                    duration_min=60, source="search:osm",
                ),
                PlanItem(
                    type="poi", name="下午景点", time="15:00",
                    duration_min=60, source="search:osm",
                ),
            ],
        )],
    )
    final, _, flights = compose_final_itinerary(
        draft,
        selected_hotels=[],
        flights=[{
            "origin": "成都", "dest": "北京", "date": "2027-12-21",
            "status": "ok", "mode": "flight", "carrier": "待定航班",
            "dep_time": "", "arr_time": "14:30",
            "dep_place": "双流T2", "arr_place": "首都T3",
        }],
    )

    flight = next(item for item in final.days[0].items if item.type == "transport")
    assert (flight.time, flight.end_time) == ("14:30", None)
    assert flight.name == "待定航班 成都 出发待定 → 北京 14:30"
    assert flight.description == (
        "2027-12-21 出发待定（双流T2） → 14:30 首都T3"
    )
    assert flights[0]["depart"] == ""
    assert flights[0]["arrive"] == "14:30"
    assert [item.name for item in final.days[0].items] == ["待定航班 成都 出发待定 → 北京 14:30", "下午景点"]


def test_compose_return_flight_does_not_reuse_earlier_origin_city_day():
    draft = Itinerary(
        title="成都→北京",
        days=[
            DayPlan(
                day_index=1, city="成都", date="2027-12-21", theme="成都慢游",
                items=[PlanItem(
                    type="poi", name="宽窄巷子", time="09:00",
                    duration_min=60, source="search:osm",
                )],
            ),
            DayPlan(
                day_index=2, city="北京", date="2027-12-22",
                theme="中轴线：天安门—故宫",
                items=[
                    PlanItem(
                        type="poi", name="天安门", time="09:00",
                        duration_min=60, source="search:osm",
                    ),
                    PlanItem(
                        type="poi", name="故宫", time="15:00",
                        duration_min=120, source="search:osm",
                    ),
                ],
            ),
            DayPlan(
                day_index=3, city="北京", date="2027-12-23", theme="北京慢游",
                items=[PlanItem(
                    type="poi", name="公园", time="10:00",
                    duration_min=60, source="search:osm",
                )],
            ),
        ],
    )
    final, _, _ = compose_final_itinerary(
        draft,
        selected_hotels=[],
        flights=[
            {
                "origin": "成都", "dest": "北京", "date": "2027-12-22",
                "status": "ok", "mode": "flight", "carrier": "去程航班",
                "dep_time": "08:00", "arr_time": "11:00",
            },
            {
                "origin": "北京", "dest": "成都", "date": "2027-12-23",
                "status": "ok", "mode": "flight", "carrier": "返程航班",
                "dep_time": "18:00", "arr_time": "21:00",
            },
        ],
    )

    assert [(item.name, item.time) for item in final.days[0].items] == [
        ("宽窄巷子", "09:00"),
    ]
    assert final.days[0].theme == "成都慢游"
    assert [(item.name, item.time) for item in final.days[1].items] == [
        ("去程航班 成都 08:00 → 北京 11:00", "08:00"),
        ("故宫", "15:00"),
    ]
    assert final.days[1].theme == "抵达日：故宫"
    assert [(item.name, item.time) for item in final.days[2].items] == [
        ("天安门", "09:00"),
        ("公园", "10:00"),
        ("返程航班 北京 18:00 → 成都 21:00", "18:00"),
    ]
    assert final.days[2].theme == "北京慢游 · 补排：天安门"


def test_compose_overnight_flight_trims_next_calendar_arrival_day():
    draft = Itinerary(
        title="北京→上海",
        days=[
            DayPlan(
                day_index=1, city="北京", date="2027-12-21", theme="北京夜晚",
                items=[PlanItem(
                    type="poi", name="夜游", time="20:00",
                    duration_min=60, source="search:osm",
                )],
            ),
            DayPlan(
                day_index=2, city="上海", date="2027-12-22", theme="上海上午",
                items=[
                    PlanItem(
                        type="poi", name="过早活动", time="00:30",
                        duration_min=15, source="search:osm",
                    ),
                    PlanItem(
                        type="poi", name="外滩", time="08:00",
                        duration_min=60, source="search:osm",
                    ),
                ],
            ),
        ],
    )
    final, _, _ = compose_final_itinerary(
        draft,
        selected_hotels=[],
        flights=[{
            "origin": "北京", "dest": "上海", "date": "2027-12-21",
            "status": "ok", "mode": "flight", "carrier": "红眼航班",
            "dep_time": "23:00", "arr_time": "01:00",
        }],
    )

    assert [item.name for item in final.days[0].items] == ["夜游"]
    assert final.days[0].theme == "北京夜晚"
    assert [(item.name, item.time, item.end_time) for item in final.days[1].items] == [
        ("外滩", "08:00", None),
        ("红眼航班 北京 23:00 → 上海 01:00", "23:00", "01:00"),
    ]
    assert final.days[1].theme == "抵达日：外滩"


def test_compose_without_date_still_matches_destination_city_only():
    draft = Itinerary(
        title="广州",
        days=[DayPlan(
            day_index=1, city="广州", theme="广州游览",
            items=[
                PlanItem(
                    type="poi", name="广州塔", time="09:00",
                    duration_min=60, source="search:osm",
                ),
                PlanItem(
                    type="poi", name="珠江夜游", time="18:00",
                    duration_min=60, source="search:osm",
                ),
            ],
        )],
    )
    final, _, _ = compose_final_itinerary(
        draft,
        selected_hotels=[],
        flights=[{
            "origin": "成都", "dest": "广州", "date": "",
            "status": "ok", "mode": "flight", "carrier": "航班",
            "dep_time": "08:00", "arr_time": "10:30",
        }],
    )

    assert [item.name for item in final.days[0].items] == [
        "航班 成都 08:00 → 广州 10:30", "珠江夜游",
    ]
    assert final.days[0].theme == "抵达日：珠江夜游"


def test_compose_departure_day_flight_keeps_local_activities():
    draft = Itinerary(
        title="返程日",
        days=[DayPlan(
            day_index=1, city="北京", date="2027-12-24", theme="上午游览",
            items=[
                PlanItem(
                    type="poi", name="公园", time="08:00",
                    duration_min=60, source="search:osm",
                ),
                PlanItem(
                    type="poi", name="午餐", time="12:00",
                    duration_min=60, source="search:osm",
                ),
            ],
        )],
    )
    final, _, _ = compose_final_itinerary(
        draft,
        selected_hotels=[],
        flights=[{
            "origin": "北京", "dest": "成都", "date": "2027-12-24",
            "status": "ok", "mode": "flight", "carrier": "返程航班",
            "dep_time": "15:00", "arr_time": "18:00", "price_cny": 800,
        }],
    )

    assert [(item.name, item.time) for item in final.days[0].items] == [
        ("公园", "08:00"),
        ("午餐", "12:00"),
        ("返程航班 北京 15:00 → 成都 18:00", "15:00"),
    ]
    assert final.days[0].theme == "上午游览"


@pytest.mark.asyncio
async def test_hotel_planner_returns_staged_options_artifact_with_ids():
    host = HotelStageHost(lambda args: _mock_hotel_outcome("广州", [{
        "name": "广州塔附近酒店",
        "price_cny_per_night": 400,
        "area": "广州塔",
    }]))
    runner = AgentRunner(ScriptedLLM([]), host, AgentConfig())
    spec = DELEGATE_SPECS["hotel_planner"]
    constraints = {
        "itinerary_artifact_id": "attr-1",
        "route_artifact_id": "route-1",
        "party_confirmed": True,
        "stays": [{
            "city": "广州",
            "checkin": "2026-12-23",
            "checkout": "2026-12-26",
            "nights": 3,
        }],
        "anchors": {"广州": "广州塔"},
    }
    outcome, nested = await runner.route._run_hotel_planner(
        spec,
        {"request": "按景点推荐酒店", "constraints": constraints},
        _context(),
        "hotel-call",
    )

    assert outcome.status is ToolStatus.OK
    assert outcome.artifact is not None
    assert outcome.artifact.title == "选择酒店"
    assert outcome.artifact.renderer == "hotel-list"
    assert outcome.artifact.provenance["stage"] == "hotel_options"
    assert outcome.artifact.provenance["itinerary_artifact_id"] == "attr-1"
    assert outcome.artifact.provenance["route_artifact_id"] == "route-1"
    artifact_event = next(data for event, data in nested if event == "artifact")
    assert artifact_event["call_id"] == "hotel-call"
    assert artifact_event["parent_call_id"] == "hotel-call"
    stay = outcome.artifact.data["stays"][0]
    assert stay["stayKey"] == "广州|2026-12-23|2026-12-26"
    assert stay["hotels"][0]["name"] == "广州塔附近酒店"
    report = outcome.extra["report"]
    assert report["artifacts"] == [outcome.artifact.id]
    assert "等待用户选择" in report["summary"]
