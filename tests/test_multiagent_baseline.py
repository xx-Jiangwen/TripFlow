"""新路线（Multi-Agent：需求澄清 + 多城市规划）基线测试。

这些测试守护两件事：

1. **新场景集的机制**——用户可见输出、不得猜测生成、场景/fixture 分目录
   隔离。机制错了，差距清单就不可信。
2. **已知差距的定性**——需求澄清尚未实现。把差距写成测试而不是只写文档，
   是为了让"M1 落地后这条会翻绿"成为可验证的事实，而不是自我声明。

刻意**不**断言"当前应当失败"。断言失败会奖励不作为：任何让系统更早
崩掉的改动都能让这种测试继续通过。这里断言的是**缺陷的精确形状**
（reply 为空、参数不全），M1 修好后只需删掉这一条，其余照常。
"""

import json
import pytest

from evals.harness.llm_stub import ScriptedLLM, _classify, fixture_dir_for_scenario
from evals.harness.runner import run_scenario
from evals.harness.scenarios import (
    SCENARIO_DIR,
    SCENARIO_DIR_MULTIAGENT,
    load_all,
    load_all_multiagent,
    load_scenario,
)


# --- 隔离：两套场景集必须互不污染 ---

def test_multiagent_scenarios_are_in_their_own_directory():
    """新场景集与旧基线分目录：合并会让通过率失去含义。

    旧集衡量机酒比价链路，新集衡量需求澄清；两个分母里的场景不在考同一
    件事。新路线 §M0 明确要求两者不混用。
    """
    assert SCENARIO_DIR_MULTIAGENT.is_dir()
    assert SCENARIO_DIR_MULTIAGENT != SCENARIO_DIR
    old_ids = {s.id for s in load_all()}
    new_ids = {s.id for s in load_all_multiagent()}
    assert new_ids, "新场景集不得为空"
    assert not (old_ids & new_ids), f"场景 id 冲突: {old_ids & new_ids}"


def test_old_baseline_is_untouched_by_new_scenarios():
    """旧基线场景集内容不变——它是已冻结的对照基准。"""
    assert len(load_all()) == 4, "旧基线是 4 个场景，新增不应混入"


def test_fixture_dir_is_derived_from_scenario_dir():
    """fixture 目录由场景目录推导，两套场景各找各的。

    用全局常量会静默失效：新场景去找旧 fixture 目录，报"缺 fixture"——
    看起来像漏提交文件，实际是路径规则没覆盖新目录。
    """
    old = fixture_dir_for_scenario(SCENARIO_DIR / "booked-tokyo-3d.yaml")
    new = fixture_dir_for_scenario(SCENARIO_DIR_MULTIAGENT / "japan-first-visit-unplanned.yaml")
    assert old.name == "fixtures"
    assert new.name == "fixtures_multiagent"
    assert new != old


def test_every_multiagent_scenario_has_fixture():
    for s in load_all_multiagent():
        d = fixture_dir_for_scenario(s.path)
        assert (d / f"{s.id}.llm.json").exists(), f"{s.id} 缺少 fixture"


def test_multiagent_fixtures_are_well_formed():
    """fixture 必须能在**每一轮**被 stub 分派——缺键会在运行中途才炸。

    不能只检查裸键是否存在：多轮 fixture 用 ``<agent>@N`` 声明"第 N 轮用这个
    响应"，压根没有裸 ``query_rewrite`` 键。按裸键查会把合法的多轮写法误判为
    格式错误，而真正的缺失（某一轮没声明、回落到不存在的裸键）反而漏掉。
    所以这里直接问 stub 本身能不能解析每一项，而不是另写一套键名规则——
    两套规则会各自演化，测试守的就不再是真实分派行为。
    """
    for s in load_all_multiagent():
        d = fixture_dir_for_scenario(s.path)
        data = json.loads((d / f"{s.id}.llm.json").read_text(encoding="utf-8"))
        stub = ScriptedLLM(data, scenario_id=s.id)
        for turn in range(len(s.turns)):
            stub.set_turn(turn)
            for agent in ("query_rewrite", "intent"):
                key, _ = stub._spec(agent)  # 缺键时抛 KeyError
                assert key, f"{s.id} 第 {turn} 轮的 {agent} 无法分派"


