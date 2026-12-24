"""Agent 2：依赖感知的并行检索测试。

两类断言必须分开：
- **结构断言**：哪些任务被计划、哪些被跳过。纯决策，不跑检索。
- **行为断言**：真的并发了、单分支失败不拖垮全局。

并行性不能只靠"总耗时变短"证明——分支很快时串行与并行耗时接近，
而分支很慢时两者都会慢。因此这里用**受控实验**：给分支注入固定延迟，
此时串行与并行的墙钟时长差距是确定性的。
"""

import asyncio
import time

import pytest

from src.models import TaskOutcome
from src.retrieval import (
    NODE_ATTRACTIONS,
    NODE_FLIGHTS,
    NODE_HOTELS,
    NODE_RAG,
    all_nodes,
    plan_tasks,
)
from src.state.travel_state import LockedItem, TravelStage

FAST = 0.02   # 受控实验的分支延迟


# --- 结构断言：任务规划 ---

def test_exploring_stage_queries_everything():
    tasks = plan_tasks(TravelStage.EXPLORING, [])
    assert [t.node for t in tasks] == [NODE_FLIGHTS, NODE_HOTELS, NODE_ATTRACTIONS, NODE_RAG]


def test_unknown_stage_does_not_shrink_tasks():
    """阶段未知时必须全查。

    缩减任务的前提是"确认已订"。阶段识别不出来就缩减，会让机酒双双缺失
    且无人察觉——宁可多查一次，也不能漏查。
    """
    assert len(plan_tasks(TravelStage.UNKNOWN, [])) == 4
    assert len(plan_tasks(None, [])) == 4


def test_booked_stage_skips_locked_kinds_only():
    locks = [
        LockedItem(kind="flight", name="中国国航"),
        LockedItem(kind="hotel", name="新宿"),
    ]
    nodes = [t.node for t in plan_tasks(TravelStage.BOOKED, locks)]
    assert NODE_FLIGHTS not in nodes
    assert NODE_HOTELS not in nodes
    # 攻略与景点仍要查——已订的只是机酒，不是"不用做攻略"
    assert NODE_ATTRACTIONS in nodes
    assert NODE_RAG in nodes


def test_booked_stage_without_locks_still_queries():
    """已预订阶段但没有任何锁定项被识别出来时，不缩减任务。

    这是**识别失败**的信号，不是"无需查询"的信号。此时缩减会让机酒静默消失。
    """
    assert len(plan_tasks(TravelStage.BOOKED, [])) == 4


def test_partial_locks_skip_only_covered_kinds():
    """只订了机票时，酒店仍要查。"""
    nodes = [t.node for t in plan_tasks(
        TravelStage.BOOKED, [LockedItem(kind="flight", name="国航")],
    )]
    assert NODE_FLIGHTS not in nodes
    assert NODE_HOTELS in nodes


def test_train_lock_also_covers_flight_query():
    """火车票同样替代航班查询——不该既订了火车又去查机票。"""
    nodes = [t.node for t in plan_tasks(
        TravelStage.BOOKED, [LockedItem(kind="train", name="G1")],
    )]
    assert NODE_FLIGHTS not in nodes


def test_booking_stage_without_locks_keeps_all():
    """预订阶段正在比价，机酒景全查。"""
    assert len(plan_tasks(TravelStage.BOOKING, [])) == 4


def test_lock_skips_apply_in_every_stage():
    """锁定项是**跨阶段**的硬事实，不因阶段而失效。

    曾有测试假设"预订阶段不跳过"，那是错的：只要用户说"机票已经订好了"，
    无论当前处于哪个阶段，都不该再去查机票——订了就是订了。
    """
    locks = [LockedItem(kind="flight", name="国航")]
    for stage in (TravelStage.BOOKING, TravelStage.BOOKED, TravelStage.RESEARCHING):
        nodes = [t.node for t in plan_tasks(stage, locks)]
        assert NODE_FLIGHTS not in nodes, f"{stage.value} 阶段仍查了已订航班"


def test_task_order_is_stable():
    """任务顺序固定，保证跨运行可复现。"""
    a = [t.node for t in plan_tasks(TravelStage.EXPLORING, [])]
    b = [t.node for t in plan_tasks(TravelStage.EXPLORING, [])]
    assert a == b
    assert all_nodes() == a, "全节点集合与全量计划必须一致"


