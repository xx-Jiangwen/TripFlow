from __future__ import annotations

import asyncio
import copy
import json
import uuid
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from src.agent.loop import AgentConfig, AgentRunner
from src.agent.route_plan import (
    RouteDraft,
    build_candidates,
    next_question,
    parse_answer,
    query_plan,
)
from src.agent.subagents import DELEGATE_SPECS
from src.agent.router import get_agent_runner, get_conversation_store
from src.agent.store import MySQLConversationStore
from src.agent.transcript import TurnRecorder
from src.api import app
from src.plugin_host.outcome import Artifact, ToolOutcome, ToolStatus, failure
from src.trips.errors import NotFound
from src.trips.router import get_principal
from tests.agent_fakes import MemoryStore, ScriptedLLM, parse_sse

TODAY = date(2027, 9, 30)
HEADERS = {"X-Requested-With": "XMLHttpRequest"}

MOCK_FLIGHT = "flight_hotel_mock__search_flights"
MOCK_HOTEL = "flight_hotel_mock__search_hotels"
TIANYI_FLIGHT = "tianyi_travel__check_flight"
TIANYI_HOTEL = "tianyi_travel__check_hotel"
TIANYI_TRAIN = "tianyi_travel__check_train"
GUIDE = "guide_search__search_guides"


def _entry(name: str) -> SimpleNamespace:
    plugin = name.split("__", 1)[0]

    def schema() -> dict[str, Any]:
        return {
            "type": "function",
            "function": {"name": name, "parameters": {"type": "object"}},
        }

    return SimpleNamespace(
        name=name,
        plugin=plugin,
        display_name=name,
        spec=SimpleNamespace(idempotent=True),
        openai_schema=schema,
    )


class RouteResumeHost:
    """Cache-aware deterministic transport host used by the resume tests."""

    def __init__(
        self,
        *,
        real_tianyi: bool = False,
        all_flights: ToolStatus | None = None,
        flight_status: dict[tuple[str, str, str], ToolStatus] | None = None,
        flight_once: dict[tuple[str, str, str], ToolStatus] | None = None,
        hotel_status: dict[tuple[str, str, str], ToolStatus] | None = None,
        hotel_once: dict[tuple[str, str, str], ToolStatus] | None = None,
        train_status: ToolStatus | None = None,
    ):
        self.real_tianyi = real_tianyi
        self.all_flights = all_flights
        self.flight_status = dict(flight_status or {})
        self.flight_once = dict(flight_once or {})
        self.hotel_status = dict(hotel_status or {})
        self.hotel_once = dict(hotel_once or {})
        self.train_status = train_status
        self.cache: dict[tuple[str, str], ToolOutcome] = {}
        self.calls: list[dict[str, Any]] = []
        self.effective: list[dict[str, Any]] = []

    async def tools_for_async(self, mount: str, user_id: str | None = None):
        if mount == "main":
            return []
        if mount == "research":
            return [_entry(GUIDE)]
        if mount != "transport":
            return []
        if self.real_tianyi:
            return [_entry(TIANYI_FLIGHT), _entry(TIANYI_HOTEL), _entry(TIANYI_TRAIN)]
        return [_entry(MOCK_FLIGHT), _entry(MOCK_HOTEL), _entry(TIANYI_TRAIN)]

    def entry(self, name: str):
        return _entry(name) if "__" in name else None

    @staticmethod
    def _flight_key(args: dict[str, Any]) -> tuple[str, str, str]:
        return (
            str(args.get("origin") or args.get("ori_cityname")),
            str(args.get("dest") or args.get("des_cityname")),
            str(args["date"]),
        )

    @staticmethod
    def _hotel_key(args: dict[str, Any]) -> tuple[str, str, str]:
        return (
            str(args.get("city") or args.get("cityname")),
            str(args.get("checkin") or args.get("datein")),
            str(args.get("checkout") or args.get("dateout")),
        )

    @staticmethod
    def _flight_price(origin: str, dest: str) -> int:
        return 300 + 10 * (len(origin) + len(dest))

    def _flight_outcome(self, args: dict[str, Any]) -> ToolOutcome:
        key = self._flight_key(args)
        status = self.flight_once.pop(
            key, self.flight_status.get(key, self.all_flights),
        )
        if status is not None:
            return failure(status, "机票查询失败")
        origin, dest, travel_date = key
        price = self._flight_price(origin, dest)
        if self.real_tianyi:
            itinerary = {
                "detailUrl": f"https://example.test/flight/{price}",
                "flightSegments": [{
                    "duration": 120,
                    "flightList": [{
                        "carrierCode": "CA",
                        "flightNo": "100",
                        "takeoffTime": f"{travel_date} 08:00",
                        "arriveTime": f"{travel_date} 10:00",
                        "depAirportName": origin,
                        "arrAirportName": dest,
                    }],
                }],
                "priceList": [{"cabinName": "经济舱", "totalSalePrice": price}],
            }
            return ToolOutcome(
                ToolStatus.OK,
                "航班结果已展示",
                artifact=Artifact(
                    id=f"real-flight-{dest}",
                    renderer="markdown",
                    title="天翼出行 · 查机票",
                    data={"data": {
                        "ai_flightDate": travel_date,
                        "carrierInfos": [{
                            "carrierCode": "CA",
                            "carrierShortName": "国航",
                        }],
                        "tripList": [{"flightItineraryList": [itinerary]}],
                    }},
                    provenance={
                        "plugin": "tianyi-travel",
                        "tool": "check_flight",
                    },
                ),
            )
        return ToolOutcome(
            ToolStatus.OK,
            "航班结果已展示",
            artifact=Artifact(
                id=f"mock-flight-{dest}",
                renderer="flight-list",
                title="演示航班",
                data={"flights": [{
                    "airline": "测试航空 CA100",
                    "price_cny": price,
                    "depart": "08:00",
                    "arrive": "10:00",
                    "origin": origin,
                    "dest": dest,
                    "duration_min": 120,
                }]},
                provenance={
                    "plugin": "flight-hotel-mock",
                    "tool": "search_flights",
                    "demo": True,
                },
            ),
        )

    def _hotel_outcome(self, args: dict[str, Any]) -> ToolOutcome:
        key = self._hotel_key(args)
        status = self.hotel_once.pop(key, self.hotel_status.get(key))
        if status is not None:
            return failure(status, "酒店查询失败")
        city = key[0]
        price = 200
        if self.real_tianyi:
            return ToolOutcome(
                ToolStatus.OK,
                "酒店结果已展示",
                artifact=Artifact(
                    id=f"real-hotel-{city}",
                    renderer="markdown",
                    title="天翼出行 · 查酒店",
                    data={"data": {"hotelList": [{
                        "hotelName": f"{city}酒店",
                        "memberLowestRoomPrice": price,
                    }]}},
                    provenance={
                        "plugin": "tianyi-travel",
                        "tool": "check_hotel",
                    },
                ),
            )
        return ToolOutcome(
            ToolStatus.OK,
            "酒店结果已展示",
            artifact=Artifact(
                id=f"mock-hotel-{city}",
                renderer="hotel-list",
                title="演示酒店",
                data={"hotels": [{
                    "name": f"{city}酒店",
                    "price_cny_per_night": price,
                    "rating": 4.5,
                    "area": city,
                }]},
                provenance={
                    "plugin": "flight-hotel-mock",
                    "tool": "search_hotels",
                    "demo": True,
                },
            ),
        )

    def _train_outcome(self, args: dict[str, Any]) -> ToolOutcome:
        if self.train_status is not None:
            return failure(self.train_status, "火车查询失败")
        return ToolOutcome(
            ToolStatus.OK,
            "火车结果已展示",
            artifact=Artifact(
                id="train-result",
                renderer="markdown",
                title="天翼出行 · 查火车",
                data={"trainList": [{
                    "trainCode": "G123",
                    "depStationName": args["ori_cityname"],
                    "arrStationName": args["des_cityname"],
                    "depTime": f"{args['date']} 08:00",
                    "arrTime": f"{args['date']} 10:00",
                    "durationMin": 120,
                    "detailUrl": "https://example.test/train/G123",
                    "seatList": [
                        {"seatName": "一等座", "price": 932},
                        {"seatName": "二等座", "price": 553},
                    ],
                }]},
                provenance={
                    "plugin": "tianyi-travel",
                    "tool": "check_train",
                },
            ),
        )

    async def call(
        self,
        name: str,
        args: dict[str, Any],
        *,
        mount: str,
        refresh: bool = False,
        **kwargs: Any,
    ):
        record = {
            "name": name,
            "args": copy.deepcopy(args),
            "mount": mount,
            "refresh": bool(refresh),
        }
        self.calls.append(record)
        cache_key = (name, json.dumps(args, sort_keys=True, ensure_ascii=False))
        if not refresh and cache_key in self.cache:
            cached = copy.deepcopy(self.cache[cache_key])
            if cached.artifact is not None:
                cached.artifact.provenance = {
                    **cached.artifact.provenance,
                    "cached": True,
                }
            return cached
        self.effective.append(copy.deepcopy(record))
        if name in {MOCK_FLIGHT, TIANYI_FLIGHT}:
            outcome = self._flight_outcome(args)
        elif name in {MOCK_HOTEL, TIANYI_HOTEL}:
            outcome = self._hotel_outcome(args)
        elif name == TIANYI_TRAIN:
            outcome = self._train_outcome(args)
        elif name == GUIDE:
            city = str(args["city"])
            outcome = ToolOutcome(
                ToolStatus.OK,
                "攻略结果",
                artifact=Artifact(
                    id=f"guide-{city}",
                    renderer="markdown",
                    title=f"{city}攻略",
                    data={
                        "snapshot_date": "2027-09-01",
                        "guides": [{
                            "title": f"{city}路线笔记",
                            "author": "测试作者",
                            "url": f"https://example.test/{city}",
                            "likes": 12,
                            "snippet": "笔记摘要",
                        }],
                    },
                    provenance={
                        "plugin": "guide-search",
                        "tool": "search_guides",
                    },
                ),
            )
        else:
            raise AssertionError(name)
        self.cache[cache_key] = copy.deepcopy(outcome)
        return outcome


