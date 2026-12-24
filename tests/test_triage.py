"""失败处置分流的**行为后果**测试（Agent 4 工作项 ②）。

判定矩阵本身在 ``test_remedy_routing.py`` 里逐条覆盖（分类、优先级、
路由返回值）。这里只回答一个单元测试答不了的问题：

> 分流选对了动作，**钱有没有真的省下来**？

选错动作的代价不是"某个函数返回了错字符串"，而是每次运行多烧几轮模型
调用——而且错误看起来像"系统在努力"。因此这里全部走真实场景回放，
断言轮数、调用数与未解决问题的保留情况。

（刻意不与 ``test_remedy_routing.py`` 重复构造纯函数的输入矩阵：两套
测试若同时存在，改动时会出现"改了一处、另一处仍在断言旧行为"的情况。）
"""

import pytest

from src.models import ParsedConstraint, TaskOutcome, TaskReport


def _rep(name, status):
    return TaskReport(name=name, status=status, n_results=1 if status is TaskOutcome.OK else 0)


# --- 端到端：不白烧调用 ---

@pytest.mark.asyncio
async def test_unrecoverable_data_gap_costs_no_revision():
    """回归：数据源全部明确返回时，不得修订。

    修复前成都场景跑了 2 轮修订、5 次 LLM 调用，两轮问题码一字不差——
    **分流本身把一个"不用重试"的场景变成了白烧调用**：planner 面对同一批
    空数据，再写一遍只能得到另一个同样编造的来源标记。修好后应回到
    基线：0 轮、3 次调用。
    """
    from evals.harness.runner import run_scenario
    from evals.harness.scenarios import SCENARIO_DIR, load_scenario

    r = await run_scenario(load_scenario(SCENARIO_DIR / "unbooked-chengdu-4d.yaml"))
    assert r.revision_rounds == 0, (
        f"数据源已明确返回却仍处置 {r.revision_rounds} 轮"
    )
    assert r.llm_calls == 3, f"调用数应回到基线 3，实际 {r.llm_calls}"
    # 不重试 ≠ 成功：失败必须如实保留
    assert not r.ok
    assert "unverified_provenance" in r.validation_issue_codes


@pytest.mark.asyncio
async def test_stagnant_revision_stops_before_cap():
    """回归：问题码无变化就停，不烧满上限。

    fixture 代表"无视锁定的 planner"，每轮产出同样的 `locked_kind_missing`，
    第二轮与第一轮的输入和输出完全相同——没有任何信息增量，却要付一次
    完整规划调用的钱。
    """
    from evals.harness.runner import run_scenario
    from evals.harness.scenarios import SCENARIO_DIR, load_scenario

    r = await run_scenario(load_scenario(SCENARIO_DIR / "booked-tokyo-3d.yaml"))
    assert r.revision_rounds < 2, (
        f"问题码无变化却仍跑到 {r.revision_rounds} 轮"
    )
    assert r.llm_calls < 5, f"应比烧满上限更省，实际 {r.llm_calls} 次调用"
    # 停下来不等于成功：未解决问题必须保留
    assert r.revision_converged is False
    assert "locked_kind_missing" in r.validation_issue_codes
    assert "locked_item_dropped" in r.scenario_issue_codes


@pytest.mark.asyncio
async def test_progressing_revision_still_uses_rounds():
    """有进展时不能被"无进展"守卫误伤。

    收敛场景第 1 轮就修好了；若守卫提前退出，它会一直失败——这是
    防止"为了省调用而把能修好的场景也停掉"的反向保护。
    """
    from evals.harness.runner import run_scenario
    from evals.harness.scenarios import SCENARIO_DIR, load_scenario

    r = await run_scenario(load_scenario(SCENARIO_DIR / "booked-tokyo-revision-converges.yaml"))
    assert r.revision_rounds == 1
    assert r.revision_converged is True
    assert r.validation_passed is True
    assert r.ok


@pytest.mark.asyncio
async def test_re_retrieve_only_touches_failed_branches(monkeypatch):
    """重检索只重跑失败的分支，成功的分支不得重复调用。

    这条用行为断言而非检查返回值：重复调用是"看起来正确"的错误——
    结果一样，成本翻倍，只有数调用次数才看得见。
    """
    import src.orchestrator as orch

    calls = {"flights": 0, "hotels": 0, "attractions": 0}

    def _spy(name):
        async def _f(*a, **k):
            calls[name] += 1
            return []
        return _f

    monkeypatch.setattr(orch, "search_flights", _spy("flights"))
    monkeypatch.setattr(orch, "search_hotels", _spy("hotels"))
    monkeypatch.setattr(orch, "search_attractions", _spy("attractions"))
    monkeypatch.setattr(orch, "retrieve_guides", lambda *a, **k: [])

    from src.state.trip_state import TripState
    from src.validation import Severity, ValidationIssue, ValidationReport

    s = TripState(
        request_id="t", raw_query="q",
        parsed=ParsedConstraint(dest="东京", days=3),
        validation=ValidationReport(issues=[ValidationIssue(
            code="unverified_provenance", severity=Severity.ERROR,
            scope="itinerary", message="m",
        )]),
        retrieval_reports=[
            _rep("search_flights", TaskOutcome.TIMEOUT),
            _rep("search_hotels", TaskOutcome.OK),
            _rep("search_attractions", TaskOutcome.EMPTY),
        ],
    )

    out = await orch.re_retrieve_node(s)
    assert calls["flights"] == 1, "timeout 分支必须重跑"
    assert calls["hotels"] == 0, "成功分支不应重跑（结果一样，成本翻倍）"
    assert calls["attractions"] == 0, "empty 分支不应重跑（数据源已回答'没有'）"
    assert out["revision_round"] == 1
    assert out["recovery_action"] == "re_retrieve"