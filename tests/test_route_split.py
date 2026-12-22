from __future__ import annotations

import asyncio
import json

import pytest

from src.agent.route_plan import RouteDraft
from src.agent.route_split import REQUEST_TIMEOUT_S, build_option_sources, suggest_splits
from src.llm import LLMResponse


class SplitLLM:
    def __init__(self, response=None, *, error: Exception | None = None, delay: float = 0):
        self.response = response
        self.error = error
        self.delay = delay
        self.calls: list[dict] = []

    async def chat_messages(self, messages, **kwargs):
        self.calls.append({"messages": messages, **kwargs})
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return LLMResponse(content=self.response)


def _draft(**overrides) -> RouteDraft:
    values = {
        "origin": "成都",
        "destinations": ["北京", "上海", "南京"],
        "days_total": 10,
        "preferences": "轻松慢游",
    }
    values.update(overrides)
    return RouteDraft(**values)


@pytest.mark.asyncio
async def test_suggest_splits_returns_up_to_three_valid_plans_in_model_order():
    llm = SplitLLM(json.dumps({
        "options": [
            {
                "days": [4, 2, 4],
                "reasons": ["经典景点集中", "适合短暂停留", "博物馆和古迹多"],
            },
            {
                "days": [3, 3, 4],
                "reasons": ["景点多", "适中", "慢游"],
            },
            {
                "days": [4, 3, 3],
                "reasons": ["历史景点多", "交通方便", "适合收尾"],
            },
        ],
    }, ensure_ascii=False))
    guide_rows = [{
        "city": city,
        "guides": [{
            "tags": [f"{city}地标", "攻略"],
            "snippet": f"{city}线索" * 100,
            "title": "不应进入提示词的标题",
            "author": "不应进入提示词的作者",
        }],
    } for city in ("北京", "上海", "南京")]

    result = await suggest_splits(_draft(), guide_rows, llm)

    assert result == [
        ([4, 2, 4], ["经典景点集中", "适合短暂停留", "博物馆和古迹多"]),
        ([3, 3, 4], ["景点多", "适中", "慢游"]),
        ([4, 3, 3], ["历史景点多", "交通方便", "适合收尾"]),
    ]
    assert REQUEST_TIMEOUT_S == 30.0
    call = llm.calls[0]
    assert call["stream"] is False
    assert call["disable_thinking"] is True
    assert call["response_format"] == {"type": "json_object"}
    payload = json.loads(call["messages"][1]["content"])
    assert set(payload) == {"cities", "days_total", "preferences", "guides"}
    assert payload["cities"] == ["北京", "上海", "南京"]
    assert payload["days_total"] == 10
    assert payload["preferences"] == "轻松慢游"
    assert all(len(row["clues"]) <= 300 for row in payload["guides"])
    assert "成都" not in call["messages"][1]["content"]
    assert "不应进入提示词" not in call["messages"][1]["content"]
    assert "options" in call["messages"][0]["content"]


@pytest.mark.asyncio
async def test_suggest_splits_accepts_json_wrapped_in_a_markdown_fence():
    payload = {
        "options": [{
            "days": [4, 2, 4],
            "reasons": ["经典景点集中", "适合短暂停留", "博物馆和古迹多"],
        }],
    }
    llm = SplitLLM(
        "```json\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
        + "\n```",
    )

    result = await suggest_splits(_draft(), [], llm)

    assert result == [
        ([4, 2, 4], ["经典景点集中", "适合短暂停留", "博物馆和古迹多"]),
    ]


@pytest.mark.asyncio
async def test_suggest_splits_accepts_the_legacy_single_plan_shape():
    llm = SplitLLM(json.dumps({
        "days": [4, 2, 4],
        "reasons": ["经典景点集中", "适合短暂停留", "博物馆和古迹多"],
    }, ensure_ascii=False))

    result = await suggest_splits(_draft(), [], llm)

    assert result == [
        ([4, 2, 4], ["经典景点集中", "适合短暂停留", "博物馆和古迹多"]),
    ]


@pytest.mark.asyncio
async def test_suggest_splits_pads_empty_reasons_and_caps_each_reason_at_forty_chars():
    llm = SplitLLM(json.dumps({
        "options": [{
            "days": [5, 5],
            "reasons": ["  " + "很长的理由" * 20],
        }],
    }, ensure_ascii=False))

    result = await suggest_splits(
        _draft(destinations=["北京", "上海"]),
        [{"city": "北京", "guides": []}],
        llm,
    )

    assert result is not None
    assert result[0][0] == [5, 5]
    assert len(result[0][1]) == 2
    assert len(result[0][1][0]) == 40
    assert result[0][1][1] == ""
    payload = json.loads(llm.calls[0]["messages"][1]["content"])
    assert payload["guides"] == [
        {"city": "北京", "clues": "暂无采集攻略"},
        {"city": "上海", "clues": "暂无采集攻略"},
    ]