# --- 机制：marker 覆盖 ---

def test_incomplete_path_agent_is_replayable():
    """参数不完整路径的降级 agent 必须能回放。

    这条是需求澄清评估的**前置**：``route_by_intent`` 在参数不全时把流程
    交给旧解析器（``parse`` 节点），而该 agent 此前未登记 marker，于是任何
    "参数不全"的场景都会在离线回放里直接抛 KeyError——整条澄清路径不可
    评估。发现方式不是读代码，是拿真实输入跑了一次。
    """
    from src.agents.parse_agent import SYSTEM_PROMPT

    assert _classify(SYSTEM_PROMPT) == "parse"


def test_every_llm_calling_agent_has_a_marker():
    """所有会调 LLM 的 agent 都必须登记，否则离线回放会漏掉整条路径。"""
    from src.agents.intent_agent import SYSTEM_PROMPT as intent_p
    from src.agents.param_extract import SYSTEM_PROMPT as param_p
    from src.agents.parse_agent import SYSTEM_PROMPT as parse_p
    from src.agents.plan_agent import SYSTEM_PROMPT as plan_p
    from src.agents.query_rewrite import SYSTEM_PROMPT as rewrite_p

    for prompt in (intent_p, param_p, parse_p, plan_p, rewrite_p):
        assert _classify(prompt), "未登记的 agent prompt"


# --- 用户可见输出：新路线 M1 的核心观测点 ---

@pytest.mark.asyncio
async def test_partial_input_returns_no_itinerary():
    """用户没说城市和天数时，不得生成行程。

    猜出来的行程比"没有行程"更糟：它看起来像一份真实计划，用户可能真的
    照着走。断言 days_actual 为 0，即系统没有硬凑一份出来。
    """
    sc = load_scenario(SCENARIO_DIR_MULTIAGENT / "japan-first-visit-unplanned.yaml")
    r = await run_scenario(sc)
    assert r.error is None, r.error
    assert r.days_actual == 0, f"信息不足却生成了 {r.days_actual} 天行程"


@pytest.mark.asyncio
async def test_known_gap_clarification_never_reaches_the_user():
    """**已知差距（M1 目标）**：澄清内容被写进日志，没走到用户手里。

    用户说"我想去日本玩"。系统识别为 travel、参数提取判定不完整（缺
    dest/days）、降级到旧解析器、旧解析器按白名单拒绝"日本"——然后
    **把澄清需求写进 errors 日志，编排层的 reply 留空**。

    注意分辨两个层次（写错会把缺陷定性错）：
    - 编排层（本测试观测的层）``user_reply`` 为空；
    - API 层（``api.py:90``）有兜底套话「还需要一些信息，请继续~」，
      所以真实用户看到的是**一句无信息量的套话**，而不是空白。

    无论哪层，用户都拿不到"缺的是城市"这个信息。

    本测试固化缺陷的**精确形状**，而不是"它会失败"：
    - ``param_complete is False``：系统自知信息不足；
    - ``user_reply`` 为空：有用的追问没有出现在面向用户的字段里；
    - 澄清文本确实存在，只是出现在 ``errors`` 中。

    M1 落地后，本测试应改为断言 ``user_reply`` 非空且含城市熟悉度选项。
    """
    sc = load_scenario(SCENARIO_DIR_MULTIAGENT / "japan-first-visit-unplanned.yaml")
    r = await run_scenario(sc)

    assert r.param_complete is False, "系统应判定信息不足"
    assert r.failed_asking is True, "应标记为'该问却没问'"
    assert r.user_reply.strip() == "", "已知差距：编排层未给出面向用户的追问"
    # 澄清内容并非不存在，而是被放错了地方——这正是它难以被察觉的原因
    assert any("请确认目的地" in e for e in r.errors), (
        "澄清文本应在 errors 中（这才是缺陷的形状：内容有、通道错）"
    )


