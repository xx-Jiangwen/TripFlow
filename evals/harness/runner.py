"""离线评估 runner —— 固定输入、固定工具结果、固定模型配置。

设计要点：
- 用 monkeypatch 把 LLM、景点 provider、记忆模块替换为离线实现，
  不修改任何生产代码，也不依赖 Redis/MySQL/ES/网络。
- 记录每个节点的耗时、模型调用数、检索来源、校验结果和错误。
- 输出结构化 JSON，供报告生成与跨版本对比。
"""

import asyncio
import json
import time
import traceback
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from evals.harness.scenarios import Scenario
from evals.harness.llm_stub import ScriptedLLM
from src.models import Itinerary
from src.validation import validate_itinerary


def windows_overlap(windows: list[tuple[float, float]]) -> bool:
    """两两窗口是否**真的并发**执行。

    判据是重叠量的**符号**，不是绝对时长：

    - 串行时相邻窗口留一道正间隙（实测 0.1–0.4ms 的交接耗时），重叠量为负；
    - 真并发时重叠量 ≈ 较短分支的时长，为正。

    曾经用"重叠量 > 1ms"的绝对下限，它与快分支的时长绑在一起：重叠量的
    **上限就是较短分支的时长**，所以任何短于 1ms 的分支哪怕完全被包在
    另一分支的窗口内，也永远判不出重叠。真实 fixture 里景点分支只有
    0.2ms，于是四个场景的并行证据全部被误报为"未重叠"。

    改用符号判据后，量纲只剩时间先后，与分支快慢无关；串行与并行由
    "有没有正间隙"分开，不再由两个数字的相对大小决定。

    符号判据不是"恰好能分开"，而是**由程序顺序保证**的：分支 B 必须先在
    闸门内取到 ``t0`` 才开始执行，而 A 的 ``ended_at`` 在释放闸门之前就已
    采完，所以串行时恒有 ``A.ended_at ≤ B.started_at``；`perf_counter` 单调、
    `round` 单调，四舍五入不会把不等式翻向正侧。因此串行必得
    ``overlap ≤ 0``，正重叠只能是真并发。
    """
    for i in range(len(windows)):
        for j in range(i + 1, len(windows)):
            a, b = windows[i], windows[j]
            if min(a[1], b[1]) - max(a[0], b[0]) > 0.0:
                return True
    return False


