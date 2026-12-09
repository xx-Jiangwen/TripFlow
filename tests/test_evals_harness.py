"""评估 harness 自身测试。

harness 是所有指标的生产者：它静默算错比直接崩掉更危险，因为报告会
看起来一切正常。这里验证场景加载、fixture 回放、离线注入确实生效，
以及指标聚合的算术。
"""

import json
from pathlib import Path

import pytest

from evals.harness.llm_stub import ScriptedLLM, _classify
from evals.harness.report import render_report, summarize
from evals.harness.runner import run_all, run_scenario
from evals.harness.scenarios import SCENARIO_DIR, load_all, load_scenario

FIXTURE_DIR = Path(__file__).resolve().parent.parent / "evals" / "fixtures"


# --- 场景加载 ---

def test_scenarios_dir_exists():
    assert SCENARIO_DIR.is_dir()


def test_load_all_returns_scenarios():
    scens = load_all()
    ids = {s.id for s in scens}
    assert "unbooked-chengdu-4d" in ids
    assert "booked-tokyo-3d" in ids


def test_scenario_parses_expect_fields():
    s = load_scenario(SCENARIO_DIR / "unbooked-chengdu-4d.yaml")
    assert s.days == 4
    assert s.budget_cny == 6000
    assert s.dest == "成都"
    assert "flights" in s.requires
    assert s.query.startswith("帮我规划成都")


def test_booked_scenario_declares_locks():
    s = load_scenario(SCENARIO_DIR / "booked-tokyo-3d.yaml")
    assert s.stage == "booked"
    assert s.locks, "已预订场景必须声明锁定项，否则锁定校验无从验证"


def test_every_scenario_has_fixture():
    """场景与 fixture 必须一一对应，否则评估会静默跳过。"""
    for s in load_all():
        assert (FIXTURE_DIR / f"{s.id}.llm.json").exists(), f"{s.id} 缺少 fixture"


def test_fixtures_are_arithmetically_consistent():
    """fixture 的账目必须自洽。

    手工写过两次不自洽的 fixture，导致校验器报出看似"系统问题"的
    cost_*_inconsistent，污染了基线。这里自动挡住。
    """
    from evals.harness.fixture_lint import lint_all

    problems = lint_all()
    assert not problems, "fixture 自洽性检查失败: " + json.dumps(problems, ensure_ascii=False, indent=2)


def test_lint_covers_both_fixture_directories():
    """自洽性检查必须覆盖**两套** fixture 目录，不能只查旧的那套。

    这是漏网后补的护栏：``lint_all()`` 默认只扫 ``evals/fixtures/``，
    于是新集 ``fixtures_multiagent/`` 从未被检查过——新增的
    ``japan-unbooked-no-fabrication`` 带着"日花费 1800 ≠ 条目之和 1200"
    跑了很多轮而无人报警。这类问题正是本模块要防的（fixture 的账目错会被
    读成系统的 ``cost_*_inconsistent``），却因为长在新目录里而逃过检查。

    断言的是**检查范围**而非检查结果：结果全绿也可能是因为根本没查。
    """
    from evals.harness.fixture_lint import default_fixture_dirs, lint_fixture

    dirs = {p.name for p in default_fixture_dirs()}
    assert dirs == {"fixtures", "fixtures_multiagent"}, f"检查范围不全: {dirs}"

    # 两套目录里都必须真的有 fixture 被扫到，否则"覆盖到了"只是名义上的
    for d in default_fixture_dirs():
        fixtures = sorted(d.glob("*.llm.json"))
        assert fixtures, f"{d.name} 里没有 fixture 可查，覆盖声明落空"
        for f in fixtures:
            lint_fixture(f)  # 不得抛错（内嵌 JSON 解析失败会在此暴露）


def test_scenario_without_id_raises(tmp_path):
    p = tmp_path / "bad.yaml"
    p.write_text("turns:\n  - hi\n", encoding="utf-8")
    with pytest.raises(ValueError, match="id"):
        load_scenario(p)