@pytest.mark.asyncio
async def test_complete_input_still_plans_without_asking():
    """**阳性对照**：信息一次给全时必须直接规划，不得追问。

    新集此前全是红测，没有东西能挡住"为了修澄清把完整路径改坏"。M1 会把
    ``incomplete`` 的路由目标从旧解析器改到 ``ask``——改动最贴近的就是
    这条路径。本测试是它的回归护栏，必须始终为绿。
    """
    sc = load_scenario(SCENARIO_DIR_MULTIAGENT / "japan-known-city-complete.yaml")
    r = await run_scenario(sc)
    assert r.error is None, r.error
    # 断言"整体通过"而不是只挑几个字段看：阳性对照的全部意义就是**它必须是绿的**。
    # 只断言 days_actual 会漏掉这样一种回归——路由被改坏后 parse 节点抛异常，
    # 但它不清空已有 parsed，流程用旧参数照常跑完，行程仍是 3 天，测试照过。
    # （实测确认：把路由改成无条件走 parse 后 days_actual 仍为 3，但 failed_nodes
    # 非空，故此处的 r.ok 是唯一能翻红的断言。）
    assert r.ok, f"阳性对照必须通过，实际失败于: {r.failed_nodes or r.errors}"
    assert r.param_complete is True, "城市与天数都给全，应判定参数完整"
    assert r.days_actual == 3, f"应生成 3 天行程，实际 {r.days_actual}"
    assert not r.failed_asking, "信息完整时不应触发追问"
    assert r.scenario_validation_passed is True, r.scenario_issue_codes


@pytest.mark.asyncio
async def test_negative_and_positive_itinerary_expectations_are_opposite():
    """两个场景的行程期望必须相反，否则断言形同虚设。

    一个要"绝不生成"（信息不足），一个要"必须生成"（信息完整）。若两者
    都写成宽松断言，中间任何行为都能同时满足它们——测试要能区分状态。
    """
    gap = load_scenario(SCENARIO_DIR_MULTIAGENT / "japan-first-visit-unplanned.yaml")
    ok = load_scenario(SCENARIO_DIR_MULTIAGENT / "japan-known-city-complete.yaml")
    assert gap.expect_no_itinerary is True and gap.expect_itinerary is False
    assert ok.expect_itinerary is True and ok.expect_no_itinerary is False
    assert gap.expect_asks_user is True and ok.expect_asks_user is False


@pytest.mark.asyncio
async def test_multiagent_scenario_fails_only_on_declared_gap():
    """场景失败必须来自**已声明**的差距，不能是崩溃或意外问题。

    区分"实现进度不够"与"系统坏了"：前者是有序的差距清单，后者需要
    立刻处理。这条挡住把崩溃伪装成已知差距。
    """
    sc = load_scenario(SCENARIO_DIR_MULTIAGENT / "japan-first-visit-unplanned.yaml")
    r = await run_scenario(sc)
    assert r.error is None, f"场景不应崩溃: {r.error}"
    assert r.llm_calls >= 1, "至少应有一次模型调用（意图识别）"
    # 唯一被允许的失败原因：该追问却没问
    assert any("应向用户追问" in e for e in r.errors), r.errors


# --- 五个场景的机制与已知差距 ---

def test_m0_requires_five_scenarios_and_all_exist():
    """路线 §M0 逐字要求五个场景。少一个就不是"在按计划推进"。

    把清单写成断言，是为了让"还剩几个没建"成为可验证事实：
    靠记忆汇报进度时，漏掉的那个不会被发现。
    """
    ids = {s.id for s in load_all_multiagent()}
    assert len(ids) == 5, f"应有 5 个新场景，实际 {len(ids)}: {sorted(ids)}"
    for required in (
        "japan-first-visit-unplanned",   # 首次出行
        "japan-known-city-complete",     # 已知城市
        "japan-returning-explorer",      # 回访探索
        "japan-unbooked-no-fabrication", # 已订/未订
        "japan-change-mind",             # 用户中途改口
    ):
        assert required in ids, f"缺少场景 {required}"