@pytest.mark.asyncio
async def test_suggest_splits_drops_only_invalid_options():
    llm = SplitLLM(json.dumps({
        "options": [
            {"days": [4, 2, 3], "reasons": []},
            {"days": [4, 2, 4], "reasons": ["集中", "适中", "充分"]},
            {"days": ["4", 2, 4], "reasons": []},
            {"days": [4, 2, 4], "reasons": ["重复", "应丢弃", "重复"]},
            {"days": [6, 2, 2], "reasons": "不是数组"},
            {"days": [3, 3, 4], "reasons": ["景点多", "适中", "慢游"]},
        ],
    }, ensure_ascii=False))

    result = await suggest_splits(_draft(), [], llm)

    assert result == [
        ([4, 2, 4], ["集中", "适中", "充分"]),
        ([3, 3, 4], ["景点多", "适中", "慢游"]),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"options": []},
        {"options": [{"days": [4, 2, 3], "reasons": []}]},
        {"options": [{"days": [4, 4], "reasons": []}]},
        {"options": [{"days": [True, 5, 4], "reasons": []}]},
        {"options": [{"days": [0, 5, 5], "reasons": []}]},
        {"options": [{"days": [4, 2, 4], "reasons": "不是数组"}]},
        {"options": [{"days": [4, 2, 4], "reasons": ["合法", 1, "非法"]}]},
        {"options": "不是数组"},
    ],
)
async def test_suggest_splits_returns_none_when_every_option_is_invalid(payload):
    llm = SplitLLM(json.dumps(payload, ensure_ascii=False))

    assert await suggest_splits(_draft(), [], llm) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        "not json",
        json.dumps([4, 2, 4]),
        json.dumps({"unexpected": []}),
        None,
    ],
)
async def test_suggest_splits_rejects_non_object_or_malformed_output(response):
    assert await suggest_splits(_draft(), [], SplitLLM(response)) is None


@pytest.mark.asyncio
async def test_suggest_splits_returns_none_when_the_model_raises():
    llm = SplitLLM(error=RuntimeError("model unavailable"))

    assert await suggest_splits(_draft(), [], llm) is None


@pytest.mark.asyncio
async def test_suggest_splits_timeout_falls_back_to_none(monkeypatch):
    monkeypatch.setattr("src.agent.route_split.REQUEST_TIMEOUT_S", 0.01)
    llm = SplitLLM(
        json.dumps({"options": [{
            "days": [4, 2, 4],
            "reasons": [],
        }]}),
        delay=0.05,
    )

    assert await suggest_splits(_draft(), [], llm) is None
    assert len(llm.calls) == 1


def test_build_option_sources_matches_reason_to_city_guides_and_limits_notes():
    guide_rows = [{
        "city": "北京",
        "snapshot_date": "2026-12-01",
        "guides": [
            {
                "title": "美食笔记",
                "snippet": "火锅和烤鸭",
                "likes": 99,
                "url": "https://example.test/food",
            },
            {
                "title": "长城故宫攻略",
                "snippet": "故宫和长城集中，适合慢逛",
                "likes": 10,
                "url": "https://example.test/history",
            },
            {
                "title": "无效链接",
                "snippet": "故宫",
                "likes": 5,
                "url": "javascript:alert(1)",
            },
            {
                "title": "重复笔记",
                "snippet": "故宫",
                "likes": 1,
                "url": "https://example.test/history",
            },
        ],
    }]

    sources = build_option_sources(
        ["北京", "上海"],
        ["故宫和长城集中", ""],
        guide_rows,
        max_notes_per_city=2,
    )

    assert sources == [{
        "city": "北京",
        "reason": "故宫和长城集中",
        "snapshot_date": "2026-12-01",
        "notes": [
            {
                "title": "长城故宫攻略",
                "author": "",
                "url": "https://example.test/history",
                "likes": 10,
                "excerpt": "故宫和长城集中，适合慢逛",
            },
            {
                "title": "无效链接",
                "author": "",
                "url": "",
                "likes": 5,
                "excerpt": "故宫",
            },
        ],
    }]
    assert build_option_sources(["北京"], None, guide_rows) == []