def _one_city_draft(**updates: Any) -> RouteDraft:
    values = {
        "origin": "成都",
        "destinations": ["北京"],
        "days_total": 2,
        "start_date": "2027-10-01",
        "preferences": "经典景点",
        "days_per_city": [2],
        "party_confirmed": True,
    }
    values.update(updates)
    return RouteDraft.model_validate(values)


def _resume_runner(monkeypatch) -> AgentRunner:
    return AgentRunner(ScriptedLLM([]), RouteResumeHost(), AgentConfig())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pending", "answer_to", "feedback"),
    [
        (
            "date_range",
            "route_date_range",
            "没认出出发和返程日期，请按「1月10日出发，1月15日返程」输入或用日历选择",
        ),
        (
            "start_date",
            "route_start_date",
            "没认出出发日期，请按「1月10日」输入或用日历选择",
        ),
        (
            "end_date",
            "route_end_date",
            "没认出返程日期，请按「1月15日」输入或用日历选择",
        ),
    ],
)
async def test_card_date_answer_that_cannot_be_parsed_retries_the_route_draft(
    monkeypatch, pending, answer_to, feedback,
):
    draft = _one_city_draft(
        days_total=2 if pending == "start_date" else None,
        start_date=date(2027, 10, 1) if pending == "end_date" else None,
        pending=pending,
    )
    context = {
        "today": TODAY,
        "user_text": "完全没认出这个日期",
        "answer_to": answer_to,
        "route_draft": draft.model_dump(mode="json"),
    }

    call = await _resume_runner(monkeypatch)._route_resume_call(context)

    assert call is not None
    assert call["name"] == "delegate_route_planner"
    constraints = json.loads(call["arguments"])["constraints"]
    assert constraints["pending"] is None
    assert constraints["date_error"] == feedback
    assert context["route_draft"]["pending"] is None
    assert context["route_draft"]["date_error"] == feedback
    question = next_question(RouteDraft.model_validate(constraints), TODAY)
    assert question is not None
    prefix = {
        "date_range": "哪天出发、哪天返程？",
        "start_date": "哪天出发？",
        "end_date": "哪天返程？",
    }[pending]
    assert question.question == f"{prefix}{feedback}。"
    assert "请重新选择" not in question.question


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pending", "answer_to"),
    [
        ("date_range", None),
        ("date_range", "route_start_date"),
        ("origin", "route_start_date"),
    ],
)
async def test_unparsed_answer_without_matching_target_keeps_existing_reset(
    monkeypatch, pending, answer_to,
):
    draft = _one_city_draft(
        origin=None if pending == "origin" else "成都",
        destinations=["北京"] if pending == "origin" else ["北京"],
        days_total=None,
        start_date=None,
        pending=pending,
    )
    context = {
        "today": TODAY,
        "user_text": "完全没认出这个答案",
        "route_draft": draft.model_dump(mode="json"),
    }
    if answer_to is not None:
        context["answer_to"] = answer_to

    call = await _resume_runner(monkeypatch)._route_resume_call(context)

    assert call is None
    assert context["route_draft"] is None


@pytest.mark.asyncio
async def test_card_date_answer_with_one_date_keeps_existing_incomplete_range_feedback(
    monkeypatch,
):
    draft = _one_city_draft(
        days_total=None,
        start_date=None,
        pending="date_range",
    )
    context = {
        "today": TODAY,
        "user_text": "明天去，返程还没想好",
        "answer_to": "route_date_range",
        "route_draft": draft.model_dump(mode="json"),
    }

    call = await _resume_runner(monkeypatch)._route_resume_call(context)

    assert call is not None
    constraints = json.loads(call["arguments"])["constraints"]
    assert constraints["pending"] is None
    assert constraints["date_error"] == "只认出了出发日期 10月1日，还缺返程日期"


@pytest.mark.asyncio
async def test_card_date_answer_with_invalid_token_names_the_bad_date(
    monkeypatch,
):
    draft = _one_city_draft(days_total=None, start_date=None, pending="date_range")
    context = {
        "today": TODAY,
        "user_text": "12月22号出发 32号回来",
        "answer_to": "route_date_range",
        "route_draft": draft.model_dump(mode="json"),
    }

    call = await _resume_runner(monkeypatch)._route_resume_call(context)

    assert call is not None
    constraints = json.loads(call["arguments"])["constraints"]
    assert constraints["date_error"] == "「32号」不是有效日期，请重新输入"
    assert context["route_answer_feedback"] == "「32号」不是有效日期，请重新输入"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pending", "answer_to", "feedback"),
    [
        ("origin", "route_origin", "没认出出发城市，请直接输入城市名"),
        ("destinations", "route_destinations", "没认出目的地城市，请直接输入城市名"),
        ("too_many", "route_too_many", "没认出目的地城市，请直接输入城市名"),
        ("days_total", "route_days_total", "没认出要玩几天，请直接告诉我天数，例如「5 天」"),
        ("too_few_days", "route_too_few_days", "没认出要玩几天，请直接告诉我天数，例如「5 天」"),
        (
            "days_per_city",
            "route_days_per_city",
            "没认出每个城市各玩几天，请点上面的选项，或按「北京 3 天｜上海 2 天」输入",
        ),
        ("days_mismatch", "route_days_mismatch", "没认出要按几天分配，请点上面的选项"),
        ("leg", "route_leg", "没认出这条要怎么处理，请点上面的选项"),
        ("hotel", "route_hotel", "没认出这条要怎么处理，请点上面的选项"),
    ],
)
async def test_unparsed_card_answer_preserves_every_route_question(
    monkeypatch, pending, answer_to, feedback,
):
    draft = _one_city_draft(pending=pending)
    context = {
        "today": TODAY,
        "user_text": "完全没认出这个回答",
        "answer_to": answer_to,
        "route_draft": draft.model_dump(mode="json"),
    }

    call = await _resume_runner(monkeypatch)._route_resume_call(context)

    assert call is not None
    constraints = json.loads(call["arguments"])["constraints"]
    assert constraints["pending"] is None
    assert constraints["answer_error"] == feedback
    assert constraints["date_error"] is None
    assert context["route_answer_feedback"] == feedback


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("draft", "text", "answer_to", "feedback"),
    [
        (
            _one_city_draft(origin=None, days_total=None, start_date=None, pending="origin"),
            "不知道",
            "route_origin",
            "没认出出发城市，请直接输入城市名",
        ),
        (
            _one_city_draft(days_total=None, start_date=None, pending="date_range"),
            "12月22号出发 32号回来",
            "route_date_range",
            "「32号」不是有效日期，请重新输入",
        ),
        (
            _one_city_draft(days_total=None, start_date=None, pending="date_range"),
            "2027-10-05 至 2027-10-01",
            "route_date_range",
            "返程日期不能早于出发日期",
        ),
        (
            _one_city_draft(days_total=None, start_date=None, pending="date_range"),
            "2027-10-15返程",
            "route_date_range",
            "只认出了返程日期 10月15日，还缺出发日期",
        ),
        (
            _one_city_draft(days_total=None, start_date=None, pending="date_range"),
            "2027年2月30日出发，2027年3月2日回来",
            "route_date_range",
            "「2027年2月30日」不是有效日期，请重新输入",
        ),
    ],
)
async def test_route_retry_emits_host_explanation_before_need_input(
    draft, text, answer_to, feedback,
):
    host = RouteResumeHost()
    llm = ScriptedLLM([])
    runner = AgentRunner(llm, host, AgentConfig())
    recorder = TurnRecorder()
    context = {
        "user_id": "route-feedback",
        "conversation_id": "route-feedback",
        "today": TODAY,
        "user_text": text,
        "answer_to": answer_to,
        "route_draft": draft.model_dump(mode="json"),
    }

    events = [
        item async for item in runner.run(
            [
                {"role": "system", "content": "s"},
                {"role": "user", "content": text},
            ],
            recorder,
            context=context,
        )
    ]
    names = [name for name, _ in events]
    text_index = names.index("text_delta")
    need_index = names.index("need_input")
    explanation = "".join(
        str(data.get("delta") or "")
        for name, data in events
        if name == "text_delta" and data.get("agent") == "host"
    )

    assert text_index < need_index
    assert explanation == feedback + "。"
    assert recorder.full_text == feedback + "。"
    assert llm.calls == []