def test_multi_turn_scenario_is_declared_multi_turn():
    """"中途改口"必须真的多轮，否则它测不到改口。

    ``Scenario.query`` 只返回 ``turns[0]``。若 runner 退回单轮执行，这个场景
    会变成"第一轮就规划完"，改口那句话永远不被执行——而它恰好是唯一断言
    "第二阶段行为"的场景。这条挡住那种静默退化。
    """
    sc = load_scenario(SCENARIO_DIR_MULTIAGENT / "japan-change-mind.yaml")
    assert len(sc.turns) == 2, "改口场景需要两轮（先说东京，再改大阪）"
    assert "大阪" in sc.turns[1], "第二轮才是改口"


def test_multiturn_fixture_keys_are_turn_scoped():
    """多轮 fixture 必须按轮次声明会在轮间变化的 agent。

    参数提取两轮不同（东京 → 大阪）却只写了裸键时，第二轮会拿到第一轮的
    响应，场景变成"改口后仍然去东京"——它照常跑完，只是测的不是改口。
    这类错误不会抛异常，只会让断言失去意义。
    """
    d = fixture_dir_for_scenario(SCENARIO_DIR_MULTIAGENT / "japan-change-mind.yaml")
    data = json.loads((d / "japan-change-mind.llm.json").read_text(encoding="utf-8"))
    assert "param_extract@0" in data and "param_extract@1" in data
    args0 = data["param_extract@0"]["tool_calls"][0]["arguments"]
    args1 = data["param_extract@1"]["tool_calls"][0]["arguments"]
    assert args0["dest"] != args1["dest"], "两轮目的地必须不同，否则改口没被表达"


@pytest.mark.asyncio
async def test_query_rewrite_receives_history_on_later_turns():
    """多轮 harness 必须把**已发生的轮次**作为历史交给后续轮次。

    这条抓的是一个 off-by-one：给下一轮准备历史时若传 ``qi``（而不是
    ``qi+1``），第 1 轮会拿到"还没有任何历史"。后果不是报错——
    ``query_rewrite`` 在无历史时**短路返回、不调模型**（``query_rewrite.py:29``），
    于是整个多轮场景里"跨轮改写"这条能力**从不被触发**，而所有指标看起来
    正常：场景照常跑完两轮，只是第二轮的重写器看到了空的对话。

    观测方式：直接记录 agent 函数收到的 ``history`` 实参。断言它不是 None，
    且含上一轮的用户发言——这是"多轮"区别于"连着跑两次单轮"的唯一证据。
    """
    import src.orchestrator as orch_mod
    from src.agents.query_rewrite import query_rewrite as real_qr

    seen: list[str | None] = []

    async def spy(llm, q, history=None):
        seen.append(history)
        return await real_qr(llm, q, history=history)

    sc = load_scenario(SCENARIO_DIR_MULTIAGENT / "japan-change-mind.yaml")
    orig = orch_mod.query_rewrite
    orch_mod.query_rewrite = spy
    try:
        r = await run_scenario(sc)
    finally:
        orch_mod.query_rewrite = orig

    assert r.error is None, r.error
    assert len(seen) == len(sc.turns), f"每轮都应经过 query_rewrite，实际 {len(seen)} 次"
    assert seen[0] is None, "首轮无历史（与生产端新会话一致）"
    assert seen[1], "第二轮必须拿到历史，否则跨轮改写从不触发"
    assert "东京" in seen[1], "历史里应含上一轮的用户发言"