@dataclass
class RunResult:
    """单场景运行结果。"""

    scenario_id: str
    stage: str
    ok: bool
    error: str | None = None

    # 观测
    dest: str | None = None            # 场景声明的目的地（真值，不是系统的判断）
    dest_parsed: str | None = None     # 最后一轮**系统实际解析出**的目的地
    days_requested: int | None = None
    days_actual: int = 0
    budget_cny: int | None = None
    total_cost: float | None = None
    cost_ratio: float | None = None  # total_cost / budget

    flights: int = 0
    hotels: int = 0
    attractions: int = 0
    rag_chunks: int = 0
    rag_sources: list[str] = field(default_factory=list)
    rag_relevant_sources: int = 0  # 来源文件名命中目的地的 chunk 数
    itinerary_status: str | None = None
    item_sources: dict[str, int] = field(default_factory=dict)
    # 条目类型计数（poi/meal/transport/stay）。与 item_sources 正交：
    # 前者答"这是什么东西"，后者答"证据从哪来"。新路线「未订机酒」场景
    # 断言的是前者——不能因为 stay 条目挂着 search:* 来源就认为它成立。
    item_types: dict[str, int] = field(default_factory=dict)

    # 用户可见输出（新路线 M1）。
    # 此前 harness 只观测系统内部状态，从不记录**用户到底看到了什么**——
    # 于是"参数不全时 reply 为空、澄清问题被塞进 errors 日志"这类缺陷
    # 在报告里完全不可见：所有内部指标都正常，用户却收到一片空白。
    user_reply: str = ""                    # 面向用户的回复文本
    user_reply_empty: bool = True           # 回复是否为空（澄清路径的关键断言）
    param_complete: bool | None = None      # 参数是否已收集完整
    failed_asking: bool = False             # 本应追问用户，却以错误/空回复结束
    # 运行期故障（节点写入的异常与跳过说明），**不含**场景断言追加的失败描述。
    # 关键案例：``parse_node`` 失败时只返回 ``{"errors": [...]}``，**不清空
    # 已有的 ``parsed``**。当 ``param_extract`` 判为完整并填好 ``parsed`` 后，
    # 若路由仍把流程交给 ``parse``，该节点抛异常，但旧的 ``parsed`` 仍在，
    # 下游 search/rag/plan 照常跑完并产出 3 天行程——解析失败被降级成"成功"，
    # 场景 PASS。只断言 days_actual 抓不到（行程确实生成了），必须单独暴露。
    #
    # 可达性（实测，不是推断）：当前图中 ``param_extract_node`` 在
    # ``complete=False`` 时**主动**返回 ``{"parsed": None}``，而
    # ``route_by_intent`` 只在 ``complete=False`` 时才路由到 ``parse``，
    # 因此这个不变量当下挡住了自然触发——把路由改成无条件走 ``parse`` 会
    # 立刻复现（实测 days_actual=3 且本字段非空）。它不是活跃缺陷，而是
    # 一个**靠上游不变量才成立**的耦合：改路由或改 param_extract 的清空行为
    # 都会让它变成真故障。这条观测就是那两处改动的护栏。
    failed_nodes: list[str] = field(default_factory=list)
    # 本轮是否被判定为"取消旅行"。取值方式是把**路由自己的判据**
    # （``route_by_intent`` 调用的那个 ``is_cancellation``）作用在**状态里实际
    # 存在的** ``rewritten_query`` 上——不是另写一套启发式，也不是解析日志文本。
    # 因此它复现的是路由在那一刻的真实决策函数，而非对行为的猜测。
    #
    # 为什么必须观测它：取消会直接 ``__end__``，第二轮什么都不做。若参数其实
    # 已正确提取（实测改口场景第二轮 ``dest=大阪, days=3`` 已经出来了），
    # 这些成果会被静默丢弃——用户想换城市，系统以为他想放弃。
    cancelled: bool = False
    # "静默丢弃"：信息已完整收集，却既没有行程也没有面向用户的回复。
    # 与 ``failed_asking`` 正交——那条针对"该追问却没问"，这条针对
    # "该给结果却什么都没给"（例如被误判为取消而提前结束）。
    silent_drop: bool = False

    # Phase 1：阶段识别与锁定
    stage_detected: str | None = None      # 系统识别出的阶段
    expected_stage: str | None = None      # 场景期望识别出的阶段（可选）
    stage_reason: str = ""
    locks_detected: list[str] = field(default_factory=list)   # 从消息中识别到的锁定项
    locks_expected: list[str] = field(default_factory=list)   # 场景声明的锁定项
    lock_recall: float | None = None                          # 识别率

    # 校验：两套口径，衡量不同的事
    # in-pipeline：系统用自己识别出的锁定项校验（反映"系统是否自知"）
    # scenario：用场景声明的真值校验（反映"行程是否真的对"）
    # 两者分离的意义：若锁定识别失败，in-pipeline 会静默通过，只有真值口径能抓到。
    validation_passed: bool | None = None
    validation_issue_codes: dict[str, int] = field(default_factory=dict)
    scenario_validation_passed: bool | None = None
    scenario_issue_codes: dict[str, int] = field(default_factory=dict)
    initial_issue_codes: dict[str, int] = field(default_factory=dict)  # 修订前的问题
    revision_rounds: int = 0        # 实际执行的修订轮数
    revision_converged: bool | None = None  # 首轮失败后是否修订成功
    # 逐轮校验记录。每轮含**两个口径**：交付口径（`passed`/`codes`/`error_codes`，
    # 移除未确认机酒之后）与模型输出口径（`detected_codes`/`stripped`，移除之前）。
    # 评估要回答"模型有没有违反边界"，靠后者；"交付物行不行"，靠前者。
    validation_history: list[dict] = field(default_factory=list)

    # Phase 2：检索分支的可观测信息
    # 各分支的状态与执行窗口（started_at 为相对本次运行的偏移秒数）。
    retrieval_branches: list[dict] = field(default_factory=list)
    retrieval_wall_s: float = 0.0       # 检索阶段实际墙钟时长
    retrieval_serial_sum_s: float = 0.0  # 各分支耗时之和（串行时长的下界估计）
    retrieval_overlap: bool = False     # 是否存在两个分支的执行窗口重叠

    # 成本与耗时
    elapsed_s: float = 0.0
    node_timings: dict[str, float] = field(default_factory=dict)
    llm_calls: int = 0
    llm_calls_by_agent: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@contextmanager