@pytest.mark.asyncio
async def test_preferences_date_change_persists_dates_and_reasks_preferences(monkeypatch):
    draft = RouteDraft.model_validate({
        "origin": "成都",
        "destinations": ["北京", "上海", "广州"],
        "days_total": 10,
        "start_date": "2027-12-21",
        "pending": "preferences",
    })
    context = {
        "today": date(2026, 12, 23),
        "user_text": "等等我要改成29号回来",
        "answer_to": "route_preferences",
        "route_draft": draft.model_dump(mode="json"),
    }

    call = await _resume_runner(monkeypatch)._route_resume_call(context)

    assert call is not None
    constraints = json.loads(call["arguments"])["constraints"]
    assert constraints["start_date"] == "2027-12-21"
    assert constraints["end_date"] == "2027-12-29"
    assert constraints["days_total"] == 9
    assert constraints["pending"] is None
    assert constraints["preferences"] is None
    assert context["route_answer_feedback"] == "已把返程日期改为 2027年12月29日，行程共 9 天"
    question = next_question(
        RouteDraft.model_validate(constraints),
        date(2026, 12, 23),
    )
    assert question is not None
    assert question.kind == "preferences"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "feedback"),
    [
        ("改成2月30号回来", "「2月30号」不是有效日期，请重新输入"),
        ("改成20号回来", "返程日期不能早于出发日期"),
        (
            "改成29号",
            "没认出要改出发日期还是返程日期，请重新输入，"
            "例如「改成29号回来」或「改成25号出发」",
        ),
    ],
)
async def test_invalid_preferences_date_change_keeps_preferences_question(
    monkeypatch, text, feedback,
):
    draft = RouteDraft.model_validate({
        "origin": "成都",
        "destinations": ["北京", "上海", "广州"],
        "days_total": 10,
        "start_date": "2027-12-21",
        "pending": "preferences",
    })
    context = {
        "today": date(2026, 12, 23),
        "user_text": text,
        "answer_to": "route_preferences",
        "route_draft": draft.model_dump(mode="json"),
    }

    call = await _resume_runner(monkeypatch)._route_resume_call(context)

    assert call is not None
    constraints = json.loads(call["arguments"])["constraints"]
    assert constraints["pending"] is None
    assert constraints["preferences"] is None
    assert constraints["answer_error"] == feedback
    assert constraints["date_error"] is None
    assert constraints["start_date"] == "2027-12-21"
    assert constraints["end_date"] == "2027-12-30"
    assert context["route_answer_feedback"] == feedback
    question = next_question(
        RouteDraft.model_validate(constraints),
        date(2026, 12, 23),
    )
    assert question is not None
    assert question.kind == "preferences"
    assert feedback in question.question


@pytest.mark.asyncio
async def test_route_date_change_from_preferences_emits_explanation_then_need_input():
    host = RouteResumeHost()
    llm = ScriptedLLM([])
    runner = AgentRunner(llm, host, AgentConfig())
    draft = RouteDraft.model_validate({
        "origin": "成都",
        "destinations": ["北京", "上海", "广州"],
        "days_total": 10,
        "start_date": "2027-12-21",
        "pending": "preferences",
    })
    context = {
        "user_id": "route-date-change",
        "conversation_id": "route-date-change",
        "today": date(2026, 12, 23),
        "user_text": "等等我要改成29号回来",
        "answer_to": "route_preferences",
        "route_draft": draft.model_dump(mode="json"),
    }

    events = [
        item async for item in runner.run(
            [
                {"role": "system", "content": "s"},
                {"role": "user", "content": context["user_text"]},
            ],
            TurnRecorder(),
            context=context,
        )
    ]
    names = [name for name, _ in events]
    text_index = names.index("text_delta")
    need_index = names.index("need_input")
    explanation = "".join(
        str(data.get("delta") or "")
        for name, data in events
        if name == "text_delta" and data.get("agent") == "host"
    )
    need = dict(events)["need_input"]

    assert text_index < need_index
    assert explanation == "已把返程日期改为 2027年12月29日，行程共 9 天。"
    assert need["field"] == "route_preferences"
    assert need["question"] == "这次更想怎么玩？"
    assert context["route_draft"]["start_date"] == "2027-12-21"
    assert context["route_draft"]["end_date"] == "2027-12-29"
    assert context["route_draft"]["days_total"] == 9
    assert context["route_draft"]["preferences"] is None
    assert context["route_draft"]["pending"] == "preferences"
    assert llm.calls == []


@pytest.mark.parametrize(
    ("pending", "answer_to", "text", "expected"),
    [
        (
            "origin",
            "route_origin",
            "未知市",
            "暂不支持「未知市」作为出发地，请换一个城市",
        ),
        (
            "destinations",
            "route_destinations",
            "未知市",
            "暂不支持「未知市」作为目的地，请换一个城市",
        ),
        (
            "origin",
            "route_origin",
            "完全没认出这个回答",
            "没认出出发城市，请直接输入城市名",
        ),
        (
            "destinations",
            "route_destinations",
            "北京",
            "没认出目的地，请直接输入城市名",
        ),
        (
            "destinations",
            "route_destinations",
            "浙江省上海市",
            "暂不支持「浙江省上海市」作为目的地，请换一个城市",
        ),
        (
            "destinations",
            "route_destinations",
            "浙江省上海市和成都",
            "暂不支持「浙江省上海市」作为目的地，请换一个城市",
        ),
        (
            "origin",
            "route_origin",
            "从浙江省上海市出发",
            "暂不支持「浙江省上海市」作为出发地，请换一个城市",
        ),
    ],
)
def test_city_feedback_only_treats_explicit_city_suffixes_as_unsupported(
    pending, answer_to, text, expected,
):
    draft = _one_city_draft(pending=pending)

    assert AgentRunner._route_date_retry_feedback(
        draft, answer_to, text, TODAY,
    ) == expected


async def _invoke_planner(
    host: RouteResumeHost,
    draft: RouteDraft,
    *,
    refresh_keys: list[list[str]] | None = None,
    user_text: str = "比较路线",
    split_llm=None,
):
    runner = AgentRunner(
        ScriptedLLM([]),
        host,
        AgentConfig(),
        subagent_llms=(
            {"route_planner": split_llm}
            if split_llm is not None
            else None
        ),
    )
    saved: list[dict[str, Any] | None] = []

    async def save(value: dict[str, Any] | None) -> None:
        saved.append(copy.deepcopy(value))

    context = {
        "user_id": "route-user",
        "conversation_id": "route-conversation",
        "today": TODAY,
        "user_text": user_text,
        "route_draft": draft.model_dump(mode="json"),
        "route_refresh_keys": refresh_keys or [],
        "save_route_draft": save,
    }
    outcome, nested = await runner._run_route_planner(
        DELEGATE_SPECS["route_planner"],
        {
            "request": user_text,
            "constraints": draft.model_dump(mode="json"),
        },
        context,
        "route-parent",
    )
    return outcome, nested, saved