def test_every_task_has_a_reason():
    """每个任务都要说明为什么执行——用于复盘与向用户解释。"""
    assert all(t.reason for t in plan_tasks(TravelStage.EXPLORING, []))


# --- 图结构：fan-out 路由不重复不遗漏 ---

def _state_with(stage: TravelStage, locks: list[LockedItem]):
    from src.state.trip_state import TripState
    from src.state.travel_state import TravelState

    ts = TravelState(stage=stage, locked_items=locks)
    return TripState(request_id="t", raw_query="q", travel_state=ts)


def test_router_never_returns_empty():
    """路由不得返回空分支。

    返回空列表时图会判定"没有后继"而直接结束——既无行程也无错误，
    是一次静默失败。计划层结构上保证非空，这里对路由器本身再验一次。
    """
    from src.orchestrator import route_retrieval

    cases = [
        (TravelStage.EXPLORING, []),
        (TravelStage.BOOKED, []),
        (TravelStage.BOOKED, [
            LockedItem(kind="flight", name="x"),
            LockedItem(kind="hotel", name="y"),
        ]),
    ]
    for stage, locks in cases:
        nodes = route_retrieval(_state_with(stage, locks))
        assert nodes, f"stage={stage.value} locks={len(locks)} 返回空分支"
        assert set(nodes) <= set(all_nodes()), "路由返回了未定义的节点"
        # 攻略是唯一在任何阶段都保留的分支，除非被显式跳过
        assert NODE_RAG in nodes, "攻略分支不应被阶段跳过"


def test_router_returns_each_branch_once():
    """分支不得重复出现，否则同一任务会被并行执行两次。"""
    from src.orchestrator import route_retrieval

    nodes = route_retrieval(_state_with(TravelStage.EXPLORING, []))
    assert len(nodes) == len(set(nodes)), f"分支重复: {nodes}"


@pytest.mark.asyncio
async def test_each_branch_executes_exactly_once():
    """回归：分支不得重复执行。

    若两条 fan-out 边都返回全集，``aggregate`` 只跑一次而分支跑两次——
    结果正确但成本翻倍。用报告条数直接检查。
    """
    from evals.harness.runner import run_scenario
    from evals.harness.scenarios import SCENARIO_DIR, load_scenario

    r = await run_scenario(load_scenario(SCENARIO_DIR / "unbooked-chengdu-4d.yaml"))
    assert r.error is None, r.error
    names = [b["name"] for b in r.retrieval_branches]
    assert sorted(names) == sorted(all_nodes())
    assert len(names) == len(set(names)), f"分支重复执行: {names}"


# --- 行为断言：真的并发了 ---

def test_overlap_predicate_does_not_depend_on_branch_duration():
    """回归：重叠判据不得含**绝对时长**门槛。

    曾把判据写成"重叠量 > 1ms"。重叠量的上限就是较短分支的时长，所以
    任何短于 1ms 的分支即使被完全包在另一分支的窗口内，也判不出重叠——
    真实 fixture 的景点分支只有 0.2ms，四个场景的并行证据因此全部被
    误报为"未重叠"，而报告只是安静地少了一行。

    这里直接用手算窗口钉住语义：短分支被长分支完全包含必须算重叠。
    """
    from evals.harness.runner import windows_overlap

    # 长分支包住一个 0.2ms 的短分支：真并发，与两者时长差多远无关
    assert windows_overlap([(0.0, 2.0), (0.1, 0.1002)])
    assert windows_overlap([(0.0, 0.0002), (0.0, 2.0)])
    # 串行留下的正间隙（交接耗时）：重叠量为负/零，不算并发
    assert not windows_overlap([(0.0, 1.0), (1.0, 2.0)])
    assert not windows_overlap([(0.0, 1.0), (1.0001, 2.0)])
    # 单分支、空集合谈不上并发
    assert not windows_overlap([(0.0, 1.0)])
    assert not windows_overlap([])