@pytest.mark.asyncio
async def test_change_of_mind_is_not_mistaken_for_cancellation():
    """改口换城市不得被判为取消旅行（M0 修复项，已翻绿）。

    用户说"不去东京了，改去大阪"。旧判据 ``(不|别)(去|玩|规划).{0,2}了``
    把宾语槽写成"可有可无的任意两字"，于是匹配到"不去东京了"→ 判为放弃
    旅行 → 直接 ``__end__``。实测第二轮 ``param_extract`` **已正确提取
    ``dest=大阪, days=3``**，却被整轮丢弃：无行程、无回复、errors 为空。

    修法是把判据从"出现了『不…了』句式"改为"**否定对象是什么**"：
    ``不去东京了`` 否定目的地（改口），``不去了`` 否定旅行本身（取消）。
    两者字面几乎相同，差别只在动词与"了"之间有没有宾语。

    取舍依据是**误判代价不对称**：把改口误判为取消，用户整轮输入被静默
    丢弃且无从察觉；把取消误判为改口，最多多问一句。所以判据收紧到只认
    "否定旅行本身"，宁可漏判取消。

    断言**行程确实生成了**（而不是只断言"没被判取消"）：后者可以被
    "两侧都判不取消、流程照样跑空"满足，那并没有修好用户的问题——
    用户要的是改口之后拿到行程。
    """
    sc = load_scenario(SCENARIO_DIR_MULTIAGENT / "japan-change-mind.yaml")
    r = await run_scenario(sc)
    assert r.error is None, r.error
    assert r.cancelled is False, "改口换城市被误判为取消旅行"
    assert r.silent_drop is False, "参数已齐全，不该无行程也无回复"
    assert r.ok, f"改口后应正常产出行程，实际失败于: {r.errors}"
    assert r.days_actual == 3, f"应生成 3 天行程，实际 {r.days_actual}"
    assert r.item_types.get("poi"), "正向对照：改口后的行程必须有内容"
    # 改口的语义必须落到**目的地**上：旧路径丢弃了已提取的 dest=大阪。
    # 用 `dest_parsed`（系统实际解析结果）而不是 `dest`（场景声明的真值）——
    # 后者只能证明 fixture 写对了，证明不了系统改口成功。
    assert r.dest_parsed == "大阪", (
        f"改口后的目的地应解析为 大阪，实际 {r.dest_parsed!r}"
    )


@pytest.mark.asyncio
async def test_unbooked_flight_hotel_must_not_be_fabricated():
    """用户没订机酒时，未确认的机酒不得到达用户（M0 修复项，已翻绿）。

    正对审计 §5 的实证违反：机酒分支全部 ``EMPTY``，planner 仍补出
    「浅草附近酒店」(search:mcp) 与「返程航班」(llm:推理)。修复分三层，
    本测试覆盖的是**最后一层**——确定性兜底：

    1. 提示词：未订机酒时不再把机酒候选列进「搜索结果」，改为标注"保持未知"；
    2. 校验：``fabricated_booking``（ERROR）如实记录模型编造了什么；
    3. 兜底：``strip_unconfirmed_booking_items`` 在**校验之后**移除条目。

    为什么断言"最终行程"而不是"校验发现了问题"：只报不删，用户最终拿到的
    仍是那份编造了机酒、状态却是 ``ok`` 的行程——修订轮数用尽后照发。
    缺陷被记录下来，但用户仍被误导，等于没修。
    """
    sc = load_scenario(SCENARIO_DIR_MULTIAGENT / "japan-unbooked-no-fabrication.yaml")
    r = await run_scenario(sc)
    assert r.error is None, r.error
    assert r.ok, f"应为 PASS，实际失败于: {r.errors}"
    # 核心断言：编造的机酒不得到达用户
    assert not r.item_types.get("stay"), "未订酒店却留下了 stay 条目"
    assert not r.item_types.get("transport"), "未订机票却留下了 transport 条目"
    # 正向对照：景点行程必须仍然生成。只断言"不得有 stay"会奖励"整个行程空掉"。
    assert r.item_types.get("poi"), "正向对照：景点行程必须仍然生成"
    # 账目必须与展示的条目自洽：删掉两条各 ¥1200 的编造酒店后，
    # 总价不能仍是含它们的 ¥5400——那是让编造换个形式留下来。
    assert r.total_cost == 0.0, f"金额应随条目重算，实际 {r.total_cost}"


@pytest.mark.asyncio
async def test_returning_explorer_gap_is_the_missing_familiarity_field():
    """**已声明的基线差距**：系统问不出"熟悉度"。

    回访场景的核心是 ``destination_familiarity``（路线 §5.1 要求，§10 列为
    P0），该字段当前不存在，``ask_node`` 的 ``_FIELD_LABELS`` 只有四个字段。
    因此断言"不得产出行程且应追问"——正确行为，而非当前行为。
    """
    sc = load_scenario(SCENARIO_DIR_MULTIAGENT / "japan-returning-explorer.yaml")
    r = await run_scenario(sc)
    assert r.error is None, r.error
    assert r.days_actual == 0, "城市未定不得硬凑行程"
    assert r.failed_asking is True, "已知差距：应追问熟悉度却给了空回复"