async def _answer(
    host: RouteResumeHost,
    draft: RouteDraft,
    text: str,
):
    answer = parse_answer(draft, text, TODAY)
    assert answer is not None, text
    merged, refresh = AgentRunner._merge_route_answer(draft, answer)
    outcome, nested, saved = await _invoke_planner(
        host,
        merged,
        refresh_keys=refresh,
        user_text=text,
    )
    assert saved and saved[-1] is not None
    return outcome, nested, RouteDraft.model_validate(saved[-1])


def _route_leg(card: dict[str, Any], key: str) -> dict[str, Any]:
    return next(
        leg
        for route in card["routes"]
        for leg in route["legs"]
        if leg["key"] == key
    )


def test_route_draft_parse_leg_answers_are_bounded_and_typed():
    draft = _one_city_draft(
        pending="leg",
        pending_leg="成都-北京-2027-10-01",
        pending_legs=["成都-北京-2027-10-01"],
    )
    user_price = parse_answer(draft, "¥800", TODAY)
    assert user_price["leg_overrides"]["成都-北京-2027-10-01"] == {
        "mode": "user",
        "price_cny": 800,
    }
    assert user_price["pending"] is None
    assert parse_answer(draft, "0", TODAY) is None
    assert parse_answer(draft, "50001", TODAY) is None
    retry = parse_answer(draft, "再查一次", TODAY)
    assert retry["refresh_keys"] == [[
        "flight", "成都", "北京", "2027-10-01",
    ]]
    skip = parse_answer(draft, "放弃含这一段的路线｜共有 1 条", TODAY)
    assert skip["leg_overrides"]["成都-北京-2027-10-01"] == {"mode": "skip"}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("800", 800),
        ("800元", 800),
        ("¥800", 800),
        ("大概800", 800),
        ("800左右", 800),
        ("价格是800", 800),
        ("那10月5日呢", None),
        ("10月5号", None),
        ("2个人", None),
    ],
)
def test_user_price_requires_the_whole_text_to_be_one_price(text, expected):
    key = "成都-北京-2027-10-01"
    draft = _one_city_draft(
        pending="leg",
        pending_leg=key,
        pending_legs=[key],
    )

    answer = parse_answer(draft, text, TODAY)

    if expected is None:
        assert answer is None
    else:
        assert answer["leg_overrides"][key] == {
            "mode": "user",
            "price_cny": expected,
        }


@pytest.mark.asyncio
async def test_route_draft_memory_store_is_owner_scoped():
    store = MemoryStore()
    turn = await store.begin_turn("owner-a", None, "比较路线")
    draft = {"origin": "成都", "pending": "start_date"}
    await store.set_route_draft("owner-a", turn.conversation_id, draft)
    assert await store.get_route_draft("owner-a", turn.conversation_id) == draft
    with pytest.raises(NotFound):
        await store.get_route_draft("owner-b", turn.conversation_id)
    with pytest.raises(NotFound):
        await store.clear_route_draft("owner-b", turn.conversation_id)
    await store.clear_route_draft("owner-a", turn.conversation_id)
    assert await store.get_route_draft("owner-a", turn.conversation_id) is None


@pytest.mark.asyncio
async def test_mysql_route_draft_round_trip_and_ownership(trip_pool):
    store = MySQLConversationStore(trip_pool)
    turn = await store.begin_turn("route-owner", None, "比较路线")
    draft = {
        "origin": "成都",
        "destinations": ["北京", "上海"],
        "pending": "start_date",
    }
    await store.set_route_draft(
        "route-owner", turn.conversation_id, draft,
        turn_index=turn.turn_index,
    )
    assert await store.get_route_draft("route-owner", turn.conversation_id) == draft
    with pytest.raises(NotFound):
        await store.get_route_draft("route-other", turn.conversation_id)
    with pytest.raises(NotFound):
        await store.clear_route_draft("route-other", turn.conversation_id)
    await store.clear_route_draft(
        "route-owner", turn.conversation_id,
        turn_index=turn.turn_index,
    )
    assert await store.get_route_draft("route-owner", turn.conversation_id) is None
    await store.clear_route_draft(
        "route-owner", turn.conversation_id,
        turn_index=turn.turn_index,
    )


