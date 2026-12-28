"""Offline contract tests for the one-call semantic parser."""

from __future__ import annotations

import json
import re
from datetime import date

import pytest
from pydantic import ValidationError

from src.agent.semantic.parser import (
    SYSTEM_PROMPT,
    SemanticParser,
    SemanticParserConfig,
)
from src.agent.semantic.schemas import SemanticTurnPlan
from tests.agent_fakes import ScriptedLLM


def _plan(**updates):
    plan = {
        "intent": "update_state",
        "topic_target": "current",
        "rewritten": "把出发地改成杭州",
        "patches": [{
            "target": "travel_state",
            "field": "origin",
            "operation": "replace",
            "value": "杭州",
            "evidence": {"quote": "出发地改成杭州", "source": "user"},
            "explicit": True,
        }],
        "clarification": None,
        "confidence": 0.92,
        "evidence": [{"quote": "出发地改成杭州", "source": "user"}],
        "guide_queries": [],
        "related": [],
        "needs_history": False,
    }
    plan.update(updates)
    return plan


@pytest.mark.asyncio
async def test_semantic_parser_accepts_valid_json_with_injected_model():
    llm = ScriptedLLM([json.dumps(_plan(), ensure_ascii=False)])
    parsed = await SemanticParser(llm).parse(
        message="把出发地改成杭州",
        reference_date=date(2026, 12, 27),
    )

    assert parsed.ok is True
    assert parsed.attempts == 1
    assert parsed.plan is not None
    assert parsed.plan.patches[0].field == "origin"
    assert len(llm.calls) == 1
    payload = json.loads(llm.calls[0]["messages"][1]["content"])
    assert payload["message"] == "把出发地改成杭州"
    assert "supported_cities" in payload


@pytest.mark.asyncio
async def test_semantic_parser_retries_invalid_json_once_then_succeeds():
    llm = ScriptedLLM([
        "not json",
        json.dumps(_plan(), ensure_ascii=False),
    ])
    parsed = await SemanticParser(llm).parse(
        message="把出发地改成杭州",
        reference_date=date(2026, 12, 27),
    )

    assert parsed.ok is True
    assert parsed.attempts == 2
    assert len(llm.calls) == 2
    assert parsed.trace["error_types"] == ["ValueError"]


@pytest.mark.asyncio
async def test_semantic_parser_stops_after_one_schema_retry():
    llm = ScriptedLLM(["{}", json.dumps({"intent": "invalid"})])
    parsed = await SemanticParser(llm).parse(
        message="把出发地改成杭州",
        reference_date=date(2026, 12, 27),
    )

    assert parsed.ok is False
    assert parsed.plan is None
    assert parsed.error_code == "invalid_json_or_schema"
    assert parsed.attempts == 2
    assert len(llm.calls) == 2


@pytest.mark.asyncio
async def test_semantic_parser_rejects_low_confidence_without_retry():
    llm = ScriptedLLM([json.dumps(_plan(confidence=0.2), ensure_ascii=False)])
    parsed = await SemanticParser(llm).parse(
        message="把出发地改成杭州",
        reference_date=date(2026, 12, 27),
    )

    assert parsed.ok is False
    assert parsed.plan is None
    assert parsed.error_code == "low_confidence"
    assert len(llm.calls) == 1


@pytest.mark.asyncio
async def test_semantic_parser_model_unavailable_is_a_safe_failure():
    parsed = await SemanticParser(
        None, SemanticParserConfig(timeout_s=0.01),
    ).parse(
        message="把出发地改成杭州",
        reference_date=date(2026, 12, 27),
    )

    assert parsed.ok is False
    assert parsed.error_code == "model_unavailable"
    assert "没有修改行程状态" in parsed.message


@pytest.mark.asyncio
async def test_semantic_parser_does_not_use_message_text_as_a_fallback():
    llm = ScriptedLLM([RuntimeError("provider down")])
    parsed = await SemanticParser(llm).parse(
        message="从杭州出发去成都玩5天",
        reference_date=date(2026, 12, 27),
    )

    assert parsed.ok is False
    assert parsed.plan is None
    assert parsed.error_code == "model_unavailable"
    assert "5" not in parsed.message


def test_semantic_plan_rejects_a_clarification_that_also_commits_patches():
    with pytest.raises(ValidationError, match="clarification"):
        SemanticTurnPlan.model_validate(_plan(
            clarification={
                "question": "是哪一天？",
                "options": [],
                "field": "start_date",
                "input_type": "date",
                "reason": "ambiguous_date",
            },
        ))


def test_semantic_parser_prompt_keeps_single_city_preferences_out_of_route_draft():
    assert (
        "仅当正在处理 RouteDraft（路线 pending，或因本轮内容明确进入多城/逐城比价规划）"
        in SYSTEM_PROMPT
    )
    assert "游玩偏好写 travel_state.interests" in SYSTEM_PROMPT
    assert "不为单城游玩偏好新建 route_draft" in SYSTEM_PROMPT


def test_semantic_parser_prompt_excludes_preference_patch_target_and_numbers_rules():
    assert '"target": "travel_state|route_draft|trip"' in SYSTEM_PROMPT
    assert '"target": "travel_state|route_draft|trip|preference"' not in SYSTEM_PROMPT
    assert re.findall(r"(?m)^(\d+)\. ", SYSTEM_PROMPT) == [
        str(number) for number in range(1, 15)
    ]
