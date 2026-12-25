"""宿主轻量 planner 契约：参数、并行检索、生成校验与 checkpoint。"""

from __future__ import annotations

import asyncio
import copy
import json
from types import MappingProxyType, SimpleNamespace
from typing import Any

import pytest

from src.agent.planner import HostTripPlanner, PlannerCheckpointMissing
from src.agent.planner.params import (
    merge_state_constraints,
    normalize_constraints,
    supported_city_options,
)
from src.agent.planner.retrieval import PlannerRetriever
from src.agent.planner.service import _locked_items
from src.models import TaskOutcome
from src.progress import cleanup_progress, get_progress
from src.state import TravelState, add_lock


def _itinerary_json(
    *,
    cost: float = 80,
    items: list[dict[str, Any]] | None = None,
    total: float | None = None,
    day_count: int = 1,
) -> str:
    if items is None:
        items = [{
            "type": "poi",
            "name": "故宫",
            "time": "09:00",
            "duration_min": 120,
            "cost": cost,
            "lat": 39.9163,
            "lng": 116.3972,
            "source": "llm:推理",
            "description": "适合上午游览。",
        }]
    return json.dumps({
        "title": "北京行程",
        "total_cost_estimate": cost * day_count if total is None else total,
        "days": [{
            "day_index": index,
            "theme": "皇城漫步" if day_count == 1 else f"第{index}天",
            "cost_estimate": cost,
            "items": items,
        } for index in range(1, day_count + 1)],
    }, ensure_ascii=False)


class _Provider:
    def __init__(self, rows=None, *, error: Exception | None = None, delay: float = 0):
        self.rows = rows if rows is not None else [{
            "name": "故宫",
            "rating": 4.8,
            "duration_min": 120,
            "category": "历史",
            "lat": 39.9163,
            "lng": 116.3972,
        }]
        self.error = error
        self.delay = delay
        self.calls: list[tuple[str, list[str]]] = []

    async def search_attractions(self, city: str, interests: list[str] | None = None):
        self.calls.append((city, list(interests or [])))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return self.rows


class _LLM:
    def __init__(self, responses: list[Any]):
        self.responses = list(responses)
        self.prompts: list[str] = []

    async def chat_json(self, system: str, user: str):
        self.prompts.append(user)
        value = self.responses[min(len(self.prompts) - 1, len(self.responses) - 1)]
        if isinstance(value, BaseException):
            raise value
        return value


def _guides(city: str, topic=None, *, top_k: int = 5):
    return [{
        "title": "故宫深度游",
        "body": "清晨从午门进入，避开人流。",
        "url": "https://example.test/guide",
    }][:top_k]