def test_scenario_without_turns_raises(tmp_path):
    p = tmp_path / "bad.yaml"
    p.write_text("id: x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="turns"):
        load_scenario(p)


# --- fixture 回放 ---

def test_classify_routes_each_agent_prompt():
    from src.agents.intent_agent import SYSTEM_PROMPT as intent_p
    from src.agents.plan_agent import SYSTEM_PROMPT as plan_p
    from src.agents.param_extract import SYSTEM_PROMPT as param_p
    from src.agents.query_rewrite import SYSTEM_PROMPT as rw_p

    assert _classify(rw_p) == "query_rewrite"
    assert _classify(intent_p) == "intent"
    assert _classify(param_p) == "param_extract"
    assert _classify(plan_p) == "plan"


def test_classify_unknown_prompt_raises():
    """提示词改动必须让 fixture 失效暴露出来，而不是静默用错响应。"""
    with pytest.raises(KeyError):
        _classify("你是一个全新的助手")


@pytest.mark.asyncio
async def test_scripted_llm_returns_fixture_content():
    llm = ScriptedLLM.from_file("unbooked-chengdu-4d")
    from src.agents.intent_agent import SYSTEM_PROMPT
    out = await llm.chat(SYSTEM_PROMPT, "随便")
    assert json.loads(out)["intent"] == "travel"


@pytest.mark.asyncio
async def test_scripted_llm_returns_tool_calls():
    llm = ScriptedLLM.from_file("unbooked-chengdu-4d")
    from src.agents.param_extract import SYSTEM_PROMPT
    resp = await llm.chat_with_tools(SYSTEM_PROMPT, "成都4天预算6000")
    assert resp.tool_calls and resp.tool_calls[0].name == "travel_plan"
    args = json.loads(resp.tool_calls[0].arguments)
    assert args["dest"] == "成都" and args["days"] == 4


@pytest.mark.asyncio
async def test_scripted_llm_records_calls():
    llm = ScriptedLLM.from_file("unbooked-chengdu-4d")
    from src.agents.intent_agent import SYSTEM_PROMPT
    await llm.chat(SYSTEM_PROMPT, "x")
    assert len(llm.calls) == 1
    assert llm.calls[0].agent == "intent"


@pytest.mark.asyncio
async def test_scripted_llm_uses_last_plan_variant():
    """plan fixture 是数组，重试时应取最后一个（成功）响应。"""
    llm = ScriptedLLM.from_file("unbooked-chengdu-4d")
    from src.agents.plan_agent import SYSTEM_PROMPT
    out = await llm.chat(SYSTEM_PROMPT, "x")
    assert "成都" in out


def test_missing_fixture_file_raises():
    with pytest.raises(FileNotFoundError):
        ScriptedLLM.from_file("no-such-scenario")


# --- 端到端离线运行 ---

@pytest.mark.asyncio
async def test_run_scenario_offline_produces_metrics():
    s = load_scenario(SCENARIO_DIR / "unbooked-chengdu-4d.yaml")
    r = await run_scenario(s)
    assert r.error is None, r.error
    assert r.days_actual == 4
    assert r.llm_calls > 0
    assert r.elapsed_s >= 0


@pytest.mark.asyncio
async def test_offline_run_needs_no_api_key(monkeypatch):
    """离线模式必须能在无任何 key 的情况下跑通——这是可复现性的前提。"""
    for k in ("ANTHROPIC_API_KEY", "DASHSCOPE_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    r = await run_scenario(load_scenario(SCENARIO_DIR / "unbooked-chengdu-4d.yaml"))
    assert r.error is None, r.error


@pytest.mark.asyncio
async def test_patches_are_reverted_after_run():
    """离线注入不能污染后续真实调用。"""
    import src.orchestrator as orch_mod
    original = orch_mod.LLM
    await run_scenario(load_scenario(SCENARIO_DIR / "unbooked-chengdu-4d.yaml"))
    assert orch_mod.LLM is original


@pytest.mark.asyncio
async def test_run_scenario_never_raises_on_failure(monkeypatch):
    """评估套件要记录失败，而不是整体崩掉。"""
    s = load_scenario(SCENARIO_DIR / "unbooked-chengdu-4d.yaml")
    import evals.harness.runner as runner_mod
    monkeypatch.setattr(runner_mod.ScriptedLLM, "from_file",
                        classmethod(lambda cls, *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))))
    r = await run_scenario(s)
    assert r.ok is False
    assert "boom" in (r.error or "")


@pytest.mark.asyncio
async def test_run_all_covers_every_scenario():
    results = await run_all()
    assert len(results) == len(load_all())


@pytest.mark.asyncio
async def test_chengdu_scenario_reports_missing_candidate_data():
    """基线事实：mock 数据只覆盖东京/大阪，成都候选应为空且被如实记录。"""
    r = await run_scenario(load_scenario(SCENARIO_DIR / "unbooked-chengdu-4d.yaml"))
    assert r.flights == 0 and r.hotels == 0 and r.attractions == 0
    assert any("requires[flights]" in e for e in r.errors)


@pytest.mark.asyncio
async def test_rag_hits_destination_source():
    """Agent 3 修复：成都查询必须命中成都攻略。

    修复前（基线）：RAG 对成都查询返回东京/大阪攻略，来源命中 0/5——
    库里只有东京/大阪两篇，纯向量检索必然返回它们且返回非空，下游
    无法分辨"找到了"与"没找到却硬凑"。修复后按城市硬过滤。
    """
    r = await run_scenario(load_scenario(SCENARIO_DIR / "unbooked-chengdu-4d.yaml"))
    assert r.rag_chunks > 0
    assert r.rag_relevant_sources == r.rag_chunks
    assert all("成都" in s for s in r.rag_sources), f"来源应全是成都: {r.rag_sources}"


