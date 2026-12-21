from __future__ import annotations

import asyncio
import json

import pytest

from src.agent.route_plan import RouteDraft
from src.agent.route_split import REQUEST_TIMEOUT_S, suggest_split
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
async def test_suggest_split_returns_valid_days_and_uses_the_bounded_llm_call():
    llm = SplitLLM(json.dumps({
        "days": [4, 2, 4],
        "reasons": ["经典景点集中", "适合短暂停留", "博物馆和古迹多"],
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

    result = await suggest_split(_draft(), guide_rows, llm)

    assert result == ([4, 2, 4], ["经典景点集中", "适合短暂停留", "博物馆和古迹多"])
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


@pytest.mark.asyncio
async def test_suggest_split_accepts_json_wrapped_in_a_markdown_fence():
    payload = {
        "days": [4, 2, 4],
        "reasons": ["经典景点集中", "适合短暂停留", "博物馆和古迹多"],
    }
    llm = SplitLLM(
        "```json\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
        + "\n```",
    )

    result = await suggest_split(_draft(), [], llm)

    assert result == ([4, 2, 4], ["经典景点集中", "适合短暂停留", "博物馆和古迹多"])


@pytest.mark.asyncio
async def test_suggest_split_marks_missing_guides_and_truncates_or_pads_reasons():
    llm = SplitLLM(json.dumps({
        "days": [5, 5],
        "reasons": ["  " + "很长的理由" * 20],
    }, ensure_ascii=False))

    result = await suggest_split(
        _draft(destinations=["北京", "上海"]),
        [{"city": "北京", "guides": []}],
        llm,
    )

    assert result is not None
    assert result[0] == [5, 5]
    assert len(result[1]) == 2
    assert len(result[1][0]) == 40
    assert result[1][1] == ""
    payload = json.loads(llm.calls[0]["messages"][1]["content"])
    assert payload["guides"] == [
        {"city": "北京", "clues": "暂无采集攻略"},
        {"city": "上海", "clues": "暂无采集攻略"},
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"days": [4, 2, 3], "reasons": []},
        {"days": [4, 4], "reasons": []},
        {"days": ["4", 2, 4], "reasons": []},
        {"days": [True, 5, 4], "reasons": []},
        {"days": [0, 5, 5], "reasons": []},
        {"days": [4, 2, 4], "reasons": "不是数组"},
        {"reasons": ["缺天数"]},
    ],
)
async def test_suggest_split_rejects_invalid_days_or_reason_types(payload):
    llm = SplitLLM(json.dumps(payload, ensure_ascii=False))

    assert await suggest_split(_draft(), [], llm) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        "not json",
        json.dumps([4, 2, 4]),
        None,
    ],
)
async def test_suggest_split_rejects_non_object_or_malformed_output(response):
    assert await suggest_split(_draft(), [], SplitLLM(response)) is None


@pytest.mark.asyncio
async def test_suggest_split_returns_none_when_the_model_raises():
    llm = SplitLLM(error=RuntimeError("model unavailable"))

    assert await suggest_split(_draft(), [], llm) is None


@pytest.mark.asyncio
async def test_suggest_split_timeout_falls_back_to_none(monkeypatch):
    monkeypatch.setattr("src.agent.route_split.REQUEST_TIMEOUT_S", 0.01)
    llm = SplitLLM(
        json.dumps({"days": [4, 2, 4], "reasons": []}),
        delay=0.05,
    )

    assert await suggest_split(_draft(), [], llm) is None
    assert len(llm.calls) == 1