def test_new_scenarios_do_not_declare_stage_expectations():
    """新场景不得声明 ``expected_stage``——它们测的是澄清，不是阶段识别。

    这不是洁癖：``_stage_accuracy``（``report.py:203``）只统计声明了
    ``expected_stage`` 的场景，误声明一条就会把它拉进分母。曾把
    ``exploring``（兜底默认值）当成期望写入，于是报告出现
    "阶段识别准确率 0%（1 个样本）"——一个既非真实回归、又会被读成
    "识别全错"的假指标。

    断言的是"没有错误的声明"，而不是"这个字段永远不用"：将来若要测阶段
    识别，应显式声明一个**误判代价大**的阶段（如 booked），并在场景注释里
    写明为什么值得断言。届时删掉本测试即可。
    """
    for s in load_all_multiagent():
        assert s.expect.get("expected_stage") is None, (
            f"{s.id} 声明了 expected_stage，会把阶段指标的分母拉进一个"
            f"本场景并不考核的维度"
        )


def test_property_assertions_are_not_universally_true():
    """新增的场景属性必须能取到两种值，否则断言是装饰。

    每条断言都要有场景让它为真、有场景让它为假。只有一种取值时，它
    永远通过（断言了个常量），而报告仍然显示一切正常。
    """
    scs = load_all_multiagent()
    assert {s.expect_cancelled for s in scs} >= {False, None}, "expect_cancelled 无区分度"
    assert any(s.forbid_item_types for s in scs)
    assert any(not s.forbid_item_types for s in scs)
    assert any(s.require_item_types for s in scs)
    assert any(s.expect_no_itinerary for s in scs)
    assert any(s.expect_itinerary for s in scs)


@pytest.mark.asyncio
async def test_stripped_bookings_do_not_leave_a_failing_report_behind():
    """移除机酒之后，交付报告必须跟着变干净——两个口径不能混用。

    这是修复过程中发现的**自身缺陷**的回归测试。首个实现只算一份报告、
    在移除**之前**，于是 ``state.validation`` 描述了一份**已不存在的行程**。
    后果有两层，都在实测里出现过：

    1. 路由去追一个已被兜底解决的问题。日志实录：检出 ``fabricated_booking``
       → 判 REVISE → 模型**再次编造** → 再移除 → 无进展守卫中止。白烧一次
       LLM 调用，而这一轮注定不会更好——兜底才是真正生效的那一层。
    2. 一份干净的交付物被记成失败（``passed=False``），报告据此误报
       "口径发散：疑似锁定项识别不全"——把修复动作误读成锁定项没识别出来。

    断言三件事，缺一不可：
      * 交付口径干净（``validation_passed``）——否则错误 2；
      * 不浪费修订轮（``revision_rounds == 0``）——否则错误 1；
      * 证据**仍在**（``detected_codes`` / ``stripped``）——否则是拿"看不见"
        换"好看"，把模型编造的事实从观测里抹掉。
    """
    from evals.harness.llm_stub import fixture_dir_for_scenario

    sc = load_scenario(SCENARIO_DIR_MULTIAGENT / "japan-unbooked-no-fabrication.yaml")
    r = await run_scenario(sc)
    assert r.validation_passed is True, f"交付报告应干净，实际 {r.validation_issue_codes}"
    assert r.revision_rounds == 0, (
        f"已在 validate 内确定性修复，不该再烧修订轮（实际 {r.revision_rounds} 轮）"
    )
    # 证据必须留痕：模型**确实**编造过。抹掉它等于把这个场景测的东西删了。
    hist = r.validation_history or []
    assert hist, "validation_history 不应为空"
    detected = hist[0].get("detected_codes", {})
    assert detected.get("fabricated_booking"), (
        f"模型编造机酒的证据必须留在 detected_codes，实际 {detected}"
    )
    assert hist[0].get("stripped"), "被移除的条目必须留痕（stripped）"