# --- 指标聚合 ---

def _fake_result(**overrides):
    """构造 RunResult 形状的测试替身，补齐 summarize/render 需要的字段。"""
    from evals.harness.runner import RunResult
    base = dict(
        scenario_id="demo", stage="unbooked", ok=True, error=None,
        dest="X", days_requested=3, days_actual=3, budget_cny=500,
        total_cost=100.0, cost_ratio=0.2, flights=1, hotels=1, attractions=2,
        rag_chunks=5, rag_sources=["a.md"], rag_relevant_sources=1,
        itinerary_status="ok", item_sources={"search": 3},
        stage_detected="researching", expected_stage=None, stage_reason="r",
        locks_detected=[], locks_expected=[], lock_recall=None,
        validation_passed=True, validation_issue_codes={},
        scenario_validation_passed=True, scenario_issue_codes={},
        initial_issue_codes={}, revision_rounds=0, revision_converged=None,
        validation_history=[],
        elapsed_s=1.0, node_timings={}, llm_calls=3,
        llm_calls_by_agent={}, errors=[],
    )
    base.update(overrides)
    return RunResult(**base)


def test_summarize_arithmetic():
    results = [
        _fake_result(ok=True, elapsed_s=1.0, llm_calls=3),
        _fake_result(ok=False, elapsed_s=3.0, llm_calls=5,
                     scenario_validation_passed=False),
    ]
    s = summarize(results)
    assert s["scenarios"] == 2
    assert s["passed"] == 1
    assert s["pass_rate"] == 0.5
    assert s["avg_elapsed_s"] == 2.0
    assert s["total_llm_calls"] == 8
    assert s["validation_pass_rate"] == 0.5


def test_summarize_revision_convergence():
    """修订收敛率只统计发生过修订的场景，不与未修订场景混合。"""
    results = [
        _fake_result(revision_rounds=1, revision_converged=True),
        _fake_result(revision_rounds=2, revision_converged=False),
        _fake_result(revision_rounds=0, revision_converged=None),
    ]
    s = summarize(results)
    assert s["revision_attempted"] == 2
    assert s["revision_converged"] == 1
    assert s["revision_convergence_rate"] == 0.5


def test_summarize_no_revision_means_none_rate():
    s = summarize([_fake_result()])
    assert s["revision_attempted"] == 0
    assert s["revision_convergence_rate"] is None


def test_summarize_lock_recall_average():
    results = [
        _fake_result(lock_recall=1.0),
        _fake_result(lock_recall=0.5),
        _fake_result(lock_recall=None),   # 无锁定项的场景不计入
    ]
    assert summarize(results)["lock_recall_avg"] == 0.75


def test_scenario_asserts_revision_cap():
    """场景声明 max_revision_rounds 就必须真的断言，否则是个摆设。

    回归：`booked-tokyo-revision-converges.yaml` 曾声明该字段但没有任何
    代码读取它，超轮数的运行会被静默判为通过。
    """
    from evals.harness.scenarios import load_scenario

    s = load_scenario(SCENARIO_DIR / "booked-tokyo-revision-converges.yaml")
    assert s.max_revision_rounds == 2
    assert s.check_run(_fake_result(revision_rounds=3)) != []
    assert s.check_run(_fake_result(
        revision_rounds=1, revision_converged=True,
    )) == []


def test_scenario_asserts_declared_convergence():
    """显式声明 revision_converged 的场景，收敛不符要判失败。"""
    from evals.harness.scenarios import load_scenario

    s = load_scenario(SCENARIO_DIR / "booked-tokyo-3d.yaml")
    assert s.expect_revision_converged is False
    assert s.check_run(_fake_result(revision_rounds=2, revision_converged=True)) != []


def test_scenario_without_convergence_declaration_is_not_asserted():
    from evals.harness.scenarios import load_scenario

    s = load_scenario(SCENARIO_DIR / "unbooked-chengdu-4d.yaml")
    assert s.expect_revision_converged is None
    assert s.check_run(_fake_result(revision_rounds=0, revision_converged=None)) == []


def test_locked_scenario_asserts_scenario_truth_validation():
    """声明了 locks 的场景，必须按真值口径校验——这是抓锁定漏识别的唯一手段。"""
    from evals.harness.scenarios import load_scenario

    s = load_scenario(SCENARIO_DIR / "booked-tokyo-3d.yaml")
    assert s.locks
    # 流水线口径通过、真值口径失败 → 必须报错
    out = s.check_run(_fake_result(
        locks_expected=["flight:X"],
        validation_passed=True, scenario_validation_passed=False,
        scenario_issue_codes={"locked_item_dropped": 1},
    ))
    assert any("locked_item_dropped" in f for f in out)


