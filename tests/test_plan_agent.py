# tests/test_plan_agent.py
import json
import os
from types import SimpleNamespace
import pytest
from src.agent.planner.plan_agent import plan_agent, SYSTEM_PROMPT
from src.models import ParsedConstraint, Itinerary


def test_system_prompt_contains_required_elements():
    assert "PlanAct" in SYSTEM_PROMPT
    assert "JSON Schema" in SYSTEM_PROMPT
    assert "source" in SYSTEM_PROMPT
    assert "仅输出 JSON" in SYSTEM_PROMPT


def test_system_prompt_requires_item_descriptions_and_forbids_model_image_urls():
    assert '"description"' in SYSTEM_PROMPT
    assert "必须填写 description" in SYSTEM_PROMPT
    assert "不得编造价格" in SYSTEM_PROMPT
    assert "不得输出任何图片 URL" in SYSTEM_PROMPT
    assert "配图由宿主确定性地从本地攻略快照附加" in SYSTEM_PROMPT


class _DescribedItineraryLLM:
    async def chat(self, system, user):
        return json.dumps({
            "title": "北京一日历史行",
            "total_cost_estimate": 300,
            "days": [{
                "day_index": 1,
                "theme": "皇城根下",
                "date": "2026-12-23",
                "cost_estimate": 300,
                "items": [
                    {
                        "type": "poi",
                        "name": "故宫",
                        "time": "09:00",
                        "cost": 60,
                        "source": "rag:北京攻略.md",
                        "description": "红墙金瓦，适合清晨游览。",
                    },
                    {
                        "type": "transport",
                        "name": "地铁 1 号线",
                        "time": "08:20",
                        "cost": 4,
                        "source": "llm:推理",
                    },
                ],
            }],
        }, ensure_ascii=False)


@pytest.mark.asyncio
async def test_plan_agent_parses_item_descriptions_without_images():
    llm = _DescribedItineraryLLM()
    parsed = ParsedConstraint(dest="北京", days=1, budget_cny=2000, interests=["历史"])
    result = await plan_agent(llm, parsed, {}, [])

    assert isinstance(result, Itinerary)
    item = result.days[0].items[0]
    assert item.description == "红墙金瓦，适合清晨游览。"
    assert item.images == []
    assert result.days[0].items[1].description is None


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

# ---------------------------------------------------------------------------
# 传输层失败不得被当成"JSON 格式错误"重试
# ---------------------------------------------------------------------------

class _TimingOutLLM:
    """每次 chat 都抛超时，并记录被调用了几次。"""
    def __init__(self):
        self.calls = 0

    async def chat(self, system, user):
        self.calls += 1
        from openai import APITimeoutError
        # openai 3.66 reads request.headers while constructing the exception.
        raise APITimeoutError(request=SimpleNamespace(headers={}))


@pytest.mark.asyncio
async def test_plan_agent_does_not_retry_on_timeout():
    """超时要立刻上抛，**只调一次**。

    修复前 ``except (json.JSONDecodeError, ValueError, Exception)`` 把
    APITimeoutError 一起吞了：同一个注定超时的请求被重试 3 次（每轮最坏 10
    分钟），还把超时文案当格式提示追加进 prompt。最坏 30 分钟，日志却一直说
    "解析失败"。这个测试锁住"只调一次 + 异常原样上抛"。
    """
    from openai import APITimeoutError
    llm = _TimingOutLLM()
    parsed = ParsedConstraint(dest="东京", days=3, budget_cny=5000, interests=["美食"])
    with pytest.raises(APITimeoutError):
        await plan_agent(llm, parsed, {}, [])
    assert llm.calls == 1, f"超时后重试了 {llm.calls} 次；传输错误应交给 SDK 的 max_retries，业务层不重试"


class _BadJSONLLM:
    """返回非 JSON，记录调用次数——这种情况**应该**重试。"""
    def __init__(self):
        self.calls = 0

    async def chat(self, system, user):
        self.calls += 1
        return "这不是 JSON"


@pytest.mark.asyncio
async def test_plan_agent_still_retries_on_bad_json():
    """收窄 except 之后，真正的格式错误仍要重试 3 次。

    防止我把异常类型收得太窄，把"该重试的格式问题"也一起挡掉了。
    """
    llm = _BadJSONLLM()
    parsed = ParsedConstraint(dest="东京", days=3, budget_cny=5000, interests=["美食"])
    with pytest.raises(ValueError):
        await plan_agent(llm, parsed, {}, [])
    assert llm.calls == 3, f"格式错误应重试到 3 次，实际 {llm.calls}"