@pytest.mark.asyncio
async def test_parallel_is_faster_than_serial_with_controlled_delay(monkeypatch):
    """受控实验：给每个分支注入固定延迟，验证并行确实省时间。

    串行执行 4 个各 FAST 秒的分支，下界是 4×FAST；并行应接近 1×FAST。
    这是唯一能排除"分支太快所以看不出差别"的验证方式。
    """
    import src.orchestrator as orch

    async def _slow(*a, **k):
        await asyncio.sleep(FAST)
        return [{"name": "x", "price_cny": 1.0, "cost": 1, "duration_min": 1,
                 "lat": 1.0, "lng": 1.0, "rating": 1.0, "category": "c", "area": "a",
                 "airline": "x", "depart": "a", "arrive": "b", "type": "poi"}]

    def _slow_sync(*a, **k):
        time.sleep(FAST)
        return []

    for name in ("search_flights", "search_hotels", "search_attractions"):
        monkeypatch.setattr(orch, name, _slow)
    monkeypatch.setattr(orch, "retrieve_guides", _slow_sync)

    from evals.harness.runner import run_scenario
    from evals.harness.scenarios import SCENARIO_DIR, load_scenario

    r = await run_scenario(load_scenario(SCENARIO_DIR / "unbooked-chengdu-4d.yaml"))
    assert r.error is None, r.error
    assert r.retrieval_overlap, "未观测到分支窗口重叠，检索实际是串行的"
    serial = r.retrieval_serial_sum_s
    assert serial >= 4 * FAST * 0.9, f"串行和估计异常: {serial}"
    assert r.retrieval_wall_s < serial * 0.6, (
        f"并行窗口 {r.retrieval_wall_s}s 未显著小于串行和 {serial}s"
    )


@pytest.mark.asyncio
async def test_single_branch_failure_does_not_break_others(monkeypatch):
    """单个数据源失败时，其余分支结果保留，失败被如实标注。"""
    import src.orchestrator as orch

    async def _boom(*a, **k):
        raise RuntimeError("mcp 挂了")

    monkeypatch.setattr(orch, "search_flights", _boom)

    from evals.harness.runner import run_scenario
    from evals.harness.scenarios import SCENARIO_DIR, load_scenario

    r = await run_scenario(load_scenario(SCENARIO_DIR / "unbooked-chengdu-4d.yaml"))
    assert r.error is None, r.error
    by_name = {b["name"]: b for b in r.retrieval_branches}
    assert by_name["search_flights"]["status"] == "error"
    assert "mcp 挂了" in by_name["search_flights"]["reason"]
    # 其他分支不受影响
    assert by_name["rag"]["status"] == "ok"
    assert any("search_flights" in e for e in r.errors), "失败必须留下可追溯记录"


@pytest.mark.asyncio
async def test_branch_timeout_is_isolated(monkeypatch):
    """超时的分支记为 timeout 且不拖垮其他分支。

    **不用固定超时阈值**。真实 RAG 分支的耗时不可控：进程内首次调用要加载
    embedding 模型（实测 2.09s），之后约 0.25s。用固定阈值（0.5s）会随
    "这是不是首个真实检索"而在通过/失败之间摇摆——而且会连带把断言
    "其他分支正常"变成一句空话。

    改为按分支区分：让**被观测分支**立刻返回，只有被注入了延迟的那个分支
    超时。这样测的是超时隔离本身，与 RAG 快慢无关。
    """
    import src.orchestrator as orch
    from src import config_limits

    monkeypatch.setattr(config_limits, "RETRIEVAL_TIMEOUT_S", 0.3)

    async def _hang(*a, **k):
        await asyncio.sleep(5)
        return []

    async def _instant(*a, **k):
        return []

    def _instant_sync(*a, **k):
        return []

    # 只有景点分支挂起；其余分支瞬时返回，不受阈值影响
    monkeypatch.setattr(orch, "search_attractions", _hang)
    monkeypatch.setattr(orch, "search_flights", _instant)
    monkeypatch.setattr(orch, "search_hotels", _instant)
    monkeypatch.setattr(orch, "retrieve_guides", _instant_sync)

    from evals.harness.runner import run_scenario
    from evals.harness.scenarios import SCENARIO_DIR, load_scenario

    t0 = time.perf_counter()
    r = await run_scenario(load_scenario(SCENARIO_DIR / "unbooked-chengdu-4d.yaml"))
    elapsed = time.perf_counter() - t0
    assert elapsed < 4, "超时未生效，请求被挂起的分支拖住"
    by_name = {b["name"]: b for b in r.retrieval_branches}
    assert by_name["search_attractions"]["status"] == "timeout"
    # 其余分支不受影响（它们瞬时完成，与阈值无关）
    assert by_name["rag"]["status"] == "empty", (
        f"rag 状态异常: {by_name['rag']['reason']}"
    )
    assert by_name["search_flights"]["status"] == "empty"
    assert any("超时" in e for e in r.errors), "超时必须留下可追溯记录"