def test_summarize_stage_accuracy_only_counts_declared():
    results = [
        _fake_result(expected_stage="booked", stage_detected="booked"),
        _fake_result(expected_stage="booked", stage_detected="researching"),
        _fake_result(expected_stage=None, stage_detected="unknown"),
    ]
    assert summarize(results)["stage_detection_accuracy"] == 0.5


def test_cli_writes_report_file(tmp_path, monkeypatch):
    """回归：--report 曾被解析但从未使用，报告静默不落盘。"""
    import sys as _sys
    from evals import run_evals

    out_json = tmp_path / "r.json"
    out_md = tmp_path / "r.md"
    monkeypatch.setattr(_sys, "argv", [
        "run_evals", "--quiet", "--json", str(out_json), "--report", str(out_md),
    ])
    run_evals.main()
    assert out_json.exists()
    assert out_md.exists(), "--report 未写出文件"
    assert "离线评估报告" in out_md.read_text(encoding="utf-8")


def test_render_report_marks_failures_and_mode():
    text = render_report([_fake_result(
        ok=False,
        days_requested=3, days_actual=2,
        validation_passed=False, scenario_validation_passed=False,
        validation_issue_codes={"day_count_mismatch": 1},
        scenario_issue_codes={"day_count_mismatch": 1},
        errors=["requires[flights] 为空"],
        rag_sources=["东京攻略.md"], rag_relevant_sources=0, rag_chunks=5,
        item_sources={"search": 3},
    )])
    assert "offline-scripted-llm" in text
    assert "FAIL" in text
    assert "requires[flights] 为空" in text
    assert "day_count_mismatch" in text
    assert "东京攻略.md" in text


def test_render_report_uses_scenario_truth_not_pipeline_verdict():
    """报告里的校验列必须取真值口径。

    流水线口径用的是系统自己识别的锁定项：识别失败时会"自证清白"通过。
    若报告展示的是它，锁定漏识别就会在报告里彻底隐形。
    """
    text = render_report([_fake_result(
        validation_passed=True, validation_issue_codes={},
        scenario_validation_passed=False,
        scenario_issue_codes={"locked_item_dropped": 1},
    )])
    assert "locked_item_dropped" in text
    row = next(l for l in text.splitlines() if l.startswith("demo "))
    assert "FAIL" in row, "校验列应显示真值口径的 FAIL"


def test_report_surfaces_fabricated_bookings_even_when_delivery_is_clean():
    """兜底移除过的场景必须仍然展开，并印出模型编造了什么。

    防的是"修得太好以至于观测不到"：移除之后所有判定口径都干净了
    （``ok=True``、``validation_passed=True``、无 errors、无 issue），
    详情段按"干净就跳过"的规则会把整个场景筛掉，报告上只剩一个 PASS。
    读起来像这个场景什么都没测出来——而它测的恰恰是"模型会编造机酒"。
    """
    text = render_report([_fake_result(
        ok=True, days_actual=3, user_reply="", item_types={"poi": 3},
        validation_history=[{
            "round": 0, "passed": True, "codes": {}, "error_codes": [],
            "detected_codes": {"fabricated_booking": 1},
            "stripped": ["第1天「某酒店」(住宿)"],
        }],
    )])
    assert "模型编造机酒" in text, "编造证据必须出现在报告里"
    assert "某酒店" in text, "被移除的条目必须点名"


def test_empty_clarification_reply_is_not_flagged_when_itinerary_exists():
    """行程已生成时，澄清回复为空不是缺陷——不得印成"⚠ 空回复"。

    ``user_reply`` 观测的是澄清通道，而行程是另一条用户可见通道。不加区分
    地报"空回复"，会让一个正常 PASS 的场景读起来像缺陷（实际误标过）。
    """
    # 用实测场景的形状：有编造证据 → 必然进详情段，因此这一行**一定会**被渲染。
    # 全绿场景会被详情段跳过，那样断言的其实是"什么都没印"，测不到东西。
    shown = dict(
        ok=True, days_actual=3, user_reply="",
        validation_history=[{
            "round": 0, "passed": True, "codes": {}, "error_codes": [],
            "detected_codes": {"fabricated_booking": 1},
            "stripped": ["第1天「某酒店」(住宿)"],
        }],
    )
    ok_text = render_report([_fake_result(**shown)])
    assert "空回复" not in ok_text, "行程已生成，不该报空回复"
    assert "行程已生成" in ok_text

    bad_text = render_report([_fake_result(**{**shown, "days_actual": 0})])
    assert "空回复" in bad_text, "没有行程也没有回复才是真缺陷"
