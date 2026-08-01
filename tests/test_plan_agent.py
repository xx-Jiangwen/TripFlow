# tests/test_plan_agent.py
import os
import pytest
from src.agents.plan_agent import plan_agent, SYSTEM_PROMPT
from src.models import ParsedConstraint, Itinerary


def test_system_prompt_contains_required_elements():
    assert "PlanAct" in SYSTEM_PROMPT
    assert "JSON Schema" in SYSTEM_PROMPT
    assert "source" in SYSTEM_PROMPT
    assert "仅输出 JSON" in SYSTEM_PROMPT


@pytest.mark.asyncio
@pytest.mark.skipif(
    not os.getenv("ANTHROPIC_API_KEY"),
    reason="ANTHROPIC_API_KEY 未配置，跳过集成测试",
)
async def test_plan_agent_returns_itinerary():
    """集成测试：需要有效的 API Key"""
    from src.llm import LLM
    llm = LLM("config/models.yaml")
    parsed = ParsedConstraint(dest="东京", days=3, budget_cny=5000, interests=["美食"])
    searches = {
        "flights": [{"airline": "Mock Air", "price_cny": 2000, "depart": "08:00", "arrive": "12:00", "duration_min": 180}],
        "hotels": [{"name": "Mock Hotel", "price_cny_per_night": 400, "rating": 4.0, "area": "浅草"}],
        "attractions": [
            {"name": "浅草寺", "rating": 4.4, "duration_min": 90, "category": "历史", "lat": 35.7148, "lng": 139.7967},
            {"name": "筑地市场", "rating": 4.3, "duration_min": 150, "category": "美食", "lat": 35.6654, "lng": 139.7707},
        ],
    }
    knowledge = [{"content": "浅草寺是东京最古老的寺庙，免费开放。", "src": "东京攻略.md", "score": 0.9}]
    result = await plan_agent(llm, parsed, searches, knowledge)
    assert isinstance(result, Itinerary)
    assert len(result.days) > 0
    assert result.days[0].items
    assert all(item.source for day in result.days for item in day.items)
    assert result.total_cost_estimate >= 0