@pytest.mark.asyncio
async def test_empty_is_distinct_from_ok():
    """空结果与有结果必须可区分。

    若空结果也记成 OK，下游就无法如实告知"该城市暂无数据"。
    成都场景正是这种情形：四个分支里三个返回空。
    """
    from evals.harness.runner import run_scenario
    from evals.harness.scenarios import SCENARIO_DIR, load_scenario

    r = await run_scenario(load_scenario(SCENARIO_DIR / "unbooked-chengdu-4d.yaml"))
    by_name = {b["name"]: b for b in r.retrieval_branches}
    assert by_name["search_flights"]["status"] == "empty"
    assert by_name["search_hotels"]["status"] == "empty"
    assert by_name["search_attractions"]["status"] == "empty"
    assert by_name["rag"]["status"] == "ok", "攻略检索有结果，应为 ok"
    assert TaskOutcome.EMPTY != TaskOutcome.OK


@pytest.mark.asyncio
async def test_booked_scenario_skips_locked_retrievals():
    """端到端：已预订场景不应重复检索用户已订的机酒。"""
    from evals.harness.runner import run_scenario
    from evals.harness.scenarios import SCENARIO_DIR, load_scenario

    r = await run_scenario(load_scenario(SCENARIO_DIR / "booked-tokyo-3d.yaml"))
    by_name = {b["name"]: b for b in r.retrieval_branches}
    assert by_name["search_flights"]["status"] == "skipped"
    assert by_name["search_hotels"]["status"] == "skipped"
    # 景点仍要查——跳过机酒不等于放弃景点（曾因聚合按单分支判断而丢过）
    assert by_name["search_attractions"]["status"] == "ok"
    assert r.attractions > 0, "跳过机酒后景点结果丢失"


# --- 图拓扑的静默陷阱 ---

def test_retrieve_anchor_reached_only_via_conditional_edges():
    """回归：转向 fan-out 时差点把 chitchat/cancel 路由整条绕过。

    LangGraph 里同一节点只要存在**一条无条件出边**，条件边就会被忽略
    （条件边在 `_get_outgoing_edges` 中被排除）。因此 ``travel_state``
    出边必须是"全部条件边、无条件边"——否则用户说"算了不去了"仍会
    继续检索并生成行程，而且不报任何错。

    这类错误在图结构上完全合法，只有真的跑一遍才暴露，所以直接断言拓扑。
    """
    from src.orchestrator import Orchestrator, _RETRIEVAL_BRANCHES

    g = Orchestrator().graph.get_graph()
    by_source: dict[str, list] = {}
    for e in g.edges:
        by_source.setdefault(e.source, []).append(e)

    # travel_state 只能有条件出边（data=None 表示无条件边）
    static = [e for e in by_source.get("travel_state", []) if e.data is None]
    assert not static, (
        f"travel_state 存在无条件出边 {[e.target for e in static]}，"
        "会绕过 chitchat/cancel 的条件路由"
    )

    # 并发分支必须只从 fan-out 锚点出发，且都汇入 aggregate
    for branch in _RETRIEVAL_BRANCHES:
        srcs = {e.source for e in g.edges if e.target == branch}
        assert srcs == {"retrieve"}, f"{branch} 的入边来源异常: {srcs}"
        dsts = {e.target for e in g.edges if e.source == branch}
        assert dsts == {"aggregate"}, f"{branch} 的出边目标异常: {dsts}"

    # 所有分支都能到达 plan，避免出现"跳过某分支就断链"。
    # ``re_retrieve`` 也会进入 plan：数据补齐后行程必须基于新数据重写，
    # 直接回校验只会拿旧行程对新数据报错。
    planned = {e.source for e in g.edges if e.target == "plan"}
    assert planned == {"aggregate", "re_retrieve"}, (
        f"plan 的入边来源异常: {planned}"
    )