@pytest.mark.asyncio
async def test_api_resumes_date_and_split_then_emits_route_card():
    store = MemoryStore()
    host = RouteResumeHost()
    runners = [
        AgentRunner(ScriptedLLM([]), host, AgentConfig(max_steps=4)),
        AgentRunner(ScriptedLLM([]), host, AgentConfig(max_steps=4)),
        AgentRunner(
            ScriptedLLM([]),
            host,
            AgentConfig(max_steps=4),
            subagent_llms={"route_planner": ScriptedLLM([json.dumps({
                "days": [2, 5, 3],
                "reasons": ["人文景点集中", "适合多留一天", "交通与美食兼顾"],
            }, ensure_ascii=False)])},
        ),
        AgentRunner(ScriptedLLM(["已生成路线对比。"]), host, AgentConfig(max_steps=4)),
        AgentRunner(ScriptedLLM(["已生成路线对比。"]), host, AgentConfig(max_steps=4)),
    ]
    app.dependency_overrides[get_principal] = lambda: "api-route-owner"
    app.dependency_overrides[get_conversation_store] = lambda: store
    app.dependency_overrides[get_agent_runner] = lambda: runners.pop(0)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            first = await client.post(
                "/api/agent/chat",
                json={"message": "我有10天假期，想去北京上海广州玩一下，成都出发"},
                headers=HEADERS,
            )
            first_events = parse_sse(first.text)
            sid = dict(first_events)["session"]["session_id"]
            assert dict(first_events)["need_input"]["field"] == "route_start_date"
            assert store.route_drafts[sid]["pending"] == "start_date"

            second = await client.post(
                "/api/agent/chat",
                json={"session_id": sid, "message": "2027-10-01"},
                headers=HEADERS,
            )
            second_events = parse_sse(second.text)
            preference = dict(second_events)["need_input"]
            assert preference["field"] == "route_preferences"
            assert preference["input_type"] == "text"
            assert preference["question"] == "这次更想怎么玩？"
            assert preference["options"][0] == "经典景点｜第一次去，标志性景点都想看"
            assert store.route_drafts[sid]["pending"] == "preferences"

            preference_reply = await client.post(
                "/api/agent/chat",
                json={"session_id": sid, "message": "人文历史｜博物馆、古迹、老街"},
                headers=HEADERS,
            )
            preference_events = parse_sse(preference_reply.text)
            need = dict(preference_events)["need_input"]
            assert need["field"] == "route_days_per_city"
            assert need["options"][0] == (
                "北京 2 天 · 上海 5 天 · 广州 3 天｜"
                "北京：人文景点集中；上海：适合多留一天；广州：交通与美食兼顾"
            )
            assert need["options"][1:] == [
                    "北京 3 天 · 上海 3 天 · 广州 4 天｜"
                    "按城市均分，多出的 1 天给最后一个城市",
                    "北京 4 天 · 上海 3 天 · 广州 3 天｜"
                    "按城市均分，多出的 1 天给第一个城市",
            ]
            assert store.route_drafts[sid]["preferences"] == "人文历史"
            assert store.route_drafts[sid]["pending"] == "days_per_city"

            split_answer = await client.post(
                "/api/agent/chat",
                json={"session_id": sid, "message": "3 3 4"},
                headers=HEADERS,
            )
            split_events = parse_sse(split_answer.text)
            party = dict(split_events)["need_input"]
            assert party["field"] == "route_party"
            assert party["input_type"] == "party"
            assert party["travelers"] == 1
            assert party["room_type"] == "大床房"
            assert party["max_travelers"] == 9
            assert party["room_types"] == ["大床房", "双床房", "家庭房", "三人间", "套房"]
            assert not [data for event, data in split_events if event == "artifact"]
            assert store.route_drafts[sid]["pending"] == "party"

            final = await client.post(
                "/api/agent/chat",
                json={"session_id": sid, "message": "同行 1 人 · 1 间大床房"},
                headers=HEADERS,
            )
            third_events = parse_sse(final.text)
            artifacts = [
                data for event, data in third_events if event == "artifact"
            ]
            assert artifacts
            assert len({item["id"] for item in artifacts}) == 1
            assert artifacts[-1]["renderer"] == "route-compare"
            assert len(artifacts[-1]["data"]["routes"]) == 6
            assert artifacts[-1]["data"]["request"]["preferences"] == "人文历史"
            assert artifacts[-1]["data"]["request"]["travelers"] == 1
            assert store.route_drafts[sid]["pending"] is None
            assert store.route_drafts[sid]["days_per_city"] == [3, 3, 4]
            assert store.route_drafts[sid]["party_confirmed"] is True
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_api_asks_date_range_reports_invalid_range_then_collects_dates_and_split():
    store = MemoryStore()
    host = RouteResumeHost()
    runners = [
        AgentRunner(ScriptedLLM([]), host, AgentConfig(max_steps=4)),
        AgentRunner(ScriptedLLM([]), host, AgentConfig(max_steps=4)),
        AgentRunner(ScriptedLLM([]), host, AgentConfig(max_steps=4)),
        AgentRunner(
            ScriptedLLM([]),
            host,
            AgentConfig(max_steps=4),
            subagent_llms={"route_planner": ScriptedLLM([json.dumps({
                "days": [4, 3, 3],
                "reasons": ["西湖山水", "古迹集中", "城市漫游"],
            }, ensure_ascii=False)])},
        ),
        AgentRunner(ScriptedLLM(["已生成路线对比。"]), host, AgentConfig(max_steps=4)),
        AgentRunner(ScriptedLLM(["已生成路线对比。"]), host, AgentConfig(max_steps=4)),
    ]
    app.dependency_overrides[get_principal] = lambda: "api-range-owner"
    app.dependency_overrides[get_conversation_store] = lambda: store
    app.dependency_overrides[get_agent_runner] = lambda: runners.pop(0)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            first = await client.post(
                "/api/agent/chat",
                json={"message": "从成都出发，想去杭州、南京、上海玩一下"},
                headers=HEADERS,
            )
            first_events = parse_sse(first.text)
            sid = dict(first_events)["session"]["session_id"]
            date_range = dict(first_events)["need_input"]
            host_today = date.today()
            assert date_range == {
                "question": "哪天出发、哪天返程？",
                "options": [],
                "field": "route_date_range",
                "input_type": "date_range",
                "min": host_today.isoformat(),
                "max": (host_today + timedelta(days=365)).isoformat(),
            }
            assert store.route_drafts[sid]["pending"] == "date_range"

            invalid = await client.post(
                "/api/agent/chat",
                json={
                    "session_id": sid,
                    "message": "2027-10-01 至 2027-11-01",
                },
                headers=HEADERS,
            )
            invalid_events = parse_sse(invalid.text)
            retry = dict(invalid_events)["need_input"]
            assert retry["field"] == "route_date_range"
            assert retry["input_type"] == "date_range"
            assert "超过了 30 天，请缩短" in retry["question"]
            assert store.route_drafts[sid]["start_date"] is None

            valid = await client.post(
                "/api/agent/chat",
                json={
                    "session_id": sid,
                    "message": "2027-10-01 至 2027-10-10",
                },
                headers=HEADERS,
            )
            valid_events = parse_sse(valid.text)
            preference = dict(valid_events)["need_input"]
            assert preference["field"] == "route_preferences"
            assert store.route_drafts[sid]["start_date"] == "2027-10-01"
            assert store.route_drafts[sid]["end_date"] == "2027-10-10"
            assert store.route_drafts[sid]["days_total"] == 10

            preference_reply = await client.post(
                "/api/agent/chat",
                json={"session_id": sid, "message": "自然风光，慢一点"},
                headers=HEADERS,
            )
            preference_events = parse_sse(preference_reply.text)
            split = dict(preference_events)["need_input"]
            assert split["field"] == "route_days_per_city"
            assert split["options"][0].startswith(
                "杭州 4 天 · 南京 3 天 · 上海 3 天｜杭州：西湖山水；南京：古迹集中",
            )
            assert store.route_drafts[sid]["preferences"] == "自然风光，慢一点"

            split_answer = await client.post(
                "/api/agent/chat",
                json={"session_id": sid, "message": "3 3 4"},
                headers=HEADERS,
            )
            split_events = parse_sse(split_answer.text)
            party = dict(split_events)["need_input"]
            assert party["field"] == "route_party"
            assert not [data for event, data in split_events if event == "artifact"]

            final = await client.post(
                "/api/agent/chat",
                json={"session_id": sid, "message": "同行 2 人 · 1 间双床房"},
                headers=HEADERS,
            )
            final_events = parse_sse(final.text)
            artifact = next(
                data for event, data in final_events if event == "artifact"
            )
            assert artifact["renderer"] == "route-compare"
            assert artifact["data"]["request"]["end_date"] == "2027-10-10"
            assert artifact["data"]["request"]["preferences"] == "自然风光，慢一点"
            assert artifact["data"]["request"]["travelers"] == 2
            assert artifact["data"]["request"]["room_type"] == "双床房"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_api_preferences_date_change_updates_route_draft_and_reasks_preferences():
    store = MemoryStore()
    host = RouteResumeHost()
    runners = [
        AgentRunner(ScriptedLLM([]), host, AgentConfig(max_steps=4)),
        AgentRunner(ScriptedLLM([]), host, AgentConfig(max_steps=4)),
        AgentRunner(ScriptedLLM([]), host, AgentConfig(max_steps=4)),
    ]
    today = date.today()
    start = date(today.year, 12, 21)
    if start < today:
        start = date(today.year + 1, 12, 21)
    original_end = date(start.year, 12, 30)
    changed_end = date(start.year, 12, 29)
    app.dependency_overrides[get_principal] = lambda: "api-pref-date-owner"
    app.dependency_overrides[get_conversation_store] = lambda: store
    app.dependency_overrides[get_agent_runner] = lambda: runners.pop(0)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            first = await client.post(
                "/api/agent/chat",
                json={"message": "我有10天假期，想去北京上海广州玩一下，成都出发"},
                headers=HEADERS,
            )
            first_events = parse_sse(first.text)
            sid = dict(first_events)["session"]["session_id"]
            assert dict(first_events)["need_input"]["field"] == "route_start_date"

            second = await client.post(
                "/api/agent/chat",
                json={"session_id": sid, "message": start.isoformat()},
                headers=HEADERS,
            )
            second_events = parse_sse(second.text)
            preference = dict(second_events)["need_input"]
            assert preference["field"] == "route_preferences"
            assert store.route_drafts[sid]["end_date"] == original_end.isoformat()

            changed = await client.post(
                "/api/agent/chat",
                json={"session_id": sid, "message": "等等我要改成29号回来"},
                headers=HEADERS,
            )
            changed_events = parse_sse(changed.text)
            need = dict(changed_events)["need_input"]
            explanation = "".join(
                str(data.get("delta") or "")
                for event, data in changed_events
                if event == "text_delta"
            )
            assert need["field"] == "route_preferences"
            assert need["question"] == "这次更想怎么玩？"
            assert (
                f"已把返程日期改为 {changed_end.year}年{changed_end.month}月"
                f"{changed_end.day}日，行程共 9 天"
            ) in explanation
            assert store.route_drafts[sid]["start_date"] == start.isoformat()
            assert store.route_drafts[sid]["end_date"] == changed_end.isoformat()
            assert store.route_drafts[sid]["days_total"] == 9
            assert store.route_drafts[sid]["preferences"] is None
            assert store.route_drafts[sid]["pending"] == "preferences"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_api_closing_card_clears_pending_question_and_route_draft():
    store = MemoryStore()
    host = RouteResumeHost()
    runner = AgentRunner(ScriptedLLM([]), host, AgentConfig(max_steps=4))
    app.dependency_overrides[get_principal] = lambda: "close-route-owner"
    app.dependency_overrides[get_conversation_store] = lambda: store
    app.dependency_overrides[get_agent_runner] = lambda: runner
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            first = await client.post(
                "/api/agent/chat",
                json={"message": "我有10天假期，想去北京上海广州玩一下，成都出发"},
                headers=HEADERS,
            )
            sid = dict(parse_sse(first.text))["session"]["session_id"]
            assert sid in store.pending_need_input
            assert sid in store.route_drafts

            closed = await client.delete(
                f"/api/agent/conversations/{sid}/pending-need-input",
                headers=HEADERS,
            )
            assert closed.status_code == 200
            assert closed.json() == {"cleared": True}
            assert sid not in store.pending_need_input
            assert sid not in store.route_drafts
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_main_run_clears_draft_when_pending_answer_changes_topic():
    host = RouteResumeHost()
    runner = AgentRunner(ScriptedLLM(["那我们聊点别的。"]), host, AgentConfig())
    saved: list[dict[str, Any] | None] = []
    draft = _one_city_draft(pending="days_per_city")

    async def save(value: dict[str, Any] | None) -> None:
        saved.append(copy.deepcopy(value))

    context = {
        "user_id": "u1",
        "conversation_id": "c1",
        "today": TODAY,
        "user_text": "算了，先不比较路线了",
        "route_draft": draft.model_dump(mode="json"),
        "save_route_draft": save,
    }
    events = [
        event async for event in runner.run(
            [
                {"role": "system", "content": "s"},
                {"role": "user", "content": context["user_text"]},
            ],
            TurnRecorder(),
            context=context,
        )
    ]
    assert saved == [None]
    assert context["route_draft"] is None
    assert host.calls == []
    assert any(event == "done" for event, _ in events)