def _offline_patches(scripted: ScriptedLLM, timings: dict[str, float]):
    """把编排层的 LLM / provider / 记忆替换为离线实现，退出时还原。"""
    import src.orchestrator as orch_mod
    from src.providers.attractions import MockAttractionsProvider

    orig = {
        "LLM": orch_mod.LLM,
        "RAGStore": orch_mod.RAGStore,
        "select_provider": orch_mod.select_provider,
    }

    # 计时包装：在 LLM 调用外面记时间，用于归因节点耗时
    class _TimedLLM:
        def __init__(self, inner):
            self._inner = inner

        async def chat(self, system, user):
            t0 = time.perf_counter()
            try:
                return await self._inner.chat(system, user)
            finally:
                timings["llm_total"] = timings.get("llm_total", 0.0) + (time.perf_counter() - t0)

        async def chat_with_tools(self, system, user, tools=None):
            t0 = time.perf_counter()
            try:
                return await self._inner.chat_with_tools(system, user, tools)
            finally:
                timings["llm_total"] = timings.get("llm_total", 0.0) + (time.perf_counter() - t0)

    orch_mod.LLM = lambda *a, **k: _TimedLLM(scripted)
    orch_mod.select_provider = lambda: MockAttractionsProvider()

    try:
        yield
    finally:
        orch_mod.LLM = orig["LLM"]
        orch_mod.select_provider = orig["select_provider"]


def _with_skipped(reps: list) -> list[dict]:
    """把检索报告转成可序列化字典，并补上**未出现在报告里的分支**。

    没有报告的分支有两种可能，含义完全相反：
    ① 被阶段主动跳过（正确行为）；② 该分支没被执行（漏检，缺陷）。
    两者在原始状态里长得一样——都是"没有这条记录"。若不补齐，跳过的分支
    会在报告里凭空消失，缺陷看起来和正常跳过毫无区别。
    """
    from src.retrieval import all_nodes

    seen_names = {r.name for r in reps}
    rows = [
        {
            "name": r.name, "status": r.status.value, "n": r.n_results,
            "elapsed_s": r.elapsed_s, "wait_s": r.wait_s,
            "started_at": r.started_at, "ended_at": r.ended_at,
            "reason": r.reason,
        }
        for r in reps
    ]
    for node in all_nodes():
        if node not in seen_names:
            rows.append({
                "name": node, "status": "skipped", "n": 0,
                "elapsed_s": 0.0, "wait_s": 0.0,
                "started_at": None, "ended_at": None,
                "reason": "阶段判定无需检索",
            })
    return sorted(rows, key=lambda x: (x["started_at"] or 0.0, x["name"]))


def _count_sources(itinerary: Itinerary | None) -> dict[str, int]:
    counts: dict[str, int] = {}
    if not itinerary:
        return counts
    for d in itinerary.days:
        for item in d.items:
            prefix = (item.source or "unknown").split(":")[0] or "unknown"
            counts[prefix] = counts.get(prefix, 0) + 1
    return counts