def test_chitchat_does_not_run_retrieval():
    """端到端确认：闲聊与取消都不会触发检索（拓扑守卫的行为版）。"""
    from src.models import IntentResult, IntentType
    from src.state.trip_state import TripState
    from src.orchestrator import route_by_intent

    chitchat = TripState(
        request_id="t", raw_query="你好",
        intent_result=IntentResult(intent=IntentType.CHITCHAT, reply="hi"),
    )
    assert route_by_intent(chitchat) == "chitchat"
    cancel = TripState(
        request_id="t", raw_query="算了不去了",
        intent_result=IntentResult(intent=IntentType.TRAVEL, reply=""),
    )
    assert route_by_intent(cancel) == "cancel", "取消意图必须优先于参数完整度"


# --- 并发闸门 ---

@pytest.mark.asyncio
async def test_max_parallel_retrievals_actually_throttles(monkeypatch):
    """回归：配置项必须真的被读取。

    ``MAX_PARALLEL_RETRIEVALS`` 声明了却没人读的话，它就是一句注释。
    Phase 4 的 ``max_revision_rounds`` 正是这样变成摆设的，这里用**行为**
    证明闸门生效：把上限压到 1，四个并发分支必须串行完成。
    """
    import src.orchestrator as orch
    from src import config_limits

    monkeypatch.setattr(config_limits, "MAX_PARALLEL_RETRIEVALS", 1)
    # 信号量按 (loop, 上限) 缓存，上限变化会自动重建；清掉旧缓存确保干净
    orch._SEMAPHORES.clear()

    async def _slow(*a, **k):
        await asyncio.sleep(FAST)
        return []

    def _slow_sync(*a, **k):
        time.sleep(FAST)
        return []

    for name in ("search_flights", "search_hotels", "search_attractions"):
        monkeypatch.setattr(orch, name, _slow)
    monkeypatch.setattr(orch, "retrieve_guides", _slow_sync)

    from evals.harness.runner import run_scenario
    from evals.harness.scenarios import SCENARIO_DIR, load_scenario

    r = await run_scenario(load_scenario(SCENARIO_DIR / "unbooked-chengdu-4d.yaml"))
    assert r.error is None, r.error
    assert not r.retrieval_overlap, "上限=1 时不应出现窗口重叠"
    assert r.retrieval_wall_s >= r.retrieval_serial_sum_s * 0.9, (
        f"闸门未生效：窗口 {r.retrieval_wall_s}s vs 串行和 {r.retrieval_serial_sum_s}s"
    )