@pytest.mark.asyncio
async def test_full_resume_paths_for_days_mismatch_keep_n_and_adopt_x():
    mismatch = RouteDraft.model_validate({
        "origin": "成都",
        "destinations": ["北京", "上海", "广州"],
        "days_total": 10,
        "start_date": "2027-10-01",
        "preferences": "经典景点",
        "days_per_city": [3, 3, 3],
        "party_confirmed": True,
        "pending": "days_mismatch",
    })

    async def run_answer(text: str):
        host = RouteResumeHost()
        runner = AgentRunner(
            ScriptedLLM(["已生成路线对比。"]),
            host,
            AgentConfig(max_steps=4),
        )
        saved: list[dict[str, Any] | None] = []

        async def save(value: dict[str, Any] | None) -> None:
            saved.append(copy.deepcopy(value))

        context = {
            "user_id": "u-mismatch",
            "conversation_id": "c-mismatch",
            "today": TODAY,
            "user_text": text,
            "route_draft": mismatch.model_dump(mode="json"),
            "save_route_draft": save,
        }
        events = [
            event async for event in runner.run(
                [
                    {"role": "system", "content": "s"},
                    {"role": "user", "content": text},
                ],
                TurnRecorder(),
                context=context,
            )
        ]
        return events, saved, host, context

    keep_ten, kept_saves, keep_host, keep_context = await run_answer(
        "按 10 天｜请重新分配",
    )
    keep_need = [data for event, data in keep_ten if event == "need_input"]
    assert len(keep_need) == 1
    assert keep_need[0]["field"] == "route_days_per_city"
    assert keep_need[0]["options"] == [
        "北京 3 天 · 上海 3 天 · 广州 4 天｜"
        "按城市均分，多出的 1 天给最后一个城市",
        "北京 4 天 · 上海 3 天 · 广州 3 天｜"
        "按城市均分，多出的 1 天给第一个城市",
    ]
    assert kept_saves[-1]["pending"] == "days_per_city"
    assert kept_saves[-1]["days_per_city"] is None
    assert keep_context["route_draft"]["pending"] == "days_per_city"
    assert {call["name"] for call in keep_host.calls} == {GUIDE}
    assert len(keep_host.calls) == 3

    adopt_nine, adopted_saves, adopt_host, adopt_context = await run_answer(
        "按 9 天｜把总天数改成 9 天",
    )
    artifacts = [
        data for event, data in adopt_nine if event == "artifact"
    ]
    assert artifacts
    assert len({item["id"] for item in artifacts}) == 1
    assert artifacts[-1]["renderer"] == "route-compare"
    assert len(artifacts[-1]["data"]["routes"]) == 6
    assert not any(
        event == "need_input" for event, _ in adopt_nine
    )
    assert adopted_saves[-1]["days_total"] == 9
    assert adopted_saves[-1]["days_per_city"] == [3, 3, 3]
    assert adopted_saves[-1]["pending"] is None
    assert adopt_context["route_draft"]["pending"] is None
    assert adopt_host.calls


@pytest.mark.asyncio
async def test_missing_leg_switch_to_train_recalculates_and_marks_source():
    host = RouteResumeHost(flight_status={
        ("成都", "北京", "2027-10-01"): ToolStatus.EMPTY,
    })
    initial, _, saved = await _invoke_planner(host, _one_city_draft())
    assert initial.artifact is not None
    assert initial.extra["need_input"]["field"] == "route_leg"
    options = initial.extra["need_input"]["options"]
    assert options[0] == "改用火车｜¥553 · 2 小时"
    draft = RouteDraft.model_validate(saved[-1])
    assert draft.pending_leg == "成都-北京-2027-10-01"
    assert [call["args"]["ori_cityname"] for call in host.effective if call["name"] == TIANYI_TRAIN] == ["成都"]

    resumed, _, final_draft = await _answer(host, draft, options[0])
    assert resumed.artifact is not None
    assert resumed.extra.get("need_input") is None
    leg = _route_leg(resumed.artifact.data, "成都-北京-2027-10-01")
    assert leg["mode"] == "train"
    assert leg["status"] == "ok"
    assert leg["price_cny"] == 553
    assert leg["carrier"] == "G123"
    assert leg["source"] == "tianyi-travel"
    route = resumed.artifact.data["routes"][0]
    assert route["complete"] is True
    assert route["total_cny"] == sum(
        item["price_cny"] for item in route["legs"]
    ) + sum(
        stay["total_cny"] for stay in route["stays"]
    )
    assert final_draft.leg_overrides["成都-北京-2027-10-01"] == {"mode": "train"}


@pytest.mark.asyncio
async def test_user_price_is_resolved_without_entering_transport_args_or_cache():
    key = "成都-北京-2027-10-01"
    host = RouteResumeHost(flight_status={
        ("成都", "北京", "2027-10-01"): ToolStatus.EMPTY,
    })
    initial, _, saved = await _invoke_planner(host, _one_city_draft())
    assert initial.extra["need_input"]["field"] == "route_leg"
    before = len(host.effective)

    resumed, _, final_draft = await _answer(
        host, RouteDraft.model_validate(saved[-1]), "800",
    )
    leg = _route_leg(resumed.artifact.data, key)
    assert leg["mode"] == "user"
    assert leg["status"] == "ok"
    assert leg["price_cny"] == 800
    assert leg["source"] == "user"
    assert leg["message"] == "用户提供，非实时"
    assert final_draft.leg_overrides[key] == {"mode": "user", "price_cny": 800}
    assert len(host.effective) == before
    assert all("800" not in json.dumps(call["args"]) for call in host.calls)


@pytest.mark.asyncio
async def test_skip_leg_drops_every_route_containing_it():
    host = RouteResumeHost(flight_status={
        ("成都", "北京", "2027-10-01"): ToolStatus.EMPTY,
    })
    initial, _, saved = await _invoke_planner(host, _one_city_draft())
    resumed, _, _ = await _answer(
        host,
        RouteDraft.model_validate(saved[-1]),
        "放弃含这一段的路线｜共有 1 条",
    )
    assert resumed.artifact is not None
    assert resumed.artifact.data["routes"] == []
    assert resumed.artifact.data["stats"]["dropped_routes"] == 1
    assert resumed.extra.get("need_input") is None


@pytest.mark.asyncio
async def test_retry_refreshes_only_the_missing_leg(monkeypatch):
    key = ("成都", "北京", "2027-10-01")
    host = RouteResumeHost(flight_once={key: ToolStatus.TIMEOUT})
    initial, _, saved = await _invoke_planner(host, _one_city_draft())
    assert initial.extra["need_input"]["field"] == "route_leg"
    assert initial.extra["need_input"]["options"][0] == "稍后重试｜只重查这一段"
    assert "查询失败（超时）" in initial.extra["need_input"]["question"]
    before_effective = len(host.effective)
    before_calls = len(host.calls)

    resumed, _, _ = await _answer(
        host,
        RouteDraft.model_validate(saved[-1]),
        "稍后重试｜只重查这一段",
    )
    second_calls = host.calls[before_calls:]
    assert [call for call in second_calls if call["refresh"]] == [{
        "name": MOCK_FLIGHT,
        "args": {"dest": "北京", "origin": "成都", "date": "2027-10-01"},
        "mount": "transport",
        "refresh": True,
    }]
    new_effective = host.effective[before_effective:]
    assert len(new_effective) == 1
    assert new_effective[0]["args"] == {
        "dest": "北京", "origin": "成都", "date": "2027-10-01",
    }
    assert resumed.artifact is not None
    assert resumed.artifact.data["routes"][0]["complete"] is True
    assert resumed.extra.get("need_input") is None