def _count_item_types(itinerary: Itinerary | None) -> dict[str, int]:
    """按条目类型计数（poi / meal / transport / stay / …）。

    来源前缀（``search`` / ``rag`` / ``llm``）回答"证据从哪来"，类型回答
    "这条是什么"。新路线「已订/未订」场景断言的是**类型**：用户没订机酒时
    不得出现 ``stay`` / ``transport`` 条目。只看来源会漏判——一条
    ``source=search:mcp`` 的 stay 看起来"有证据"，但它描述的是用户并未
    确认预订的酒店，来源可信也不代表内容成立。
    """
    counts: dict[str, int] = {}
    if not itinerary:
        return counts
    for d in itinerary.days:
        for item in d.items:
            key = item.type or "unknown"
            counts[key] = counts.get(key, 0) + 1
    return counts


async def _run_turns(orch, scenario: Scenario, scripted) -> "TripState":
    """按场景的 turns 逐轮执行，跨轮传递生产端同样的会话状态。

    只跑 ``turns[0]`` 会让"用户中途改口"这类场景**根本无法表达**——而它是
    新路线 M0 明确要求的五个场景之一。多轮在这里不是"多调几次"，而是要
    复现生产端 ``api.py:61-67`` 的跨轮契约：

    - ``accumulated_params``：上一轮已收集的参数（``api.py`` 存于 ChatSession）
    - ``previous_itinerary``：上一轮生成的行程
    - ``context``：对话历史

    三者缺一，第二轮就退化成"从零解析"，测的便不是多轮合并能力。**照抄
    生产端的参数组合**，而不是自造一套：harness 若与生产端不一致，它通过
    的场景在真实调用里未必成立。

    单轮场景走同一条路径（循环体只执行一次），因此既有场景的指标不受影响。
    """
    state = None
    accumulated: dict = {}
    previous_itinerary = None
    context: str | None = None

    for qi, query in enumerate(scenario.turns):
        # 多轮 fixture 用 ``<agent>@N`` 声明"第 N 轮用这个响应"；
        # 未声明时退回首轮响应，单轮 fixture 不受影响。
        scripted.set_turn(qi)
        state = await asyncio.wait_for(
            orch.run(
                query,
                context=context,
                accumulated_params=accumulated,
                previous_itinerary=previous_itinerary,
            ),
            timeout=120,
        )
        # 与生产端一致：只在参数不完整时累积（api.py:90）。
        # 规划完成后生产端会清空（api.py:106），此处照做——若不清，
        # 第二轮会把上一轮的旧参数当成用户本轮仍未撤回的输入。
        pr = state.param_result
        if pr is not None and not pr.complete:
            accumulated = pr.params
        elif state.itinerary and state.itinerary.status != "error":
            accumulated = {}
        if state.itinerary is not None:
            previous_itinerary = state.itinerary

        # 历史格式必须与 ``ChatSession.get_history``（``src/chat_session.py:47``）
        # **同构**：用户/助手成对、各截断 200 字符、只保留最近 3 轮。
        # 曾经只拼 ``用户: …`` 单边行——那样每一句用户消息都成了没有回复的
        # 历史，重写器看到的对话是残缺的，而离线状态又"看起来跑了多轮"。
        # 下游 ``query_rewrite`` 依赖 history 判断是否重写（无历史时短路
        # 返回、不调模型），格式不对会让这条分支在离线与线上行为分叉。
        #
        # 注意 ``qi + 1``：这里是给**下一轮**准备历史，已发生的轮次是
        # ``turns[:qi+1]``（含刚跑完的这一轮）。传 ``qi`` 会差一轮——第 1 轮
        # 拿到的是"还没有任何历史"，第 2 轮才看到第 1 轮，整个多轮场景里
        # ``query_rewrite`` 永远收不到历史、永远短路返回。这个错误不抛异常，
        # 只是让"多轮改写"这条能力在离线评估中从不被触发。
        context = _render_history(scenario.turns, qi + 1, state)

    return state