@pytest.mark.asyncio
async def test_execution_window_excludes_handoff_time(monkeypatch):
    """回归：执行窗口必须在**释放闸门之前**采样。

    曾把 ``elapsed`` 放在 ``async with`` 之后采样，测到的是"本分支执行 +
    交接给下一个分支"的时间。串行执行时相邻窗口因此首尾相接到同一瞬间
    （rag 结束 0.0523、下一分支开始 0.0524），重叠判定退化成舍入上的
    抛硬币——限流测试约 1/3 概率误报"出现重叠"。

    直接断言窗口的**结构性质**，而不是靠反复跑来赌稳定性：
    串行时窗口两两不相交，且墙钟≈各分支耗时之和。
    """
    import src.orchestrator as orch
    from src import config_limits

    monkeypatch.setattr(config_limits, "MAX_PARALLEL_RETRIEVALS", 1)
    orch._SEMAPHORES.clear()

    async def _slow(*a, **k):
        await asyncio.sleep(FAST)
        return []

    def _slow_sync(*a, **k):
        time.sleep(FAST)
        return []

    for name in ("search_flights", "search_hotels", "search_attractions"):
        monkeypatch.setattr(orch, name, _slow)
    monkeypatch.setattr(orch, "retrieve_guides", _slow_sync)

    from evals.harness.runner import run_scenario
    from evals.harness.scenarios import SCENARIO_DIR, load_scenario

    r = await run_scenario(load_scenario(SCENARIO_DIR / "unbooked-chengdu-4d.yaml"))
    assert r.error is None, r.error

    ran = [b for b in r.retrieval_branches if b["started_at"] is not None]
    assert len(ran) == 4
    for b in ran:
        assert b["ended_at"] is not None, f"{b['name']} 未记录结束时刻"
        assert b["ended_at"] > b["started_at"], f"{b['name']} 窗口非正"
        # 窗口时长不应显著长于真实执行时长，否则说明把交接时间算进去了。
        # 容差取 FAST 的 1/5：空闲时实测偏差 ≤0.0001s，而"把交接算进窗口"
        # 的旧缺陷会让每段多出约一个 FAST(0.02s)——两者相差两个数量级，
        # 所以这个阈值既宽松到不受负载抖动影响，又足以抓住回归。
        window = b["ended_at"] - b["started_at"]
        tolerance = FAST / 5
        assert window <= b["elapsed_s"] + tolerance, (
            f"{b['name']} 窗口 {window:.4f}s 明显长于执行 {b['elapsed_s']:.4f}s"
        )

    # 串行：任意两个窗口不得有超过毫秒级噪声的重叠
    for i in range(len(ran)):
        for j in range(i + 1, len(ran)):
            a, b = ran[i], ran[j]
            overlap = min(a["ended_at"], b["ended_at"]) - max(
                a["started_at"], b["started_at"],
            )
            assert overlap <= 0.0, (
                f"{a['name']} 与 {b['name']} 窗口重叠 {overlap:.4f}s"
            )

    # 串行墙钟应≈各分支耗时之和（既不漏排队，也不重复计算）。
    # 墙钟在结构上比各段之和略大（含首尾间隙），因此只断言"不得显著更大"。
    # 容差 0.5×FAST：旧缺陷会多算 4 段交接 ≈2×FAST，仍是两个数量级的差距。
    assert r.retrieval_wall_s - r.retrieval_serial_sum_s <= FAST * 0.5, (
        f"串行墙钟 {r.retrieval_wall_s}s 明显超过分支耗时和 "
        f"{r.retrieval_serial_sum_s}s"
    )


@pytest.mark.asyncio
async def test_wall_clock_ignores_skipped_branches():
    """回归：skipped 分支没有窗口，不得参与墙钟计算。

    ``started_at`` 为 None 时用 ``or 0.0`` 兜底会把起点拉到运行开始，
    墙钟凭空多出"启动到第一个分支开始"的偏移——已预订场景有两个
    skipped，误差最明显。
    """
    from evals.harness.runner import run_scenario
    from evals.harness.scenarios import SCENARIO_DIR, load_scenario

    r = await run_scenario(load_scenario(SCENARIO_DIR / "booked-tokyo-3d.yaml"))
    skipped = [b for b in r.retrieval_branches if b["status"] == "skipped"]
    ran = [b for b in r.retrieval_branches if b["started_at"] is not None]
    assert skipped and ran, "该场景应同时存在 skipped 与执行过的分支"

    lo = min(b["started_at"] for b in ran)
    hi = max(b["ended_at"] for b in ran)
    assert abs(r.retrieval_wall_s - (hi - lo)) < 1e-3, (
        f"墙钟 {r.retrieval_wall_s}s 应等于真实执行跨度 {hi - lo:.4f}s，"
        "skipped 分支不应被计入"
    )


@pytest.mark.asyncio
async def test_semaphore_is_rebuilt_per_event_loop(monkeypatch):
    """回归：信号量不得跨事件循环复用。

    评估 harness 每个场景新建一个 asyncio 循环（asyncio.run）。模块级单例
    信号量会在第二个场景抛 "bound to a different event loop"。
    """
    from evals.harness.runner import run_scenario
    from evals.harness.scenarios import SCENARIO_DIR, load_scenario

    s = load_scenario(SCENARIO_DIR / "unbooked-chengdu-4d.yaml")
    for _ in range(2):   # 两个独立事件循环
        r = await run_scenario(s)
        assert r.error is None, r.error
