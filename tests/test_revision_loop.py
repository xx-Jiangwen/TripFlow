"""修订闭环测试（Phase 4）。

关键要求来自路线文档：
- 修订失败时只向规划 Agent 提供具体问题和受影响范围；
- 限制修订轮数，达上限后返回部分结果，不无限循环；
- 修订不能破坏用户锁定条件。

这些是"能发现错误"之后"能否修好"的部分——比校验本身更容易出错，
因为它涉及循环控制。
"""

import pytest

from src.config_limits import MAX_REVISION_ROUNDS
from src.models import DayPlan, Itinerary, PlanItem
from src.state.trip_state import TripState
from src.orchestrator import route_after_validate
from src.validation import Severity, ValidationIssue, ValidationReport


def _issue(code="locked_item_dropped", severity=Severity.ERROR):
    return ValidationIssue(code=code, severity=severity, scope="itinerary", message=code)


def _report(issues=None):
    return ValidationReport(issues=issues or [])


def _state(validation=None, revision_round=0):
    return TripState(request_id="t", raw_query="q", validation=validation,
                     revision_round=revision_round)


# --- 路由决策 ---

def test_passed_validation_finishes():
    assert route_after_validate(_state(_report())) == "done"


def test_failed_validation_triggers_revision():
    assert route_after_validate(_state(_report([_issue()]))) == "revise"


def test_no_report_finishes():
    """未跑校验时应结束，不能空转。"""
    assert route_after_validate(_state(None)) == "done"


def test_revision_stops_at_cap():
    s = _state(_report([_issue()]), revision_round=MAX_REVISION_ROUNDS)
    assert route_after_validate(s) == "done"


def test_revision_continues_below_cap():
    s = _state(_report([_issue()]), revision_round=MAX_REVISION_ROUNDS - 1)
    assert route_after_validate(s) == "revise"


def test_warnings_alone_do_not_trigger_revision():
    """只有 warning 时不应触发修订——那会白烧模型调用。"""
    warn = ValidationIssue(code="w", severity=Severity.WARNING, scope="s", message="m")
    assert route_after_validate(_state(_report([warn]))) == "done"


def test_cap_is_positive():
    assert MAX_REVISION_ROUNDS >= 1


# --- 与图集成的行为（离线回放） ---

@pytest.mark.asyncio
async def test_revision_converges_and_records_rounds():
    """初版丢锁定 → 自动修订 → 收敛通过。"""
    from evals.harness.runner import run_scenario
    from evals.harness.scenarios import SCENARIO_DIR, load_scenario

    s = load_scenario(SCENARIO_DIR / "booked-tokyo-revision-converges.yaml")
    r = await run_scenario(s)
    assert r.error is None, r.error
    assert r.revision_rounds >= 1, "应至少修订一轮"
    assert r.revision_converged is True, "修订应收敛"
    assert r.validation_passed is True
    assert r.ok


@pytest.mark.asyncio
async def test_non_converging_planner_stops_at_cap():
    """planner 始终不遵守锁定时，应停止重试并返回部分结果。

    **不强求恰好用满上限**。这里的 fixture 是"无视锁定的 planner"，
    每轮都产出同样的 `locked_kind_missing`——再用同样的输入重跑一遍
    只会得到同样的结果。系统在**发现问题码无变化**时就停，比烧满
    轮数更正确，也更省调用。真正要保证的契约是：
    > 停得住、有上限、未解决问题被如实保留。
    """
    from evals.harness.runner import run_scenario
    from evals.harness.scenarios import SCENARIO_DIR, load_scenario

    s = load_scenario(SCENARIO_DIR / "booked-tokyo-3d.yaml")
    r = await run_scenario(s)
    assert 1 <= r.revision_rounds <= MAX_REVISION_ROUNDS, (
        f"应在上限内停止，实际 {r.revision_rounds} 轮"
    )
    assert r.revision_converged is False
    assert r.validation_passed is False
    assert not r.ok
    # 仍未解决的问题要能被观察到，而不是静默吞掉
    assert "locked_kind_missing" in r.validation_issue_codes
    # 真值口径也应判失败（用户确实已订的航班被丢了）
    assert r.scenario_validation_passed is False
    assert "locked_item_dropped" in r.scenario_issue_codes


@pytest.mark.asyncio
async def test_revision_does_not_break_locks():
    """修订后锁定项必须仍在行程中——修订不能以破坏硬约束为代价。"""
    from evals.harness.runner import run_scenario
    from evals.harness.scenarios import SCENARIO_DIR, load_scenario

    s = load_scenario(SCENARIO_DIR / "booked-tokyo-revision-converges.yaml")
    r = await run_scenario(s)
    assert "locked_kind_missing" not in r.validation_issue_codes
    assert "locked_item_dropped" not in r.scenario_issue_codes
    assert r.scenario_validation_passed is True
    # 行程中应保留 confirmed 来源的条目
    assert r.item_sources.get("confirmed", 0) >= 2


@pytest.mark.asyncio
async def test_revision_increases_llm_calls():
    """修订必须有成本，且成本可观测——这是评估要记录的数字。"""
    from evals.harness.runner import run_scenario
    from evals.harness.scenarios import SCENARIO_DIR, load_scenario

    base = await run_scenario(load_scenario(SCENARIO_DIR / "booked-tokyo-locked-planner.yaml"))
    revised = await run_scenario(load_scenario(SCENARIO_DIR / "booked-tokyo-revision-converges.yaml"))
    assert base.revision_rounds == 0
    assert revised.llm_calls > base.llm_calls


@pytest.mark.asyncio
async def test_no_revision_when_first_draft_passes():
    """首个 draft 就通过时不应有多余修订调用。"""
    from evals.harness.runner import run_scenario
    from evals.harness.scenarios import SCENARIO_DIR, load_scenario

    r = await run_scenario(load_scenario(SCENARIO_DIR / "booked-tokyo-locked-planner.yaml"))
    assert r.revision_rounds == 0
    assert r.validation_passed is True


# --- 历史记录 ---

@pytest.mark.asyncio
async def test_validation_history_records_each_round():
    from evals.harness.runner import run_scenario
    from evals.harness.scenarios import SCENARIO_DIR, load_scenario

    s = load_scenario(SCENARIO_DIR / "booked-tokyo-revision-converges.yaml")
    r = await run_scenario(s)
    # 收敛场景：第0轮失败 + 第1轮通过 => 2 条历史
    assert r.revision_converged is True
    assert r.initial_issue_codes, "应记录首轮问题"
    assert "locked_kind_missing" in r.initial_issue_codes
