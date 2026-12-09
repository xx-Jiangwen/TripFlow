"""SSE 错误契约：生成失败不得被当成"成功但结果为空"。

回归背景（真实应用实测复现）：provider `Connection error` 让 `plan_node` 兜底写入
`Itinerary(title="生成失败", status="error")`。它是个 **Pydantic 实例，恒为真**，
而流式接口只判 `if state.get("itinerary")`，于是走"完整行程"分支发出
`type="complete"`，前端当成功渲染，用户看到的是：

    已生成0天行程，行程内预估¥0    +  执行详情 4/4  +  一张「第 0 天 / ¥0」的空卡片

**一次彻底的失败被展示成"成功但结果为空"**：用户没有任何理由去重试，也看不出
这是故障。非流式接口 `/api/plan` 从一开始就写了 `status != "error"`，流式接口漏了
——两个入口对同一状态给出了矛盾的结论。
"""
import json
import pytest


def _parse_sse(raw: str) -> list[tuple[str, dict]]:
    out = []
    for block in raw.split("\n\n"):
        ev, data = None, None
        for line in block.split("\n"):
            if line.startswith("event: "):
                ev = line[len("event: "):]
            elif line.startswith("data: "):
                data = json.loads(line[len("data: "):])
        if ev and data is not None:
            out.append((ev, data))
    return out


async def _run(state: dict) -> str:
    """用一个替身 Orchestrator 跑真实 event_gen，收集它产出的 SSE 文本。"""
    from src import api

    class _Graph:
        async def ainvoke(self, _payload):
            return state

    class _Orch:
        graph = _Graph()

    class _Session:
        session_id = "s1"
        user_id = "u1"
        itinerary = None
        accumulated_params: dict = {}

        async def add_message(self, *a, **k):
            return None

        async def get_history(self, limit=3):
            return None

    original_orch, original_sess = api.Orchestrator, api.get_or_create_session
    api.Orchestrator = lambda: _Orch()

    async def _fake_get_session(*a, **k):
        return _Session()

    api.get_or_create_session = _fake_get_session
    try:
        resp = await api.chat_stream(api.ChatRequest(query="东京玩3天，喜欢动漫和美食"), "u1")
        raw = ""
        async for chunk in resp.body_iterator:
            raw += chunk if isinstance(chunk, str) else chunk.decode()
        return raw
    finally:
        api.Orchestrator, api.get_or_create_session = original_orch, original_sess


@pytest.mark.asyncio
async def test_error_status_goes_to_failure_channel():
    """`status="error"` 必须走失败通道，不得发 type="complete"。"""
    from src.models import Itinerary

    raw = await _run({
        "itinerary": Itinerary(title="生成失败", status="error"),
        "errors": ["行程规划失败: Connection error."],
    })
    parsed = _parse_sse(raw)
    kinds = [d.get("type") for _, d in parsed]

    assert "complete" not in kinds, f"生成失败却发出 complete：{raw[:300]}"
    assert any(ev == "error" or d.get("type") == "error" for ev, d in parsed), \
        f"失败没有走任何错误通道：{raw[:300]}"
    assert "已生成0天行程" not in raw, "把生成失败说成了'已生成0天行程'"


@pytest.mark.asyncio
async def test_normal_itinerary_still_completes():
    """正常行程仍须发 type="complete"（别把失败判断写宽了）。"""
    from src.models import DayPlan, Itinerary, PlanItem

    ok = Itinerary(
        title="东京3日", status="ok", total_cost_estimate=100,
        days=[DayPlan(day_index=1, theme="动漫", cost_estimate=100, items=[
            PlanItem(type="poi", name="秋叶原", time="10:00", cost=100,
                     source="search:search_attractions"),
        ])],
    )
    raw = await _run({"itinerary": ok})
    kinds = [d.get("type") for _, d in _parse_sse(raw)]
    assert "complete" in kinds, f"正常行程没有发 complete：{raw[:300]}"


@pytest.mark.asyncio
async def test_empty_days_with_ok_status_still_completes():
    """`status="ok"` 但 0 天（partial 场景）不归失败通道管。

    这是刻意的边界：本修复只针对**明确的 error 状态**。把"0 天"一律判失败
    会误伤合法场景（如阶段尚早的部分结果），那是另一个问题。
    """
    from src.models import Itinerary

    raw = await _run({"itinerary": Itinerary(title="部分结果", status="ok")})
    kinds = [d.get("type") for _, d in _parse_sse(raw)]
    assert "complete" in kinds