@pytest.mark.asyncio
async def test_same_draft_asks_at_most_three_individual_missing_legs():
    draft = RouteDraft.model_validate({
        "origin": "成都",
        "destinations": ["北京", "上海", "广州"],
        "days_total": 10,
        "start_date": "2027-10-01",
            "preferences": "经典景点",
        "days_per_city": [3, 3, 4],
        "party_confirmed": True,
    })
    missing = query_plan(build_candidates(draft)).flights[:3]
    host = RouteResumeHost(flight_status={
        key: ToolStatus.TIMEOUT for key in missing
    })
    outcome, _, saved = await _invoke_planner(host, draft)
    drafts = [RouteDraft.model_validate(saved[-1])]
    asked: list[str] = []
    for _ in range(3):
        assert outcome.artifact is not None
        assert outcome.extra["need_input"]["field"] == "route_leg"
        current = drafts[-1]
        assert current.pending_leg is not None
        asked.append(current.pending_leg)
        outcome, _, next_draft = await _answer(host, current, "稍后重试")
        drafts.append(next_draft)

    assert len(set(asked)) == 3
    assert drafts[-1].asked_legs == asked
    assert outcome.artifact is not None
    assert outcome.extra.get("need_input") is None
    assert any(
        not route["complete"] for route in outcome.artifact.data["routes"]
    )


@pytest.mark.asyncio
async def test_more_than_three_missing_legs_ask_once_and_look_now_stops_questions():
    host = RouteResumeHost(all_flights=ToolStatus.EMPTY)
    draft = RouteDraft.model_validate({
        "origin": "成都",
        "destinations": ["北京", "上海", "广州"],
        "days_total": 10,
        "start_date": "2027-10-01",
            "preferences": "经典景点",
        "days_per_city": [3, 3, 4],
        "party_confirmed": True,
    })
    group, _, saved = await _invoke_planner(host, draft)
    assert group.artifact is not None
    need = group.extra["need_input"]
    assert need["field"] == "route_leg"
    assert need["question"].startswith("有 18 个航段没查到")
    assert need["options"] == [
        "全部改用火车｜逐段查火车",
        "稍后重试｜只重查缺失的航段",
        "先看已有结果｜不再询问",
    ]
    current = RouteDraft.model_validate(saved[-1])
    assert current.many_legs_asked is True
    assert len(current.pending_legs) == 18

    resumed, _, final_draft = await _answer(host, current, "先看已有结果｜不再询问")
    assert resumed.artifact is not None
    assert resumed.extra.get("need_input") is None
    assert final_draft.pending is None
    assert final_draft.many_legs_asked is True
    assert final_draft.suppress_missing_questions is True


@pytest.mark.asyncio
async def test_hotel_missing_retry_only_refreshes_the_missing_hotel():
    hotel_key = ("北京", "2027-10-01", "2027-10-02")
    host = RouteResumeHost(hotel_once={hotel_key: ToolStatus.EMPTY})
    initial, _, saved = await _invoke_planner(host, _one_city_draft())
    assert initial.artifact is not None
    need = initial.extra["need_input"]
    assert need["field"] == "route_hotel"
    assert need["question"] == "有 1 个城市的酒店没查到，要怎么处理？"
    assert need["options"] == [
        "稍后重试｜只重查缺失的酒店",
        "先看已有结果｜不再询问",
    ]
    before_effective = len(host.effective)
    before_calls = len(host.calls)

    resumed, _, _ = await _answer(
        host, RouteDraft.model_validate(saved[-1]), "稍后重试",
    )
    second_calls = host.calls[before_calls:]
    assert [call for call in second_calls if call["refresh"]] == [{
        "name": MOCK_HOTEL,
        "args": {
            "city": "北京",
            "checkin": "2027-10-01",
            "checkout": "2027-10-02",
        },
        "mount": "transport",
        "refresh": True,
    }]
    assert len(host.effective) == before_effective + 1
    assert resumed.artifact is not None
    assert resumed.artifact.data["routes"][0]["complete"] is True
    assert resumed.extra.get("need_input") is None


@pytest.mark.asyncio
async def test_auth_failure_shows_card_without_options_or_train_queries():
    host = RouteResumeHost(real_tianyi=True, all_flights=ToolStatus.NEEDS_AUTH)
    outcome, _, saved = await _invoke_planner(host, _one_city_draft())
    assert outcome.artifact is not None
    assert outcome.extra.get("need_input") is None
    assert "更新天翼出行的 Key" in outcome.content
    assert "更新天翼出行的 Key" in outcome.summary
    assert "请求太频繁" not in outcome.content
    assert any("更新天翼出行的 Key" in note for note in outcome.artifact.data["notes"])
    assert saved[-1]["pending"] is None
    assert all(
        leg["status"] == "auth"
        for route in outcome.artifact.data["routes"]
        for leg in route["legs"]
    )
    assert not any(call["name"] == TIANYI_TRAIN for call in host.calls)


@pytest.mark.asyncio
async def test_resolver_keeps_route_pending_answer_out_of_topic_state(trip_pool):
    from src.agent.resolver import TurnResolver
    from src.agent.store import turn_index_context

    store = MySQLConversationStore(trip_pool)
    user = "route-resolver-owner"
    first = await store.begin_turn(user, None, "比较北京上海路线")
    topic = await store.create_topic(
        user,
        first.conversation_id,
        turn_index=first.turn_index,
        title="北京上海路线",
        destination="上海",
    )
    await store.finish_turn(
        user,
        first.conversation_id,
        first.turn_index,
        [{"role": "assistant", "content": "请分配天数", "tool_calls": None}],
        topic_id=topic["topic_id"],
        trip_id=topic.get("trip_id"),
    )
    await store.set_pending_need_input(
        user,
        first.conversation_id,
        {
            "topic_id": topic["topic_id"],
            "slot": "route_days_per_city",
            "question": "每个城市各玩几天？",
            "options": ["北京 5 天 · 上海 5 天"],
        },
        turn_index=first.turn_index,
    )
    before = await store.current_context(user, first.conversation_id)
    second = await store.begin_turn(
        user, first.conversation_id, "3 3 4",
    )
    llm = ScriptedLLM([])
    with turn_index_context(second.turn_index):
        resolved = await TurnResolver(store, llm).resolve(
            user,
            first.conversation_id,
            message="3 3 4",
            turn_index=second.turn_index,
            history=second.history,
        )
    after = await store.current_context(user, first.conversation_id)

    assert resolved.intent.kind == "answer_pending"
    assert resolved.intent.rewritten == "3 3 4"
    assert resolved.intent.slot_answers == {}
    assert resolved.topic_id == topic["topic_id"]
    assert resolved.switched is False
    assert llm.calls == []
    assert after["current_topic_id"] == before["current_topic_id"]
    assert after["travel_state"] == before["travel_state"]
    assert await store.get_pending_need_input(user, first.conversation_id) is None

@pytest.mark.asyncio
async def test_party_confirmation_is_asked_before_any_route_query():
    host = RouteResumeHost()
    draft = _one_city_draft(party_confirmed=False)

    outcome, _, saved = await _invoke_planner(host, draft)

    assert outcome.artifact is None
    assert outcome.extra["need_input"] == {
        "question": "确认同行人数和房型",
        "options": [],
        "field": "route_party",
        "input_type": "party",
        "travelers": 1,
        "room_type": "大床房",
        "max_travelers": 9,
        "room_types": ["大床房", "双床房", "家庭房", "三人间", "套房"],
    }
    assert host.calls == []
    assert host.effective == []
    pending_draft = RouteDraft.model_validate(saved[-1])
    assert pending_draft.pending == "party"
    assert pending_draft.party_confirmed is False

    resumed, _, resumed_saved = await _answer(
        host, pending_draft, "同行 3 人 · 2 间双床房",
    )

    assert resumed.artifact is not None
    assert resumed.extra.get("need_input") is None
    request = resumed.artifact.data["request"]
    assert request["travelers"] == 3
    assert request["rooms"] == 2
    assert request["room_type"] == "双床房"
    assert host.calls
    final_draft = resumed_saved
    assert final_draft.party_confirmed is True
    assert final_draft.pending is None