def _planner(llm, provider=None, guide=_guides, **kwargs):
    return HostTripPlanner(
        llm=llm,
        provider_factory=(lambda: provider) if provider is not None else lambda: _Provider(),
        guide_search=guide,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# 参数归一化
# ---------------------------------------------------------------------------


def test_normalize_constraints_aliases_preferences_and_dates():
    parsed, result = normalize_constraints({
        "city": "北京市",
        "origin": "广东省广州市",
        "days": "3",
        "start_date": "2026-12-24",
        "preferences": "美食、亲子",
        "members": ["成人", "儿童"],
    })

    assert result.complete
    assert parsed is not None
    assert parsed.dest == "北京"
    assert parsed.origin == "广州"
    assert parsed.days == 3
    assert parsed.start_date == "2026-12-24"
    assert parsed.interests == ["美食", "亲子"]
    assert parsed.constraints == ["美食", "亲子"]
    assert parsed.members == ["成人", "儿童"]
    assert result.params["dest"] == "北京"


def test_normalize_constraints_missing_fields_are_incomplete_and_deterministic():
    parsed, result = normalize_constraints({"preferences": "历史"})
    assert parsed is None
    assert not result.complete
    assert result.field == "dest"
    assert result.options
    assert result.options == supported_city_options()
    assert result.options[:2] == ["东京", "大阪"]
    assert len(result.options) == len(set(result.options)) == 6
    assert "目的地" in result.reply and "出行天数" in result.reply

    parsed, result = normalize_constraints({"dest": "北京"})
    assert parsed is None
    assert result.field == "days"
    assert "几天" in result.reply


@pytest.mark.parametrize("dest", ["火星", "浙江省上海市", "云南省"])
def test_normalize_constraints_rejects_unsupported_dest(dest):
    parsed, result = normalize_constraints({"dest": dest, "days": 3})
    assert parsed is None
    assert not result.complete
    assert result.field == "dest"
    assert result.options
    assert "暂不支持" in result.reply


def test_merge_state_constraints_unwraps_field_values_and_keeps_explicit_values():
    merged = merge_state_constraints(
        {"dest": "北京", "days": None},
        {
            "dest": {"value": "成都", "status": "user_provided"},
            "destinations": {"value": ["成都"], "status": "user_provided"},
            "days": {"value": 3, "status": "user_provided"},
            "origin": {"value": "杭州", "status": "user_provided"},
            "start_date": {"value": "2026-12-26", "status": "user_provided"},
            "end_date": {"value": "2026-12-28", "status": "user_provided"},
            "budget_cny": {"value": 5000, "status": "user_provided"},
            "members": {
                "value": ["成人", "成人"], "status": "user_provided",
            },
        },
    )

    assert merged["dest"] == "北京"
    assert merged["days"] == 3
    assert merged["origin"] == "杭州"
    assert merged["start_date"] == "2026-12-26"
    assert merged["end_date"] == "2026-12-28"
    assert merged["budget_cny"] == 5000
    assert merged["members"] == ["成人", "成人"]

    destination_fallback = merge_state_constraints(
        {},
        {"dest": {"value": None}, "destinations": {"value": ["成都"]}},
    )
    assert destination_fallback == {"dest": "成都"}
    assert merge_state_constraints(
        {"city": "北京"},
        {"dest": {"value": "成都"}},
    ) == {"city": "北京"}


@pytest.mark.asyncio
async def test_run_uses_travel_state_when_constraints_are_missing():
    llm = _LLM([_itinerary_json(day_count=3)])
    result = await _planner(llm).run(
        "26号出发",
        accumulated_params={},
        travel_state={
            "dest": {"value": "成都", "status": "user_provided"},
            "days": {"value": 3, "status": "user_provided"},
            "origin": {"value": "杭州", "status": "user_provided"},
            "start_date": {"value": "2026-12-26", "status": "user_provided"},
            "end_date": {"value": "2026-12-28", "status": "user_provided"},
            "budget_cny": {"value": 5000, "status": "user_provided"},
            "members": {
                "value": ["成人", "成人"], "status": "user_provided",
            },
        },
        request_id="state-defaults",
    )

    assert result.param_result is not None and result.param_result.complete
    assert result.parsed is not None
    assert result.parsed.dest == "成都"
    assert result.parsed.days == 3
    assert result.parsed.origin == "杭州"
    assert result.parsed.start_date == "2026-12-26"
    assert result.parsed.budget_cny == 5000
    assert result.parsed.members == ["成人", "成人"]
    assert result.param_result.params["end_date"] == "2026-12-28"
    assert result.itinerary is not None
    assert len(result.itinerary.days) == 3
    assert all(day.items for day in result.itinerary.days)
    assert "目的地：成都" in llm.prompts[0]
    assert "天数：3天" in llm.prompts[0]
    cleanup_progress(result.request_id)


@pytest.mark.asyncio
async def test_run_prefers_explicit_constraints_over_travel_state():
    llm = _LLM([_itinerary_json()])
    result = await _planner(llm).run(
        "北京一天",
        accumulated_params={
            "dest": "北京",
            "days": 1,
            "origin": "上海",
            "start_date": "2026-12-27",
            "budget_cny": 300,
            "members": ["成人", "儿童"],
        },
        travel_state={
            "dest": {"value": "成都", "status": "user_provided"},
            "days": {"value": 3, "status": "user_provided"},
            "origin": {"value": "杭州", "status": "user_provided"},
            "start_date": {"value": "2026-12-26", "status": "user_provided"},
            "budget_cny": {"value": 5000, "status": "user_provided"},
            "members": {
                "value": ["成人", "成人"], "status": "user_provided",
            },
        },
        request_id="explicit-wins",
    )

    assert result.parsed is not None
    assert result.parsed.dest == "北京"
    assert result.parsed.days == 1
    assert result.parsed.origin == "上海"
    assert result.parsed.start_date == "2026-12-27"
    assert result.parsed.budget_cny == 300
    assert result.parsed.members == ["成人", "儿童"]
    assert "目的地：北京" in llm.prompts[0]
    assert "天数：1天" in llm.prompts[0]
    cleanup_progress(result.request_id)


# ---------------------------------------------------------------------------
# 检索
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_retrieval_is_parallel_isolated_and_excludes_transport():
    provider = _Provider(delay=0.03)

    def guides(city, topic=None, *, top_k=5):
        return _guides(city, topic, top_k=top_k)

    retriever = PlannerRetriever(
        provider_factory=lambda: provider,
        guide_search=guides,
    )
    parsed, _ = normalize_constraints({"dest": "北京", "days": 1})
    assert parsed is not None
    bundle = await retriever.retrieve(parsed, baseline=0)

    assert [report.name for report in bundle.reports] == ["search_attractions", "rag"]
    assert [report.status for report in bundle.reports] == [TaskOutcome.OK, TaskOutcome.OK]
    assert bundle.attractions[0]["name"] == "故宫"
    assert "清晨" in bundle.knowledge[0].content
    assert provider.calls == [("北京", [])]
    assert bundle.reports[0].ended_at is not None
    assert bundle.reports[1].ended_at is not None


@pytest.mark.asyncio
async def test_retrieval_empty_error_and_timeout_have_distinct_reports(monkeypatch):
    parsed, _ = normalize_constraints({"dest": "北京", "days": 1})
    assert parsed is not None
    retriever = PlannerRetriever(
        provider_factory=lambda: _Provider(error=RuntimeError("osm down")),
        guide_search=lambda *a, **k: [],
    )
    bundle = await retriever.retrieve(parsed, baseline=0)
    statuses = {report.name: report.status for report in bundle.reports}
    assert statuses == {
        "search_attractions": TaskOutcome.ERROR,
        "rag": TaskOutcome.EMPTY,
    }
    assert any("osm down" in error for error in bundle.errors)
    assert len(bundle.errors) == 1, "empty 是正常无结果，不应追加 error"

    from src.agent.planner import config

    monkeypatch.setattr(config, "RETRIEVAL_TIMEOUT_S", 0.01)
    retriever = PlannerRetriever(
        provider_factory=lambda: _Provider(delay=0.1),
        guide_search=lambda *a, **k: [],
    )
    bundle = await retriever.retrieve(parsed, baseline=0, only={"search_attractions"})
    assert bundle.reports[0].status is TaskOutcome.TIMEOUT
    assert "超时" in bundle.errors[0]


@pytest.mark.asyncio
async def test_retrieval_inputs_reach_plan_agent_and_failure_marks_partial():
    provider = _Provider()
    llm = _LLM([_itinerary_json()])
    planner = _planner(llm, provider)
    result = await planner.run(
        "北京一天",
        accumulated_params={"city": "北京", "days": 1, "interests": ["历史"]},
        request_id="retrieval-ok",
    )

    assert result.itinerary is not None
    assert result.itinerary.status == "ok"
    assert provider.calls == [("北京", ["历史"])]
    assert "故宫 ¥0" in llm.prompts[0]
    assert "清晨从午门进入" in llm.prompts[0]
    assert "航班" not in provider.calls
    assert [report.status for report in result.retrieval_reports] == [
        TaskOutcome.OK,
        TaskOutcome.OK,
    ]
    cleanup_progress(result.request_id)

    failing = _Provider(error=RuntimeError("upstream down"))
    failed_llm = _LLM([_itinerary_json()])
    result = await _planner(failed_llm, failing).run(
        "北京一天",
        accumulated_params={"dest": "北京", "days": 1},
        request_id="retrieval-error",
    )
    assert result.itinerary is not None
    assert result.itinerary.status == "partial"
    assert any("upstream down" in error for error in result.errors)
    assert result.retrieval_reports[0].status is TaskOutcome.ERROR
    assert result.retrieval_reports[1].status is TaskOutcome.OK
    cleanup_progress(result.request_id)


# ---------------------------------------------------------------------------
# 生成、校验与有限修订
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unconfirmed_booking_is_stripped_and_costs_recomputed():
    fabricated = _itinerary_json(
        cost=1280,
        total=9999,
        items=[
            {
                "type": "poi", "name": "故宫", "time": "09:00", "duration_min": 120,
                "cost": 80, "lat": 39.9163, "lng": 116.3972,
                "source": "llm:推理", "description": "上午游故宫。",
            },
            {
                "type": "stay", "name": "编造酒店", "time": "18:00",
                "cost": 1200, "lat": 39.9, "lng": 116.4,
                "source": "search:mcp", "description": "未经确认。",
            },
        ],
    )
    result = await _planner(_LLM([fabricated])).run(
        "北京一天",
        accumulated_params={"dest": "北京", "days": 1},
        request_id="strip-booking",
    )

    assert result.itinerary is not None
    day = result.itinerary.days[0]
    assert [item.name for item in day.items] == ["故宫"]
    assert day.cost_estimate == 80
    assert result.itinerary.total_cost_estimate == 80
    history = result.validation_history[0]
    assert "fabricated_booking" in history["detected_codes"]
    assert history["stripped"]
    assert history["passed"]
    cleanup_progress(result.request_id)


@pytest.mark.asyncio
async def test_budget_error_triggers_targeted_revision_and_converges():
    expensive = _itinerary_json(cost=500)
    affordable = _itinerary_json(cost=100)
    llm = _LLM([expensive, affordable])
    result = await _planner(llm).run(
        "北京一天，预算300",
        accumulated_params={"dest": "北京", "days": 1, "budget_cny": 300},
        request_id="budget-revise",
    )

    assert result.itinerary is not None
    assert result.itinerary.total_cost_estimate == 100
    assert len(llm.prompts) == 2
    assert "budget_exceeded" in llm.prompts[1]
    assert "定向修订" in llm.prompts[1]
    assert [(row["round"], row["passed"]) for row in result.validation_history] == [
        (0, False),
        (1, True),
    ]
    assert result.validation_history[0]["error_codes"] == ["budget_exceeded"]
    cleanup_progress(result.request_id)


@pytest.mark.asyncio
async def test_no_progress_and_revision_limit_stop_retrying(monkeypatch):
    no_source = _itinerary_json(items=[{
        "type": "poi", "name": "故宫", "time": "09:00", "duration_min": 120,
        "cost": 80, "lat": 39.9163, "lng": 116.3972, "source": "",
        "description": "上午游故宫。",
    }])
    llm = _LLM([no_source])
    result = await _planner(llm).run(
        "北京一天",
        accumulated_params={"dest": "北京", "days": 1},
        request_id="no-progress",
    )
    assert len(llm.prompts) == 2
    assert result.itinerary is not None and result.itinerary.status == "partial"
    assert len(result.validation_history) == 2
    assert any("无进展" in error for error in result.errors)
    cleanup_progress(result.request_id)

    from src.agent.planner import config

    monkeypatch.setattr(config, "MAX_REVISION_ROUNDS", 1)
    llm = _LLM([_itinerary_json(cost=500), no_source])
    result = await _planner(llm).run(
        "北京一天，预算300",
        accumulated_params={"dest": "北京", "days": 1, "budget_cny": 300},
        request_id="max-rounds",
    )
    assert len(llm.prompts) == 2
    assert len(result.validation_history) == 2
    assert any("修订上限" in error for error in result.errors)
    cleanup_progress(result.request_id)


@pytest.mark.asyncio
async def test_reask_returns_incomplete_param_result_with_field():
    wrong_days = json.dumps({
        "title": "空行程",
        "total_cost_estimate": 0,
        "days": [],
    }, ensure_ascii=False)
    llm = _LLM([wrong_days])
    result = await _planner(llm).run(
        "北京两天",
        accumulated_params={"dest": "北京", "days": 2},
        request_id="reask",
    )
    assert len(llm.prompts) == 1
    assert result.param_result is not None
    assert not result.param_result.complete
    assert result.param_result.field == "days"
    assert "出行天数" in result.param_result.reply
    assert result.itinerary is not None
    cleanup_progress(result.request_id)


@pytest.mark.asyncio
async def test_locked_item_is_passed_to_prompt_and_validation():
    state = TravelState()
    add_lock(state, "hotel", "新宿酒店", detail={"nights": 2})
    llm = _LLM([
        _itinerary_json(),
        _itinerary_json(
            cost=0,
            items=[{
                "type": "stay", "name": "新宿酒店", "time": "18:00",
                "cost": 0, "lat": 35.69, "lng": 139.7,
                "source": "confirmed:hotel", "description": "已确认住宿。",
            }],
        ),
    ])
    result = await _planner(llm).run(
        "东京一天",
        accumulated_params={"dest": "东京", "days": 1},
        travel_state=state,
        request_id="locked-items",
    )
    assert "新宿酒店" in llm.prompts[0]
    assert result.validation_history[0]["error_codes"] == ["locked_item_dropped"]
    assert result.validation_history[1]["passed"]
    assert result.itinerary is not None
    assert result.itinerary.days[0].items[0].source == "confirmed:hotel"
    cleanup_progress(result.request_id)


@pytest.mark.asyncio
async def test_json_dict_travel_state_is_normalized_and_preserves_locks():
    state = TravelState()
    add_lock(state, "hotel", "新宿酒店", detail={"nights": 2})
    json_state = state.model_dump(mode="json")
    llm = _LLM([
        _itinerary_json(),
        _itinerary_json(
            cost=0,
            items=[{
                "type": "stay", "name": "新宿酒店", "time": "18:00",
                "cost": 0, "lat": 35.69, "lng": 139.7,
                "source": "confirmed:hotel", "description": "已确认住宿。",
            }],
        ),
    ])

    result = await _planner(llm).run(
        "东京一天",
        accumulated_params={"dest": "东京", "days": 1},
        travel_state=json_state,
        request_id="dict-locked-items",
    )

    assert "新宿酒店" in llm.prompts[0]
    assert result.validation_history[0]["error_codes"] == ["locked_item_dropped"]
    assert result.validation_history[1]["passed"]
    assert result.itinerary is not None
    assert result.travel_state is not None
    assert [lock.name for lock in result.travel_state.locked_items] == ["新宿酒店"]
    cleanup_progress(result.request_id)


def test_locked_items_is_container_safe_and_does_not_drop_invalid_locks():
    state = TravelState()
    add_lock(state, "hotel", "新宿酒店")

    locks = _locked_items(MappingProxyType(state.model_dump(mode="json")))

    assert locks is not None
    assert [lock.name for lock in locks] == ["新宿酒店"]
    assert _locked_items(None) is None
    with pytest.raises(ValueError):
        _locked_items(MappingProxyType({"locked_items": [{"kind": "hotel"}]}))


@pytest.mark.asyncio
@pytest.mark.parametrize("as_json_string", [False, True])
async def test_agent_trip_planner_boundary_normalizes_state_before_run_and_snapshot(
    as_json_string,
):
    from src.agent.loop import AgentConfig, AgentRunner
    from src.agent.planner import PlannerResult
    from src.agent.subagents import DELEGATE_SPECS
    from src.models import DayPlan, Itinerary
    from src.plugin_host.outcome import ToolStatus

    checkpoint_holder: dict[str, Any] = {}

    class CapturingPlanner:
        async def run(self, query, **kwargs):
            self.travel_state = kwargs["travel_state"]
            self.snapshot = copy.deepcopy(checkpoint_holder)
            return PlannerResult(
                request_id=kwargs["request_id"],
                raw_query=query,
                itinerary=Itinerary(title="东京一日", days=[DayPlan(day_index=1, theme="浅草")]),
                travel_state=self.travel_state,
            )

    planner = CapturingPlanner()
    runner = AgentRunner(
        llm=object(),
        host=object(),
        config=AgentConfig(max_steps=1),
        planner_factory=lambda: planner,
    )
    state = TravelState()
    add_lock(state, "hotel", "新宿酒店", detail={"nights": 2})
    raw_state: Any = state.model_dump(mode="json")
    if as_json_string:
        raw_state = json.dumps(raw_state, ensure_ascii=False)

    outcome, emitted = await runner._run_trip_planner(
        DELEGATE_SPECS["trip_planner"],
        {"request": "东京一天", "constraints": {"dest": "东京", "days": 1}},
        {"travel_state": raw_state, "planner_checkpoint": checkpoint_holder},
        "delegate-planner",
    )

    assert outcome.status is ToolStatus.OK
    assert planner.travel_state.locked_items[0].name == "新宿酒店"
    assert planner.snapshot["travel_state"]["locked_items"][0]["name"] == "新宿酒店"
    assert isinstance(planner.snapshot["travel_state"]["dest"], dict)
    assert any(event == "artifact" for event, _ in emitted)


@pytest.mark.asyncio
async def test_agent_trip_planner_reads_missing_from_a_dict_result_state():
    from src.agent.loop import AgentConfig, AgentRunner
    from src.agent.subagents import DELEGATE_SPECS
    from src.models import ParamResult
    from src.plugin_host.outcome import ToolStatus

    class IncompletePlanner:
        async def run(self, _query, **_kwargs):
            return SimpleNamespace(
                param_result=ParamResult(complete=False, reply="请问哪天出发？"),
                travel_state={
                    "missing": [{
                        "field": "start_date",
                        "question": "请问哪天出发？",
                        "blocking": True,
                    }],
                },
            )

    runner = AgentRunner(
        llm=object(),
        host=object(),
        config=AgentConfig(max_steps=1),
        planner_factory=lambda: IncompletePlanner(),
    )
    outcome, _ = await runner._run_trip_planner(
        DELEGATE_SPECS["trip_planner"],
        {"request": "排行程", "constraints": {"dest": "东京", "days": 1}},
        {"travel_state": TravelState().model_dump(mode="json")},
        "delegate-planner",
    )

    assert outcome.status is ToolStatus.DENIED
    assert outcome.extra["need_input"]["field"] == "start_date"


@pytest.mark.asyncio
async def test_disable_thinking_reaches_created_llm(monkeypatch):
    created: list[bool] = []
    fake_llm = _LLM([_itinerary_json()])

    class CapturingLLM:
        def __init__(self, *, disable_thinking: bool):
            created.append(disable_thinking)
            self.inner = fake_llm

        async def chat_json(self, system, user):
            return await self.inner.chat_json(system, user)

    monkeypatch.setattr("src.agent.planner.service.LLM", CapturingLLM)
    planner = HostTripPlanner(
        disable_thinking=True,
        provider_factory=lambda: _Provider(),
        guide_search=_guides,
    )
    result = await planner.run(
        "北京一天",
        accumulated_params={"dest": "北京", "days": 1},
        request_id="thinking-flag",
    )
    assert result.itinerary is not None
    assert created == [True]
    cleanup_progress(result.request_id)


@pytest.mark.asyncio
async def test_progress_tracks_all_four_steps():
    result = await _planner(_LLM([_itinerary_json()])).run(
        "北京一天",
        accumulated_params={"dest": "北京", "days": 1},
        request_id="planner-progress",
    )
    progress = get_progress(result.request_id)
    assert progress is not None
    assert len(progress) == 4
    assert [step["status"] for step in progress] == ["done"] * 4
    assert all(step["thinking"] for step in progress)
    cleanup_progress(result.request_id)


# ---------------------------------------------------------------------------
# checkpoint / resume
# ---------------------------------------------------------------------------


class _BlockingLLM:
    def __init__(self, started: asyncio.Event):
        self.started = started

    async def chat_json(self, system: str, user: str):
        self.started.set()
        await asyncio.sleep(60)


@pytest.mark.asyncio
async def test_cancelled_run_resumes_from_original_request_and_cleans_up():
    started = asyncio.Event()
    first = HostTripPlanner(
        llm=_BlockingLLM(started),
        provider_factory=lambda: _Provider(),
        guide_search=_guides,
    )
    task = asyncio.create_task(first.run(
        "北京一天",
        accumulated_params={"dest": "北京", "days": 1},
        request_id="checkpoint-first",
        thread_id="planner-checkpoint-once",
    ))
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    cleanup_progress("checkpoint-first")

    llm = _LLM([_itinerary_json()])
    resumed = await _planner(llm).resume(
        thread_id="planner-checkpoint-once",
        note="加入亲子活动",
        request_id="checkpoint-resume",
    )
    assert resumed.itinerary is not None
    assert llm.prompts[0].count("用户补充：加入亲子活动") == 1
    with pytest.raises(PlannerCheckpointMissing):
        await _planner(llm).resume(thread_id="planner-checkpoint-once")
    cleanup_progress("checkpoint-resume")


@pytest.mark.asyncio
async def test_repeated_note_is_not_appended_twice_after_second_pause():
    started = asyncio.Event()
    task = asyncio.create_task(_planner(_BlockingLLM(started)).run(
        "北京三天",
        accumulated_params={"dest": "北京", "days": 1},
        request_id="note-first",
        thread_id="planner-checkpoint-note",
    ))
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    cleanup_progress("note-first")

    started.clear()
    second = asyncio.create_task(_planner(_BlockingLLM(started)).resume(
        thread_id="planner-checkpoint-note",
        note="加入亲子活动",
        request_id="note-second",
    ))
    await asyncio.wait_for(started.wait(), 2)
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second
    cleanup_progress("note-second")

    llm = _LLM([_itinerary_json()])
    result = await _planner(llm).resume(
        thread_id="planner-checkpoint-note",
        note="加入亲子活动",
        request_id="note-third",
    )
    assert result.itinerary is not None
    assert llm.prompts[0].count("用户补充：加入亲子活动") == 1
    cleanup_progress("note-third")


@pytest.mark.asyncio
async def test_unknown_checkpoint_raises():
    with pytest.raises(PlannerCheckpointMissing):
        await _planner(_LLM([_itinerary_json()])).resume(thread_id="missing-thread")