def _render_history(turns: list[str], n_done: int, state) -> str | None:
    """把已发生的 ``n_done`` 轮渲染成与生产端同构的对话历史。

    生产端从 Redis 取真实对话（含助手回复）。离线无 Redis，但**助手回复是
    存在的**——`state.param_result.reply` / 行程摘要就是系统当时说的话。
    用它们构造，而不是拿用户输入充数：历史里的助手侧内容会影响重写判断，
    伪造一侧等于换了一个输入。
    """
    if n_done <= 0:
        return None  # 首轮无历史（与生产端一致：新会话 get_history 返回空串）

    lines: list[str] = []
    # 只保留最近 3 轮（生产端 limit=3）
    start = max(0, n_done - 3)
    for i in range(start, n_done):
        lines.append(f"用户: {turns[i][:200]}")
        # 助手侧：末轮的回复取自 state（系统刚说的话）；更早的轮次没有留存，
        # 用空串占位以保持"用户/助手成对"的结构——生产端每条消息都存在，
        # 不会缺一侧，缺一侧会让重写器把两条用户消息读成连续发言。
        assistant = ""
        if i == n_done - 1 and state is not None:
            pr = state.param_result
            if pr is not None and pr.reply:
                assistant = pr.reply
            elif state.itinerary and state.itinerary.days:
                assistant = (
                    f"已生成{len(state.itinerary.days)}天行程，"
                    f"总花费¥{state.itinerary.total_cost_estimate:.0f}"
                )
        lines.append(f"助手: {assistant[:200]}")
    return "\n".join(lines)