@pytest.mark.asyncio
async def test_party_answer_feedback_retries_and_modal_summary_confirms(monkeypatch):
    draft = _one_city_draft(party_confirmed=False, pending="party")
    runner = _resume_runner(monkeypatch)
    retry_context = {
        "today": TODAY,
        "user_text": "不太清楚",
        "answer_to": "route_party",
        "route_draft": draft.model_dump(mode="json"),
    }

    retry_call = await runner._route_resume_call(retry_context)

    assert retry_call is not None
    constraints = json.loads(retry_call["arguments"])["constraints"]
    assert constraints["pending"] is None
    assert constraints["answer_error"] == "没认出人数和房型，请重新选择"
    assert retry_context["route_draft"]["answer_error"] == "没认出人数和房型，请重新选择"

    valid_context = {
        "today": TODAY,
        "user_text": "同行 4 人 · 2 间大床房",
        "answer_to": "route_party",
        "route_draft": draft.model_dump(mode="json"),
    }

    valid_call = await runner._route_resume_call(valid_context)

    assert valid_call is not None
    merged = json.loads(valid_call["arguments"])["constraints"]
    assert merged["party_confirmed"] is True
    assert merged["travelers"] == 4
    assert merged["room_type"] == "大床房"
    assert merged["pending"] is None


@pytest.mark.asyncio
async def test_route_planner_streams_artifacts_with_one_id_and_pending_placeholders():
    host = RouteResumeHost()
    draft = _one_city_draft()
    runner = AgentRunner(ScriptedLLM([]), host, AgentConfig())
    queue: asyncio.Queue = asyncio.Queue()

    async def save(_value):
        return None

    context = {
        "user_id": "route-user",
        "conversation_id": "route-conversation",
        "today": TODAY,
        "user_text": "比较路线",
        "route_draft": draft.model_dump(mode="json"),
        "save_route_draft": save,
        "_route_live_queue": queue,
    }
    outcome, nested = await runner._run_route_planner(
        DELEGATE_SPECS["route_planner"],
        {"request": "比较路线", "constraints": draft.model_dump(mode="json")},
        context,
        "route-parent",
    )

    items = []
    while not queue.empty():
        items.append(queue.get_nowait())
    live_artifacts = [
        data for kind, event, data in items
        if kind == "live" and event == "artifact"
    ]
    assert len(live_artifacts) >= 2
    assert len({item["id"] for item in live_artifacts}) == 1
    assert live_artifacts[-1]["id"] == outcome.artifact.id
    first = live_artifacts[0]["data"]
    assert first["routes"]
    assert all(route["complete"] is False for route in first["routes"])
    assert any(
        leg["status"] == "pending"
        for route in first["routes"]
        for leg in route["legs"]
    )
    assert any(
        stay["status"] == "pending"
        for route in first["routes"]
        for stay in route["stays"]
    )
    final = live_artifacts[-1]["data"]
    assert all(route["complete"] for route in final["routes"])
    assert final["routes"][0]["total_cny"] is not None
    assert outcome.extra.get("artifact_already_emitted") is True
    assert nested == []
    assert any(
        kind == "live" and event == "progress"
        for kind, event, _ in items
    )

    plain_outcome, plain_nested, _ = await _invoke_planner(host, draft)
    plain_artifacts = [
        data for event, data in plain_nested if event == "artifact"
    ]
    assert len(plain_artifacts) == 1
    assert plain_artifacts[0]["id"] == plain_outcome.artifact.id
    assert all(route["complete"] for route in plain_artifacts[0]["data"]["routes"])


@pytest.mark.asyncio
async def test_mysql_incremental_artifact_events_upsert_the_same_row(trip_pool):
    store = MySQLConversationStore(trip_pool)
    user = "route-artifact-owner"
    turn = await store.begin_turn(user, None, "比较路线")
    artifact = Artifact(
        id=f"a_{uuid.uuid4().hex[:12]}",
        renderer="route-compare",
        title="多城市路线参考价",
        data={"routes": [], "stats": {"flight_queries": 0}},
        provenance={"plugin": "route_planner"},
    )

    await store.save_artifact(
        user, turn.conversation_id, turn.turn_index, "call-1", artifact,
    )
    artifact.data = {"routes": [{"index": 0}], "stats": {"flight_queries": 18}}
    artifact.title = "多城市路线参考价（完成）"
    await store.save_artifact(
        user, turn.conversation_id, turn.turn_index, "call-1", artifact,
    )

    stored = await store.get_artifact(user, artifact.id)
    assert stored["title"] == "多城市路线参考价（完成）"
    assert stored["data"] == {
        "routes": [{"index": 0}],
        "stats": {"flight_queries": 18},
    }


@pytest.mark.asyncio
async def test_card_destination_answer_with_conflicting_province_names_the_bad_city(
    monkeypatch,
):
    draft = RouteDraft(origin="成都", destinations=[], pending="destinations")
    context = {
        "today": TODAY,
        "user_text": "浙江省上海市和成都",
        "answer_to": "route_destinations",
        "route_draft": draft.model_dump(mode="json"),
    }

    call = await _resume_runner(monkeypatch)._route_resume_call(context)

    assert call is not None
    constraints = json.loads(call["arguments"])["constraints"]
    feedback = "暂不支持「浙江省上海市」作为目的地，请换一个城市"
    assert constraints["answer_error"] == feedback
    question = next_question(RouteDraft.model_validate(constraints), TODAY)
    assert question is not None
    assert question.kind == "destinations"
    assert question.question == f"想去哪些城市？{feedback}。"


@pytest.mark.asyncio
async def test_api_first_request_with_only_return_date_asks_for_start_with_feedback():
    store = MemoryStore()
    host = RouteResumeHost()
    runner = AgentRunner(ScriptedLLM([]), host, AgentConfig(max_steps=4))
    app.dependency_overrides[get_principal] = lambda: "api-return-date-owner"
    app.dependency_overrides[get_conversation_store] = lambda: store
    app.dependency_overrides[get_agent_runner] = lambda: runner
    host_today = date.today()
    return_date = host_today + timedelta(days=30)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            first = await client.post(
                "/api/agent/chat",
                json={
                    "message": (
                        "从成都出发，想去杭州、南京、上海玩，"
                        f"{return_date.isoformat()}返程"
                    ),
                },
                headers=HEADERS,
            )
    finally:
        app.dependency_overrides.clear()

    events = parse_sse(first.text)
    need_input = dict(events)["need_input"]
    assert need_input == {
        "question": (
            "哪天出发、哪天返程？"
            f"只认出了返程日期 {return_date.month}月{return_date.day}日，还缺出发日期。"
        ),
        "options": [],
        "field": "route_date_range",
        "input_type": "date_range",
        "min": host_today.isoformat(),
        "max": (host_today + timedelta(days=365)).isoformat(),
    }
    sid = dict(events)["session"]["session_id"]
    assert store.route_drafts[sid]["end_date"] == return_date.isoformat()
    assert store.route_drafts[sid]["start_date"] is None


@pytest.mark.asyncio
async def test_api_rejects_conflicting_province_destination_and_resumes_after_correction():
    store = MemoryStore()
    host = RouteResumeHost()
    runners = [
        AgentRunner(ScriptedLLM([]), host, AgentConfig(max_steps=4)),
        AgentRunner(ScriptedLLM([]), host, AgentConfig(max_steps=4)),
    ]
    app.dependency_overrides[get_principal] = lambda: "api-bad-dest-owner"
    app.dependency_overrides[get_conversation_store] = lambda: store
    app.dependency_overrides[get_agent_runner] = lambda: runners.pop(0)
    feedback = "暂不支持「浙江省上海市」作为目的地，请换一个城市"
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            first = await client.post(
                "/api/agent/chat",
                json={"message": "从成都出发，想去浙江省上海市和杭州玩5天"},
                headers=HEADERS,
            )
            events = parse_sse(first.text)
            need_input = dict(events)["need_input"]
            sid = dict(events)["session"]["session_id"]
            assert need_input == {
                "question": f"想去哪些城市？{feedback}。",
                "options": [],
                "field": "route_destinations",
                "input_type": "text",
            }
            assert store.route_drafts[sid]["destination_error"] == feedback
            assert "days_per_city" not in store.route_drafts[sid] or (
                store.route_drafts[sid]["days_per_city"] is None
            )

            corrected = await client.post(
                "/api/agent/chat",
                json={
                    "session_id": sid,
                    "message": "杭州、南京",
                    "answer_to": "route_destinations",
                },
                headers=HEADERS,
            )
    finally:
        app.dependency_overrides.clear()

    corrected_events = parse_sse(corrected.text)
    start_date = dict(corrected_events)["need_input"]
    host_today = date.today()
    assert start_date == {
        "question": "哪天出发？",
        "options": [],
        "field": "route_start_date",
        "input_type": "date",
        "min": host_today.isoformat(),
        "max": (host_today + timedelta(days=365)).isoformat(),
    }
    assert store.route_drafts[sid]["destinations"] == ["杭州", "南京"]
    assert store.route_drafts[sid]["destination_error"] is None
    assert store.route_drafts[sid]["days_total"] == 5