async def run_scenario(scenario: Scenario, rag_store=None) -> RunResult:
    """离线运行单个场景。"""
    result = RunResult(
        scenario_id=scenario.id,
        stage=scenario.stage,
        ok=False,
        dest=scenario.dest,
        days_requested=scenario.days,
        budget_cny=scenario.budget_cny,
        expected_stage=scenario.expect.get("expected_stage"),
    )
    timings: dict[str, float] = {}

    try:
        from evals.harness.llm_stub import fixture_dir_for_scenario

        scripted = ScriptedLLM.from_file(
            scenario.id, fixture_dir=fixture_dir_for_scenario(scenario.path),
        )
    except Exception as e:
        # fixture 缺失或损坏都记为一次失败，不能让整个套件崩掉
        result.error = f"{type(e).__name__}: {e}"
        return result

    from src.orchestrator import Orchestrator

    t0 = time.perf_counter()
    try:
        with _offline_patches(scripted, timings):
            orch = Orchestrator()
            state = await _run_turns(orch, scenario, scripted)
    except Exception as e:  # 评估要记录失败，而不是让整个套件崩掉
        result.error = f"{type(e).__name__}: {e}"
        result.errors.append(traceback.format_exc(limit=3))
        result.elapsed_s = round(time.perf_counter() - t0, 3)
        result.llm_calls = len(scripted.calls)
        return result

    result.elapsed_s = round(time.perf_counter() - t0, 3)
    result.node_timings = {k: round(v, 4) for k, v in timings.items()}
    result.llm_calls = len(scripted.calls)
    by_agent: dict[str, int] = {}
    for c in scripted.calls:
        by_agent[c.agent] = by_agent.get(c.agent, 0) + 1
    result.llm_calls_by_agent = by_agent

    it = state.itinerary
    searches = state.searches or {}
    result.flights = len(searches.get("flights", []))
    result.hotels = len(searches.get("hotels", []))
    result.attractions = len(searches.get("attractions", []))

    knowledge = state.knowledge or []
    result.rag_chunks = len(knowledge)
    result.rag_sources = sorted({getattr(k, "src", "") for k in knowledge})
    dest = scenario.dest or ""
    result.rag_relevant_sources = sum(1 for k in knowledge if dest and dest in getattr(k, "src", ""))
    # 系统**实际解析出**的目的地（与 ``dest`` 的真值口径不同）。多轮场景靠它
    # 观测"改口有没有落到目的地这一层"——断言用 ``scenario.dest`` 只能测到
    # fixture 写对了，测不到系统。空串归一为 None，避免"没解析出来"与
    # "解析出空字符串"在断言里混为一谈。
    result.dest_parsed = (state.parsed.dest if state.parsed else None) or None

    if it:
        result.days_actual = len(it.days)
        result.total_cost = round(it.total_cost_estimate, 2)
        result.itinerary_status = it.status
        result.item_sources = _count_sources(it)
        result.item_types = _count_item_types(it)
        if scenario.budget_cny:
            result.cost_ratio = round(it.total_cost_estimate / scenario.budget_cny, 4)

    # --- Agent 2：检索分支状态与并行证据 ---
    reps = state.retrieval_reports or []
    result.retrieval_branches = _with_skipped(reps)
    result.retrieval_serial_sum_s = round(sum(r.elapsed_s for r in reps), 4)
    if reps:
        # 只统计**真正执行过**的分支：skipped 分支没有窗口（started_at 为
        # None），带进来会把 lo 拉到 0.0，墙钟凭空多出"从运行开始到第一个
        # 分支启动"的偏移——已预订场景有两个 skipped，误差最明显。
        ran = [r for r in reps if r.started_at is not None]
        if ran:
            # 检索阶段的墙钟时长 = 从最早的分支**开始执行**到最晚的分支
            # **结束**（含各分支自己的排队等待）。用它而不是总耗时：总耗时
            # 含 LLM 与其他节点，无法隔离并行效果。
            lo = min(r.started_at for r in ran)
            hi = max(r.ended_at or r.started_at for r in ran)
            result.retrieval_wall_s = round(max(hi - lo, 0.0), 4)
        # 重叠判定：存在两个非 skipped 分支的**执行窗口**相交。
        # 这是直接证据，不是从"总耗时变短"反推——分支很慢时串行与并行的
        # 总耗时可能相近，只有窗口重叠能证明真的并发。
        # 窗口取自 TaskReport 显式记录的 [started_at, ended_at]，
        # 不由 elapsed/wait 反推：反推会把排队与执行混在一个算式里，
        # 串行时相邻窗口首尾相接到舍入精度内，判定变成抛硬币。
        # 判据用重叠量的符号而非绝对毫秒数，理由见 ``windows_overlap``。
        windows = [
            (r.started_at, r.ended_at or r.started_at)
            for r in reps if r.started_at is not None
        ]
        result.retrieval_overlap = windows_overlap(windows)

    ts = state.travel_state
    if ts is not None:
        result.stage_detected = ts.stage.value
        result.stage_reason = ts.stage_reason
        result.locks_detected = [f"{li.kind}:{li.name}" for li in ts.locked_items]

    result.locks_expected = [f"{lk.get('kind')}:{lk.get('name')}" for lk in scenario.locks]
    if result.locks_expected:
        # 期望的锁定项里，有多少种 kind 被识别到（按类型比对，避免名字措辞差异干扰）
        expected_kinds = {lk.get("kind") for lk in scenario.locks}
        detected_kinds = {li.kind for li in (ts.locked_items if ts else [])}
        result.lock_recall = round(len(expected_kinds & detected_kinds) / len(expected_kinds), 4)

    result.revision_rounds = state.revision_round
    # 口径一：流水线内部校验结果（系统用自己识别的锁定项）
    # A successful clarification intentionally has no itinerary. Treat that
    # as a valid terminal state instead of asking the itinerary validator to
    # diagnose the absence it was asked to produce.
    param_result = state.param_result
    clarification = bool(
        it is None
        and param_result is not None
        and not param_result.complete
        and (param_result.reply or "").strip()
    )
    report = state.validation
    if report is None:
        # 兜底重算也必须带上同一份证据，否则这一路径会放过伪造来源，
        # 与流水线真实行为不符（流水线的 validate_node 是带 retrieval 的）。
        if clarification:
            from src.validation.issues import ValidationReport
            report = ValidationReport(checked=["clarification"])
        else:
            report = validate_itinerary(it, expected_days=scenario.days,
                                        budget_cny=scenario.budget_cny,
                                        retrieval=reps)
    result.validation_passed = report.passed
    result.validation_issue_codes = report.by_code()

    # 口径二：场景真值校验（用场景声明的锁定项与约束）
    # 独立的理由：若系统漏识别了锁定项，流水线内部校验会"自证清白"而通过，
    # 只有用真值校验才能发现行程实际违反了用户已确认的预订。
    #
    # **两套口径必须用同一份检索证据**。差别只应在"用谁的锁定项"，若这里
    # 漏传 ``retrieval``，来源核验在真值口径下被静默跳过，于是"有没有编造
    # 来源"成了两个口径之间的差异来源——报告会把它误报成"疑似锁定项识别
    # 不全"。证据是客观的，不该因为换个口径就换一套检查项。
    if clarification:
        from src.validation.issues import ValidationReport
        truth = ValidationReport(checked=["clarification"])
    else:
        truth = validate_itinerary(
            it,
            expected_days=scenario.days,
            budget_cny=scenario.budget_cny,
            locks=scenario.locks,
            retrieval=reps,
        )
    result.scenario_validation_passed = truth.passed
    result.scenario_issue_codes = truth.by_code()
    report = truth  # 场景断言与 ok 判定以真值为准
    history = state.validation_history or []
    result.validation_history = list(history)
    if len(history) >= 2:
        # 首轮校验失败 → 修订 → 复校。记录首轮问题用于"收敛"判断。
        result.initial_issue_codes = history[0].get("codes", {})
        result.revision_converged = bool(history[-1].get("passed"))
    # state.errors 在**此处**只含运行期间由节点写入的异常/跳过说明；
    # 下面追加的场景断言尚未并入。先快照这一份，作为"运行期故障"的判据。
    result.errors = list(state.errors)
    # "跳过"是**级联后果**而非独立故障：解析失败后各检索分支依次报
    # "X 跳过：缺少解析结果"，它们是同一个根因的多条回声。把回声也算作
    # 故障，会让故障数随分支数变化，"有一个节点出错"变成"有五处故障"，
    # 掩盖了真正的那一条。
    result.failed_nodes = [e for e in state.errors if "跳过" not in e]

    # --- 用户可见输出（新路线 M1）---
    pr = state.param_result
    result.param_complete = pr.complete if pr else None
    result.user_reply = pr.reply if pr else ""
    result.user_reply_empty = not (result.user_reply or "").strip()
    # "本应追问，却以错误/空回复结束"：参数未收集完整、行程也没生成出来，
    # 而用户什么也没收到。这不是"部分成功"，是把澄清需求丢进了日志。
    result.failed_asking = bool(
        result.param_complete is False and result.user_reply_empty
    )

    # --- 改口/取消的静默丢弃（新路线 M5 前置）---
    # 直接用路由自己的判据，作用于状态里实际的 query：不重写启发式，
    # 否则观测的就不是"路由到底判了什么"。
    from src.state import is_cancellation

    effective_query = state.rewritten_query or state.raw_query
    result.cancelled = bool(is_cancellation(effective_query))
    # 信息齐全、却没有行程、也没有面向用户的回复 ⇒ 用户白说了一轮。
    # 典型来源是取消误判：参数已提取（dest/days 都在），流程却直接结束。
    result.silent_drop = bool(
        result.param_complete is True
        and not result.days_actual
        and result.user_reply_empty
    )

    # 场景级断言
    failures = []
    if scenario.requires:
        for req in scenario.requires:
            if not searches.get(req):
                failures.append(f"requires[{req}] 为空")
    if scenario.budget_cny and result.cost_ratio and result.cost_ratio > scenario.expect.get("max_cost_ratio", 1.0):
        failures.append(f"花费超预算: ratio={result.cost_ratio}")
    if not report.passed:
        failures.extend(f"校验失败: {i.code}" for i in report.errors)
    failures.extend(scenario.check_run(result))

    result.ok = not failures
    if failures:
        result.errors.extend(failures)
    return result


async def run_all(scenarios: list[Scenario] | None = None) -> list[RunResult]:
    from evals.harness.scenarios import load_all

    scens = scenarios if scenarios is not None else load_all()
    results = []
    for s in scens:
        results.append(await run_scenario(s))
    return results


def write_results(results: list[RunResult], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "mode": "offline-scripted-llm",
        "results": [r.to_dict() for r in results],
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
