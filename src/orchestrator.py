"""Orchestrator — LangGraph 状态机编排多 Agent"""

import asyncio
import inspect
import logging
import time
import uuid
import weakref
from contextlib import asynccontextmanager
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import StateGraph
from src.models import Itinerary
from src.state.trip_state import TripState
from src.llm import LLM
from src.mcp_server import MockMCPServer
from src.rag_store import RAGStore
from src.agents.parse_agent import parse_agent
from src.agents.search_agent import search_flights, search_hotels, search_attractions, search_agent
from src.agents.rag_agent import rag_agent, retrieve_guides
from src.agents.plan_agent import plan_agent
from src.providers import select_provider
from src.agents.query_rewrite import query_rewrite
from src.agents.intent_agent import intent_agent
from src.agents.param_extract import param_extract
from src.models import IntentType, IntentResult, ParamResult, TaskOutcome, TaskReport
from src.retrieval import RetrievalTask, plan_tasks
from src.progress import init_progress, set_step_active, set_step_done, cleanup_progress
from src.state import FieldStatus, TravelState
from src.destinations import SUPPORTED_CITIES, is_supported_dest, resolve_dest

logger = logging.getLogger("tripflow")
logger.setLevel(logging.INFO)
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("[%(asctime)s] [%(name)s] %(message)s", datefmt="%H:%M:%S"))
    logger.addHandler(handler)

_PLANNER_CHECKPOINTER = InMemorySaver()


class PlannerCheckpointMissing(Exception):
    """The in-process planner checkpoint no longer exists."""


async def parse_node(state: TripState) -> dict:
    """意图解析节点"""
    logger.info(f"[{state.request_id}] 📝 阶段1/4：解析意图... query={state.raw_query}")
    set_step_active(state.request_id, 0, f"正在解析: 「{state.raw_query}」")
    t0 = time.time()
    try:
        llm = _llm_for(state)
        parsed = await parse_agent(llm, state.raw_query, context=state.context)
        thinking = f"目的地: {parsed.dest}, 天数: {parsed.days}天, 预算: {parsed.budget_cny}元"
        if parsed.interests:
            thinking += f", 兴趣: {', '.join(parsed.interests)}"
        set_step_done(state.request_id, 0, thinking)
        logger.info(f"[{state.request_id}] ✅ 解析完成: dest={parsed.dest}, days={parsed.days}, 耗时={time.time()-t0:.1f}s")
        return {"parsed": parsed}
    except Exception as e:
        logger.error(f"[{state.request_id}] ❌ 解析失败: {e}")
        set_step_done(state.request_id, 0, f"⚠️ 解析失败: {e}")
        # **必须显式把 `parsed` 清空**。这个节点是"降级解析"，进入它时 state 里
        # 可能已经带着 `param_extract` 写下的 `parsed`；只返回 errors 不清 parsed，
        # 那个旧值会留在状态里，下游照常检索、照常规划——**"降级解析失败"于是
        # 变成了"用上游那份没通过校验的参数继续跑"**。
        #
        # 实测（火星玩3天）：param_extract 偶尔放行 dest='火星'，路由按目的地闸门
        # 转到 parse 降级，parse_agent 正确拒绝（白名单外），但这个节点只写了
        # errors，于是 planner 拿着 dest='火星' 编出一份《火星三日地表探索概念
        # 行程》（`llm:推理` 来源、坐标 (-133.89, 18.7) 是盖尔撞击坑），状态
        # `partial` 而非 `error`，来源核验也拦不住。测试因此时过时不过。
        return {"parsed": None, "errors": [f"意图解析失败: {e}"]}


# 并发闸门。按事件循环持有：asyncio 原语在事件循环间不可复用，而评估
# harness 与测试都会反复新建事件循环（asyncio.run / pytest-asyncio 每个用例
# 一个循环），模块级单例会在第二个循环直接 RuntimeError。
#
# 刻意用 WeakKeyDictionary 而不是 {id(loop): sem}：**循环对象的 id 会被复用**。
# 一个循环被回收后，新循环可能拿到同一个 id，从而继承前一个（可能已耗尽
# 或绑定到死循环）的信号量——表现为偶发死锁，且只在完整测试套件下出现。
# 弱引用键随循环销毁自动清空，不存在这个复用窗口。
_SEMAPHORES: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, tuple[asyncio.Semaphore, int]]" = weakref.WeakKeyDictionary()


def _semaphore() -> asyncio.Semaphore:
    """取当前事件循环对应的并发信号量（上限变化时自动重建）。"""
    from src.config_limits import MAX_PARALLEL_RETRIEVALS

    loop = asyncio.get_running_loop()
    cached = _SEMAPHORES.get(loop)
    if cached is None or cached[1] != MAX_PARALLEL_RETRIEVALS:
        sem = asyncio.Semaphore(MAX_PARALLEL_RETRIEVALS)
        _SEMAPHORES[loop] = (sem, MAX_PARALLEL_RETRIEVALS)
        return sem
    return cached[0]


def _llm_for(state: TripState) -> LLM:
    return LLM(disable_thinking=state.disable_thinking)


@asynccontextmanager
async def _retrieval_slot():
    """限制同时进行的检索任务数（Agent 2 工作项：调用预算/最大并发）。

    当前任务数（4）与默认上限相当，所以闸门平时不生效；它的价值在于外部
    数据源增加后不会失控。之所以现在就接线并测试，是因为**声明了却没人读的
    配置项等于没有配置**——Phase 4 的 `max_revision_rounds` 就是这样变成
    摆设的。
    """
    sem = _semaphore()
    await sem.acquire()
    try:
        yield
    finally:
        sem.release()


async def _run_retrieval(
    state: TripState, name: str, state_field: str, coro_factory,
) -> dict:
    """执行一个检索任务并产出结构化报告（Agent 2）。

    统一超时、异常捕获与状态判定，让每个分支的失败都**局部化**：一个可选
    数据源挂掉只标注自身为 degraded，其余分支与整条规划链路继续。

    状态判定刻意区分三种"没有数据"：
    ``EMPTY``（正常执行但无结果，是数据覆盖问题）、``ERROR``（执行失败）、
    ``TIMEOUT``（超时）。三者对用户的意义完全不同，合并会掩盖真实原因。
    """
    from src.config_limits import RETRIEVAL_TIMEOUT_S

    t0 = time.perf_counter()
    base = {"retrieval_reports": []}   # 便于各分支返回同形结构
    async with _retrieval_slot():
        # 进入闸门后才开始计时。若把排队等待算进执行窗口，被限流的分支会
        # 因为窗口被拉长而**看起来在重叠执行**——并行性度量与限流测试
        # 会同时得到相反的结论。等待时间另行记录，不混入执行耗时。
        wait_s = time.perf_counter() - t0
        t0 = time.perf_counter()

        def _window() -> dict:
            """在**仍持有闸门时**采样本分支的执行窗口。

            必须在释放信号量之前调用：``elapsed`` / ``ended_at`` 若在
            ``async with`` 之后采样，测到的是"本分支执行 + 交接给下一个
            分支"的时间。串行执行时这会让相邻窗口首尾相接到同一瞬间
            （实测 rag 结束 0.0523、下一分支开始 0.0524），重叠判定退化成
            舍入上的抛硬币，限流测试约 1/3 概率误报"出现重叠"。
            """
            now = time.perf_counter()
            return {
                "elapsed_s": round(now - t0, 4),
                "wait_s": round(wait_s, 4),
                "started_at": round(t0 - state.t_start, 4) if state.t_start else None,
                "ended_at": round(now - state.t_start, 4) if state.t_start else None,
            }

        try:
            value = await asyncio.wait_for(coro_factory(), timeout=RETRIEVAL_TIMEOUT_S)
        except asyncio.TimeoutError:
            msg = f"{name} 超时(>{RETRIEVAL_TIMEOUT_S}s)"
            logger.warning(f"[{state.request_id}] ⏱️ {msg}")
            return {
                **base,
                "retrieval_reports": [TaskReport(
                    name=name, status=TaskOutcome.TIMEOUT,
                    reason=msg, error=msg, **_window(),
                )],
                "errors": [msg],
            }
        except Exception as e:
            msg = f"{name} 失败: {type(e).__name__}: {e}"
            logger.error(f"[{state.request_id}] ❌ {msg}")
            return {
                **base,
                "retrieval_reports": [TaskReport(
                    name=name, status=TaskOutcome.ERROR,
                    reason=msg, error=msg, **_window(),
                )],
                "errors": [msg],
            }

        n = len(value) if value else 0
        status = TaskOutcome.OK if n else TaskOutcome.EMPTY
        report = TaskReport(
            name=name, status=status, n_results=n, **_window(),
        )
    logger.info(
        f"[{state.request_id}] {'✅' if n else '⚠️'} {name}: "
        f"{n} 条, {report.elapsed_s:.2f}s"
        + (f"(排队{wait_s:.2f}s)" if wait_s > 0.01 else "")
        + f", 状态={status.value}"
    )
    return {**base, state_field: value, "retrieval_reports": [report]}


def _require_parsed(state: TripState, name: str, step: int) -> dict | None:
    """无解析结果时跳过检索并如实记录（不静默返回空）。"""
    if state.parsed:
        return None
    msg = f"{name} 跳过：缺少解析结果"
    return {
        "retrieval_reports": [TaskReport(
            name=name, status=TaskOutcome.SKIPPED, reason=msg,
        )],
        "errors": [msg],
    }


def _mark_step(state: TripState, step: int, text: str) -> None:
    try:
        set_step_active(state.request_id, step, text)
    except Exception:
        pass   # 进度上报失败不应影响检索本身


async def search_flights_node(state: TripState) -> dict:
    """航班检索分支（Agent 2 并行分支之一）。"""
    if (skip := _require_parsed(state, "search_flights", 1)):
        return skip
    _mark_step(state, 1, f"正在搜索 {state.parsed.dest} 的航班...")
    mcp = MockMCPServer()
    return await _run_retrieval(
        state, "search_flights", "flights", lambda: search_flights(mcp, state.parsed),
    )


async def search_hotels_node(state: TripState) -> dict:
    """住宿检索分支（Agent 2 并行分支之一）。"""
    if (skip := _require_parsed(state, "search_hotels", 1)):
        return skip
    mcp = MockMCPServer()
    return await _run_retrieval(
        state, "search_hotels", "hotels", lambda: search_hotels(mcp, state.parsed),
    )


async def search_attractions_node(state: TripState) -> dict:
    """景点检索分支（Agent 2 并行分支之一）。"""
    if (skip := _require_parsed(state, "search_attractions", 1)):
        return skip
    provider = select_provider()
    return await _run_retrieval(
        state, "search_attractions", "attractions", lambda: search_attractions(provider, state.parsed),
    )


async def rag_node(state: TripState) -> dict:
    """攻略检索分支（Agent 2 并行分支之一）。

    检索本身是同步的（Chroma 查询），放进线程避免阻塞事件循环——
    否则"并行"只是名义上的：一个同步热点会让其他分支排队等待。
    """
    if (skip := _require_parsed(state, "rag", 2)):
        return skip
    _mark_step(state, 2, f"正在检索 {state.parsed.dest} 的旅行攻略...")
    store = RAGStore()
    return await _run_retrieval(
        state, "rag", "knowledge",
        lambda: asyncio.to_thread(retrieve_guides, store, state.parsed, limit=5),
    )


async def aggregate_node(state: TripState) -> dict:
    """汇总并行检索结果（Agent 2 fan-in）。

    职责刻意保持极简：**只聚合、不判断**。各分支已把状态写进
    ``retrieval_reports``，这里把它整理成 planner 需要的 ``searches`` 形状，
    并把降级情况如实写进 ``errors`` 供下游标注"部分结果"。

    不在这里做"质量判断"（如"结果太少就重查"）：那属于策略，放在聚合里
    会与各分支的失败处理纠缠。当前阶段只需保证**失败可见、不被伪装成成功**。
    """
    reports = state.retrieval_reports or []
    if not reports:
        return {}

    out: dict = {}
    # 只要有一个搜索类分支跑过就要产出 searches。**不能按单个分支名判断**：
    # 已预订阶段会跳过 search_flights，若以它为准，hotels 与 attractions
    # 的结果会被一起丢掉——跳过机酒查询不等于放弃景点。
    search_branches = {"search_flights", "search_hotels", "search_attractions"}
    if any(r.name in search_branches for r in reports):
        out["searches"] = {
            "flights": state.flights or [],
            "hotels": state.hotels or [],
            "attractions": state.attractions or [],
        }
    if any(r.name == "rag" for r in reports):
        out["knowledge"] = state.knowledge or []

    parts = []
    for r in sorted(reports, key=lambda x: x.name):
        if r.status == TaskOutcome.OK:
            parts.append(f"{r.name}={r.n_results}")
        else:
            parts.append(f"{r.name}:{r.status.value}")
    detail = ", ".join(parts)
    # 检索阶段墙钟 = 最早开始 → 最晚结束（含各自的排队等待）。
    # 不能取 max(elapsed_s)：被限流的分支在排队，取执行时长会漏掉等待，
    # 让串行执行也显示成 0.5s——这个数字是用来判断并行是否生效的，不能失真。
    span = (
        max((r.ended_at or 0.0) for r in reports)
        - min((r.started_at or 0.0) for r in reports)
        if any(r.ended_at is not None for r in reports) else 0.0
    )
    logger.info(
        f"[{state.request_id}] 🔀 检索汇总: {detail}, 阶段墙钟={span:.2f}s"
    )
    return out


async def plan_node(state: TripState) -> dict:
    """行程规划节点"""
    if not state.parsed:
        # 没有可信的约束就不该规划：planner 只能靠编。这里同时挡下"解析整个
        # 没跑"和"解析失败了但 state 里还留着上游的旧参数"两种情况——后者
        # 正是 parse_node 之前漏清 `parsed` 造成的（见该节点注释）。
        logger.error(f"[{state.request_id}] 🚫 无可信约束（parsed 为空），拒绝规划")
        return {"itinerary": Itinerary(title="无法生成行程", status="error")}
    if not is_supported_dest(state.parsed.dest):
        # 与路由层同一道闸门，这里再拦一次：路由是本轮决策，而 state 可能被
        # 历史/测试直接构造。闸门放在"真正会编内容的地方"才最可靠。
        logger.error(
            f"[{state.request_id}] 🚫 目的地不受支持（{state.parsed.dest}），拒绝规划"
        )
        return {
            "itinerary": Itinerary(title="无法生成行程", status="error"),
            "errors": [f"目的地不受支持: {state.parsed.dest}"],
        }
    logger.info(f"[{state.request_id}] 📋 阶段3/4：生成行程... 搜索数据={len(state.searches or {})}类, 攻略={len(state.knowledge or [])}条")
    set_step_active(state.request_id, 3, f"正在为 {state.parsed.dest} {state.parsed.days}天行程规划...")
    t0 = time.time()
    try:
        llm = _llm_for(state)
        searches = state.searches or {}
        knowledge = state.knowledge or []
        itinerary = await plan_agent(
            llm, state.parsed, searches, knowledge,
            context=state.context,
            previous_itinerary=state.previous_itinerary,
            locked_items=state.travel_state.locked_items if state.travel_state else None,
        )
        if state.errors:
            itinerary.status = "partial"
        thinking = f"已生成 {len(itinerary.days)} 天行程: " + "; ".join([f"第{d.day_index}天: {d.theme}" for d in itinerary.days[:3]])
        if len(itinerary.days) > 3:
            thinking += " ..."
        set_step_done(state.request_id, 3, thinking)
        logger.info(f"[{state.request_id}] ✅ 行程生成完成: {len(itinerary.days)}天, ¥{itinerary.total_cost_estimate:.0f}, 总耗时={time.time()-t0:.1f}s")
        return {"itinerary": itinerary}
    except Exception as e:
        logger.error(f"[{state.request_id}] ❌ 行程生成失败: {e}")
        set_step_done(state.request_id, 3, f"⚠️ 行程生成失败: {e}")
        return {
            "itinerary": Itinerary(
                title="生成失败",
                status="error",
            ),
            "errors": [f"行程规划失败: {e}"],
        }


async def validate_node(state: TripState) -> dict:
    """行程确定性校验节点（Phase 4 的挂载点）。

    校验器不修改行程，只产出结构化问题。修订闭环下一步接入：
    拿到 errors 后定向喂回 planner，并限制轮数。

    **唯一的例外**是未确认的机酒条目：校验如实报出之后会被
    ``strip_unconfirmed_booking_items`` 移除。顺序不能颠倒——先删再校验会让
    ``fabricated_booking`` 永不触发，缺陷从观测里消失；而只报不删，用户最终
    拿到的仍是那份编造了机酒、状态却是 ``ok`` 的行程（修订轮数用尽后照发）。
    """
    from src.validation import (
        ValidationReport,
        normalize_costs,
        strip_unconfirmed_booking_items,
        validate_itinerary,
    )

    ts = state.travel_state
    locks = [li.model_dump() for li in ts.locked_items] if ts else None

    def _check(itin) -> ValidationReport:
        # 传入本次检索证据：来源标记必须能对应到真实结果，否则
        # "search:*" 只是模型自己写的一行字（Agent 4 工作项 ①）。
        return validate_itinerary(
            itin,
            expected_days=state.parsed.days if state.parsed else None,
            budget_cny=state.parsed.budget_cny if state.parsed else None,
            locks=locks,
            retrieval=state.retrieval_reports,
        )

    # 口径一：模型**原始输出**的检测结果。它的用途只有一个——留存证据
    # "模型这一轮干了什么"。它不是交付判定，见下面的口径二。
    report = _check(state.itinerary)
    n_err = len(report.errors)
    logger.info(
        f"[{state.request_id}] 🔍 约束校验: {'通过' if report.passed else f'{n_err} 项失败'}"
        f"{', 问题=' + ','.join(sorted(report.by_code())) if report.issues else ''}"
    )

    # 确定性兜底：未确认的机酒不得到达用户。放在校验**之后**，因此上面那份
    # 报告仍如实记录了模型编造了什么——移除是为了保护用户，不是为了好看。
    stripped: list[str] = []
    if state.itinerary is not None:
        stripped = strip_unconfirmed_booking_items(state.itinerary)
        if stripped:
            logger.warning(
                f"[{state.request_id}] 🚫 移除未确认的机酒条目 {len(stripped)} 项: "
                f"{'; '.join(stripped[:3])}"
            )
        # 账目对齐：模型漏给 total_cost_estimate 时它默认为 0，而校验只报
        # WARNING，行程会带着「总花费¥0」发出去，下面却列着几千块的条目。
        # 与上面同样放在校验**之后**：报告已如实记下不一致，这里只保证交付自洽。
        cost_fixed = normalize_costs(state.itinerary)
        if cost_fixed:
            logger.warning(
                f"[{state.request_id}] 💰 修正账目 {len(cost_fixed)} 项: "
                f"{'; '.join(cost_fixed[:3])}"
            )

    # 口径二：**交付物**的检测结果（移除后）。路由与"是否通过"必须以它为准。
    #
    # 为什么两个口径必须分开，而不能共用上面那份报告（这是实测踩出来的）：
    # 共用时 ``state.validation`` 描述的是**已不存在的行程**。后果有两层——
    #   1. 路由去追一个已经被确定性兜底解决掉的问题。实测日志：检出
    #      ``fabricated_booking`` → 判 REVISE → 模型**再次编造** → 再移除
    #      → 无进展守卫中止。白烧一次 LLM 调用，而这一轮注定不会更好：
    #      planner 的提示词层已经明说不得编造，它仍然编，确定性兜底才是
    #      真正生效的那一层。
    #   2. 一份干净的交付物被记成失败（``passed=False``），评估报告里还会
    #      据此误报"口径发散：疑似锁定项识别不全"——那是拿"移除前的行程"
    #      当成了错误原因，把修复动作误读成锁定项没识别出来。
    # 移除命中时重算一次（纯计算，无 LLM 调用）；没命中就直接复用，保持
    # 原有单次校验的开销不变。``report`` 中的编造证据不会因此丢失——它原样
    # 写进 ``validation_history`` 的 ``detected_codes``。
    delivered = _check(state.itinerary) if stripped else report

    out: dict = {
        "validation": delivered,
        "validation_history": [{
            "round": state.revision_round,
            # --- 交付口径（移除后）：路由与是否通过以此为准 ---
            "passed": delivered.passed,
            "codes": delivered.by_code(),
            # 只含 ERROR 的 code 集合，供"有没有进展"的判定使用。
            # 必须与 ``codes`` 分开记录：``codes`` 是全量计数（含 INFO/WARNING），
            # 而判定进展比的是**阻塞性问题**。两者混用会让比较失真——
            # 只要报告里存在任一 INFO，全量集合就恒不等于 ERROR 集合，
            # 于是"问题没变"永远判不出来，系统会白烧轮次（实测成都场景：
            # 两轮问题码一字不差，却跑满了上限）。
            "error_codes": sorted({i.code for i in delivered.errors}),
            # --- 模型原始输出口径（移除前）：**仅作证据**，不参与判定 ---
            # 评估要回答"模型有没有违反机酒边界"，靠的是这一项；判定要回答
            # "交付物行不行"，靠的是上面三项。两者口径不同、用途不同，
            # 混用就会同时犯上面 1、2 两类错。
            "detected_codes": report.by_code(),
            "stripped": list(stripped),
        }],
    }
    if state.itinerary is not None:
        out["itinerary"] = state.itinerary
    # 刻意**不**把移除写进 ``errors``。那是成功执行了边界约束，不是运行期
    # 故障——写进 errors 会让它被 ``failed_nodes`` 当成节点异常统计，把一个
    # 正常动作报成系统出了问题（与澄清缺陷同一类错误：内容放错了通道）。
    # 证据留在两处已足够：``validation_history`` 的 ``detected_codes`` /
    # ``stripped``（模型编造了什么、被移除了什么）。
    return out


async def revise_node(state: TripState) -> dict:
    """定向修订节点（Phase 4）。

    设计要点：
    - **只喂具体问题**，不是"重做一遍"，避免模型改坏已正确的部分；
    - **限制轮数**，达到上限后返回部分结果和未解决问题，不无限循环；
    - 修订后若仍丢锁定项，直接判失败而不是继续重试。

    轮次由 ``state.revision_round`` 记录，路由函数据此决定是否继续。
    """
    from src.validation import ValidationReport, validate_itinerary

    report = state.validation
    issues = report.errors if report else []
    if not issues:
        return {}

    rnd = state.revision_round + 1
    logger.info(
        f"[{state.request_id}] 🔧 定向修订 第{rnd}轮: "
        f"{', '.join(sorted(i.code for i in issues))}"
    )

    llm = _llm_for(state)
    ts = state.travel_state
    try:
        revised = await plan_agent(
            llm, state.parsed, state.searches or {}, state.knowledge or [],
            context=state.context,
            previous_itinerary=state.previous_itinerary,
            locked_items=ts.locked_items if ts else None,
            issues=issues,
            draft=state.itinerary,
        )
    except Exception as e:
        logger.error(f"[{state.request_id}] ❌ 修订失败: {e}")
        return {
            "revision_round": rnd,
            "errors": [f"行程修订失败: {e}"],
        }

    # 修订后立刻重校验，供路由函数判断是否收敛。
    # 这里必须同样传 retrieval：若首轮因"来源无证据"判失败、修订后不核验来源，
    # 复校会直接通过——那不是修好了，而是**校验标准被悄悄放松了**，
    # 路由层会据此判定收敛并结束。
    def _check(itin) -> ValidationReport:
        return validate_itinerary(
            itin,
            expected_days=state.parsed.days if state.parsed else None,
            budget_cny=state.parsed.budget_cny if state.parsed else None,
            locks=[li.model_dump() for li in ts.locked_items] if ts else None,
            retrieval=state.retrieval_reports,
        )

    new_report = _check(revised)
    # 与 ``validate_node`` 同款两口径：模型输出留证据，交付物定判定。
    # 漏了这一步，``state.validation`` 又变回"移除前"的行程，于是追打已被
    # 兜底解决的问题会从首轮蔓延到每一轮。实测：模型在修订轮里**再次编造**
    # 机酒——正说明"再修一轮"对它无效，兜底才是真正生效的那一层。
    from src.validation import normalize_costs, strip_unconfirmed_booking_items

    stripped = strip_unconfirmed_booking_items(revised)
    if stripped:
        logger.warning(
            f"[{state.request_id}] 🚫 修订轮移除未确认的机酒 "
            f"{len(stripped)} 项: {'; '.join(stripped[:3])}"
        )
        new_report = _check(revised)

    # 修订轮同样要对齐账目：模型在新一轮里照样可能漏给 total_cost_estimate。
    # 漏了这一步，首轮修好的金额会在修订后被打回原形。
    cost_fixed = normalize_costs(revised)
    if cost_fixed:
        logger.warning(
            f"[{state.request_id}] 💰 修订轮修正账目: {'; '.join(cost_fixed[:3])}"
        )
        new_report = _check(revised)
    logger.info(
        f"[{state.request_id}] 🔧 修订后校验: "
        f"{'通过' if new_report.passed else str(len(new_report.errors)) + ' 项仍失败'}"
    )
    # **不**在这里追加 ``validation_history``：紧接着的 ``validate_node`` 会对
    # 同一份行程再校验一次并追加，两者数值必然相同。多这一条会让无进展守卫
    # 拿"自己和自己比"，每轮都判定"无进展"，把修订上限实际压成 1 轮。
    return {
        "itinerary": revised,
        "validation": new_report,
        "revision_round": rnd,
    }


def recovery_plan(state: TripState) -> tuple[str, str]:
    """校验失败后该怎么办：返回 ``(动作, 理由)``。

    **不是所有失败都该重写行程**（Agent 4 工作项 ②）。把三类失败区别开：

    - ``REASK``：缺的是用户输入（天数、日期）。重试 planner 多少轮都没用，
      因为 planner 只能猜——最后会报"已达修订上限"，让用户以为系统尽力了。
    - ``RETRIEVE``：缺的是外部数据。但**只有真的没取到的分支才值得重跑**
      （``timeout``/``error``）。若三个分支都 ``empty``，数据源已经明确
      回答"没有"，重检索只会再来一次空；此时退回修订或如实返回。
    - ``REVISE``：planner 有能力在当前输入下改好（账目、锁定项、时间表）。

    所有动作都受 ``MAX_REVISION_ROUNDS`` 约束——**追问与重检索同样消耗
    轮次预算**，否则"先重检索再修订"可以无限交替，回到无界重试。
    """
    from src.config_limits import MAX_REVISION_ROUNDS
    from src.validation import (
        Remedy,
        dominant_remedy,
        useful_retrieval_nodes,
    )

    report = state.validation
    if report is None or report.passed:
        return "done", "校验通过"

    remedy = dominant_remedy(report)
    if remedy is None:
        return "done", "无 error"

    if state.revision_round >= MAX_REVISION_ROUNDS:
        return "done", (
            f"已达处置上限({MAX_REVISION_ROUNDS}轮)，返回部分结果，"
            f"未解决: {', '.join(sorted(report.by_code()))}"
        )

    # 无进展则停：问题码与上一轮**完全相同**，说明这一轮重试没有改变任何东西，
    # 再用同样的输入跑一遍只会得到同样的结果。
    #
    # 这条规则是在实测里长出来的：修好分流后，成都场景从 0 轮修订变成烧满
    # 2 轮（LLM 调用 3→5），而两轮的问题码一字不差——**分流本身把一个
    # "不用重试"的场景变成了白烧调用**。只按类型分流还不够，还要看上一轮
    # 到底有没有推进。
    #
    # 只比 ERROR 的 code 集合（不比计数）：同类问题从 3 项降到 1 项算有进展，
    # 值得再试一轮；而代码集合不变时，多出来的轮次没有信息增量。
    #
    # 取 ``error_codes`` 而不是 ``codes``：后者含 INFO/WARNING，与当前
    # 的 ERROR 集合天然不等，比较永远为假——守卫形同虚设。
    prev_codes = [
        set((h or {}).get("error_codes") or [])
        for h in (state.validation_history or [])[:-1]
    ]
    cur_codes = {i.code for i in report.errors}
    if prev_codes and cur_codes and cur_codes == prev_codes[-1]:
        return "done", (
            "本轮问题与上一轮相同（无进展），停止重试并返回部分结果，"
            f"未解决: {', '.join(sorted(cur_codes))}"
        )

    if remedy is Remedy.REASK:
        from src.validation import REASK_FIELDS

        fields = sorted({
            f for i in report.errors
            for f in REASK_FIELDS.get(i.code, ())
        })
        return "ask", f"缺用户输入（{','.join(fields) or '待确认参数'}），重试无法收敛"

    if remedy is Remedy.RETRIEVE:
        nodes = useful_retrieval_nodes(state.retrieval_reports, remedy)
        if nodes:
            return "re_retrieve", f"数据未取到（{','.join(nodes)}），先补齐数据再修订"
        # 没有失败分支 → 不是"没拿到"，而是"确实没有"。
        # 此时重检索注定重复，**修订也同样注定重复**：planner 面对的是同一批
        # 空数据，再写一遍只能得到另一个同样编造的来源标记。实测成都场景正是
        # 如此——三个分支全部 `empty`，修订一轮后问题码仍是同一个
        # `unverified_provenance`，唯一变化是白烧了一次调用。
        # 所以这里直接结束，而不是"改为修订"再烧一轮。
        return "done", (
            "数据源已明确返回（无失败分支），重检索与修订都无法改变结果，"
            f"如实返回并标注: {', '.join(sorted(report.by_code()))}"
        )

    return "revise", f"可由 planner 修正: {', '.join(sorted(report.by_code()))}"


def route_after_validate(state: TripState) -> str:
    """校验后的路由：按失败类型分流到修订/重检索/追问/结束。"""
    action, reason = recovery_plan(state)
    if action == "done":
        if state.validation is not None and not state.validation.passed:
            logger.warning(f"[{state.request_id}] ⚠️ {reason}")
    else:
        logger.info(f"[{state.request_id}] 🔀 失败处置={action}：{reason}")
    return action


# 追问用的字段名 → 中文说法。用户看不懂 days/start_date 这种内部字段名。
_FIELD_LABELS: dict[str, str] = {
    "days": "出行天数",
    "start_date": "出发日期",
    "budget_cny": "预算",
    "dest": "目的地",
}


async def ask_node(state: TripState) -> dict:
    """追问节点：把"缺什么"变成一句用户能直接回答的问题。

    为什么不在这里调 LLM 生成话术：问题本身是结构化的（缺天数还是缺日期），
    用模板拼出来即可，且**确定、可测、零成本**。让模型润色一句话的收益
    远小于它带来的不确定性——问错字段比问得生硬严重得多。
    """
    from src.validation import REASK_FIELDS

    report = state.validation
    fields: list[str] = []
    for issue in (report.errors if report else []):
        for f in REASK_FIELDS.get(issue.code, ()):
            if f not in fields:
                fields.append(f)

    # Parameter extraction can stop before planning starts. In that case there
    # is no ValidationReport yet, so derive the same answerable question from
    # the extracted params and the supported-city list.
    params = state.param_result.params if state.param_result else {}
    if report is None:
        dest = params.get("dest")
        if not is_supported_dest(str(dest)) and "dest" not in fields:
            fields.insert(0, "dest")
        try:
            has_days = int(params.get("days")) > 0
        except (TypeError, ValueError):
            has_days = False
        if not has_days and "days" not in fields:
            fields.insert(1 if "dest" in fields else 0, "days")

    options: list[str] = []
    if fields:
        labels = "、".join(_FIELD_LABELS.get(f, f) for f in fields)
        reply = f"这个行程还差一点信息才能定下来：请告诉我{labels}。"
        if "dest" in fields:
            preferred = ("东京", "大阪", "京都", "北海道", "首尔", "曼谷")
            options = [city for city in preferred if city in SUPPORTED_CITIES]
            if options:
                reply += f"可选目的地包括：{'、'.join(options)} 等。"
        if "days" in fields and "dest" in fields:
            reply = (
                f"请告诉我想去哪个城市、计划玩几天？"
                f"可选目的地包括：{'、'.join(options)} 等。"
                if options else "请告诉我想去哪个城市、计划玩几天？"
            )
    else:
        reply = "这个行程还有关键信息没确定，能否补充一下具体要求？"

    logger.info(f"[{state.request_id}] ❓ 向用户追问: {reply}")
    primary_field = next((f for f in ("dest", "days") if f in fields), fields[0] if fields else None)
    return {
        # 复用 param_result 的追问通道：api/chat 已经会把它当作
        # "需要用户补充信息"返回，前端无需新增分支。
        "param_result": ParamResult(
            params=params, complete=False, reply=reply,
            options=options, field=primary_field,
        ),
        "recovery_action": "ask",
    }


async def re_retrieve_node(state: TripState) -> dict:
    """重检索节点：只重跑本次失败的分支，然后重新规划（Agent 4 工作项 ②）。

    与修订的区别：修订是"在同样的数据上换一种编法"，本节点是"先把数据补齐"。
    数据残缺时修订往往只是把一项错误换成另一项错误——planner 看不到的东西，
    重写多少遍也看不到。

    **只重跑 timeout/error 的分支**（由 ``useful_retrieval_nodes`` 判定）：
    已成功的分支重跑只会拿到同样的数据。若一个失败分支都没有，路由层根本
    不会走到这里。

    检索函数一律取**本模块的全局名**（``search_flights`` 等，见文件顶部导入），
    不在此处 ``from src.agents...`` 重新导入。理由：重试路径与主路径必须走
    同一个绑定。本地重新导入会让两条路径在注入/替换（测试替身、灰度替换、
    多 provider）时分叉——重试悄悄绕过了主路径正在用的实现，而日志上看不出
    区别，只会表现为"重试了但还是空"。
    """
    from src.validation import Remedy, useful_retrieval_nodes

    nodes = useful_retrieval_nodes(state.retrieval_reports, Remedy.RETRIEVE)
    if state.skip_transport:
        nodes = [node for node in nodes if node not in ("search_flights", "search_hotels")]
    rnd = state.revision_round + 1
    logger.info(
        f"[{state.request_id}] 🔁 重检索 第{rnd}轮: {','.join(nodes)}"
    )

    if not state.parsed:
        return {"revision_round": rnd, "errors": ["重检索缺少解析结果"]}

    out: dict = {"revision_round": rnd, "recovery_action": "re_retrieve"}
    for node in nodes:
        if node == "search_flights":
            branch = lambda: search_flights(MockMCPServer(), state.parsed)
            field = "flights"
        elif node == "search_hotels":
            branch = lambda: search_hotels(MockMCPServer(), state.parsed)
            field = "hotels"
        elif node == "search_attractions":
            provider = select_provider()
            branch = lambda: search_attractions(provider, state.parsed)
            field = "attractions"
        elif node == "rag":
            store = RAGStore()
            branch = lambda: asyncio.to_thread(
                retrieve_guides, store, state.parsed, limit=5,
            )
            field = "knowledge"
        else:
            logger.warning(f"[{state.request_id}] ⚠️ 未知分支，跳过重检索: {node}")
            continue

        # 复用 _run_retrieval 的超时/异常隔离与报告记录，重检索失败也如实
        # 标注，不会伪装成成功。
        result = await _run_retrieval(state, node, field, branch)
        for k, v in result.items():
            if k == "retrieval_reports":
                out.setdefault(k, []).extend(v)
            elif k == "errors":
                out.setdefault(k, []).extend(v)
            else:
                out[k] = v

    # 重检索后数据已变，需要重整 searches/knowledge 供 planner 使用
    merged = TripState(**{
        **state.model_dump(),
        "flights": out.get("flights", state.flights),
        "hotels": out.get("hotels", state.hotels),
        "attractions": out.get("attractions", state.attractions),
        "knowledge": out.get("knowledge", state.knowledge),
    })
    agg = await aggregate_node(merged)
    out.update({k: v for k, v in agg.items() if k not in out})
    return out


async def query_rewrite_node(state: TripState) -> dict:
    """Query 重写节点：合并历史为自包含 query"""
    logger.info(f"[{state.request_id}] 🔄 Query重写...")
    llm = _llm_for(state)
    result = await query_rewrite(llm, state.raw_query, history=state.context)
    return {"rewritten_query": result.query}


async def intent_node(state: TripState) -> dict:
    """意图分类节点"""
    logger.info(f"[{state.request_id}] 🏷️ 意图分类...")
    llm = _llm_for(state)
    result = await intent_agent(llm, state.rewritten_query)
    return {"intent_result": result}


async def param_extract_node(state: TripState) -> dict:
    """参数提取节点"""
    if not state.intent_result or state.intent_result.intent != IntentType.TRAVEL:
        return {"param_result": ParamResult(complete=False, reply="")}

    logger.info(f"[{state.request_id}] 📋 参数提取...")
    llm = _llm_for(state)
    result = await param_extract(
        llm,
        state.rewritten_query,
        accumulated_params=state.accumulated_params,
    )
    # 把提取的参数填入 parsed，让下游 search/rag/plan 节点能继续工作
    parsed = None
    if result.complete:
        from src.models import ParsedConstraint
        parsed = ParsedConstraint(
            # **归一化成可检索的城市名**。检索层按城市名做**精确**过滤
            # （`RAGStore.search` 的 `where={"city": city}`），而模型有时会带上
            # 行政区后缀或省名前缀。实测 `RAGStore.search("北京市")` 命中 **0 条**、
            # `search("北京")` 命中 4 条——原样透传等于让用户因为多写一个字
            # 就拿不到任何攻略，而检索"成功返回 0 条"在下游看起来是正常的空结果。
            # 判定与归一化用同一个函数，避免"闸门认得、检索找不到"的错位。
            dest=resolve_dest(result.params.get("dest")) or result.params.get("dest", ""),
            origin=(
                resolve_dest(result.params.get("origin"))
                or result.params.get("origin")
            ),
            # days/members/start_date 的归一化在 `ParsedConstraint` 自身
            # （field_validator），这里不再重复——两处实现会漂移。
            days=result.params.get("days", 1),
            budget_cny=result.params.get("budget_cny"),
            start_date=result.params.get("start_date"),
            members=result.params.get("members", ["成人"]),
            interests=result.params.get("interests", []),
        )
    return {"parsed": parsed, "param_result": result, "accumulated_params": result.params}


def build_travel_state(
    query: str,
    params: dict,
    previous: "TravelState | None" = None,
    *,
    status: FieldStatus = FieldStatus.USER_PROVIDED,
    source: str = "param_extract",
) -> "TravelState":
    """由本轮参数与历史状态构建 TravelState（含阶段识别与锁定识别）。

    这一步是 Phase 1 的核心接线：此前 `accumulated_params` 是无保护的浅合并，
    已预订信息没有任何表达位置。现在：
    - 阶段由规则识别并可解释（stage_reason）；
    - 已确认预订被登记为锁定项，并随状态传给 planner；
    - 字段级更新受置信度与锁定保护，历史值不会被静默覆盖。
    """
    from src.state import TravelState, apply_stage, apply_updates
    from src.state.lock_detect import apply_locks

    ts = previous.model_copy(deep=True) if previous is not None else TravelState()

    # 明确修改意图（"改成"、"换成"）允许覆盖锁定字段
    explicit = _explicit_change_fields(query)
    apply_updates(ts, params, status=status, source=source, explicit_fields=explicit)

    apply_stage(ts, query)
    apply_locks(ts, query)

    missing = detect_missing(ts)
    ts.missing = missing
    return ts


# 用户明确要求修改某字段的表达
_EXPLICIT_PATTERNS: list[tuple[str, str]] = [
    (r"(改|换|改成|换成|变成)[^。！？]{0,6}?(?:天|日)", "days"),
    (r"(预算|花费)[^。！？]{0,6}(改|换|变成|调整)", "budget_cny"),
    (r"(改|换|改成|换成)[^。！？]{0,6}(去|目的地|城市)", "dest"),
    (r"(去掉|取消)[^。！？]{0,4}(酒店|住宿)", "lodging"),
]


def _explicit_change_fields(query: str) -> set[str]:
    """识别用户明确要求修改的字段，用于放行锁定保护。"""
    import re
    fields: set[str] = set()
    for pattern, field in _EXPLICIT_PATTERNS:
        if re.search(pattern, query or ""):
            fields.add(field)
    return fields


def detect_missing(state: "TravelState") -> list:
    """识别阻塞规划的关键信息缺失，生成结构化追问。

    路线文档要求"缺失信息时提出最少量的澄清问题，不生成伪确定结果"。
    这里只对真正阻塞的字段追问，避免连环问。
    """
    from src.state.travel_state import MissingInfo

    missing: list[MissingInfo] = []
    if not state.get("dest"):
        missing.append(MissingInfo(
            field="dest", question="想去哪个城市？", blocking=True,
        ))
    if not state.get("days"):
        missing.append(MissingInfo(
            field="days", question="打算玩几天？", blocking=True,
        ))
    return missing


# 目的地判定。**代码判定，不是提示词约束**——提示词只是个建议，模型可以不听；
# 这里才是真正的闸门。此前该白名单只以自然语言写在 `parse_agent` 的 SYSTEM_PROMPT
# 里，`param_extract` 那条路完全没有，导致同一句"火星玩3天"时对时错（见
# `route_by_intent` 注释）。
#
# 实现与数据来源见 `src/destinations.py`：放在独立模块是因为编排层与
# `parse_agent` 都要用它，而本模块已经 import `parse_agent`，反向 import 会成环。
#
# `_SUPPORTED_DESTS` 保留为兼容旧引用名。语义是**城市**集合，省名刻意不在其中
# （省名不是一个能检索的目的地）。
_SUPPORTED_DESTS = SUPPORTED_CITIES


def _parsed_from_params(state: TripState) -> "ParsedConstraint | None":
    """从 `param_result.params` 还原一个 ParsedConstraint，用于目的地校验。

    只为读 `dest`，因此其它字段给安全默认值。
    """
    params = state.param_result.params if state.param_result else None
    if not params:
        return None
    from src.models import ParsedConstraint

    return ParsedConstraint(
        dest=str(params.get("dest") or ""),
        days=int(params.get("days") or 1),
    )


def route_by_intent(state: TripState) -> str:
    """根据意图结果路由：chitchat / cancel / incomplete / proceed

    取消优先于参数完整度：用户说"算了不去了"时，即使上一轮参数完整，
    也必须走结束而不是继续规划。

    参数"完整"但**目的地不受支持**时同样走 ``incomplete``。这一条不是新增限制，
    而是把原本靠提示词约束的规则变成确定性判断——见 ``is_supported_dest``。
    没有它，`param_extract` 那条路（提示词里只举了例子、没有白名单）偶尔会把
    "火星"当成合法目的地放行，`parse_agent` 那条路（提示词里有白名单）则稳定
    拒绝；同一个输入因此**时对时错**。实测 `param_extract("火星玩3天")` 5 次里
    有 1 次返回 `complete=True, dest='火星'`，于是 planner 会给一个不存在的地方
    编出完整行程，而校验全绿。
    """
    from src.state import is_cancellation

    if is_cancellation(state.rewritten_query or state.raw_query):
        return "cancel"
    if not state.intent_result or state.intent_result.intent == IntentType.CHITCHAT:
        return "chitchat"
    if state.param_result and not state.param_result.complete:
        return "incomplete"
    placed = state.parsed if state.parsed else _parsed_from_params(state)
    if placed is not None and not is_supported_dest(placed.dest):
        logger.info(
            f"[{state.request_id}] 🚫 目的地不受支持（{placed.dest}）→ 转为追问；"
            f"否则 planner 会为不存在的地点编造行程"
        )
        return "incomplete"
    return "proceed"


def plan_retrieval_tasks(state: TripState) -> list[RetrievalTask]:
    """生成本轮需要执行的检索任务清单（Agent 2）。

    任务集由**旅行阶段**决定，而非固定写死——这是"阶段感知"的落点：
    已预订阶段不再重新查询用户已经订好的机票和酒店，只补景点。
    """
    ts = state.travel_state
    return plan_tasks(ts.stage if ts else None, ts.locked_items if ts else [])


def route_retrieval(state: TripState) -> list[str]:
    """fan-out 路由：根据阶段返回本阶段要激活的检索分支（可多个）。

    返回空列表是**不安全**的：图会判定"没有后继"而直接结束，结果是既没有
    行程也没有错误——一次静默的失败。因此这里对空结果做兜底并告警：
    ``plan_tasks`` 结构上总会保留至少一个分支，兜底只为防住未来的改动。

    为什么不是每个分支一条独立条件边：LangGraph 不允许同一节点挂多条
    无名条件边（``Branch with name None already exists``）。单条边返回列表
    即可完成 fan-out，且每个分支恰好激活一次。
    """
    nodes = [t.node for t in plan_retrieval_tasks(state)]
    if state.skip_transport:
        nodes = [node for node in nodes if node not in ("search_flights", "search_hotels")]
    if not nodes:
        # 不该发生。若真发生，宁可全查也不要静默结束。
        logger.warning(
            f"[{state.request_id}] ⚠️ 检索任务集为空，回退为全量检索"
            f"（预期 stage={state.travel_state.stage.value if state.travel_state else None}）"
        )
        return [node for node in _RETRIEVAL_BRANCHES
                if not (state.skip_transport and node in ("search_flights", "search_hotels"))]
    return nodes


# 分支全集。新增检索分支时必须同时改这里和合理分析它的依赖关系。
_RETRIEVAL_BRANCHES = ("search_flights", "search_hotels", "search_attractions", "rag")


async def travel_state_node(state: TripState) -> dict:
    """旅行状态构建节点（Phase 1）。

    把本轮提取的参数、历史状态、阶段线索和预订事实合并成 TravelState。
    这是已预订信息进入规划视野的唯一入口——此前它在链路中无处存放。
    """
    if not state.intent_result or state.intent_result.intent != IntentType.TRAVEL:
        return {}

    params = state.param_result.params if state.param_result else {}
    ts = build_travel_state(
        state.rewritten_query or state.raw_query,
        params,
        previous=state.travel_state,
    )
    logger.info(
        f"[{state.request_id}] 🧭 旅行状态: 阶段={ts.stage.value}"
        f"({ts.stage_reason}), 锁定项={len(ts.locked_items)}, "
        f"缺失={[m.field for m in ts.missing]}"
    )
    return {"travel_state": ts}


class Orchestrator:
    """Multi-Agent 编排器"""

    def __init__(self, disable_thinking: bool = False):
        self.disable_thinking = disable_thinking
        self.graph = self._build_graph()

    def _build_graph(self) -> StateGraph:
        builder = StateGraph(TripState)
        builder.add_node("query_rewrite", query_rewrite_node)
        builder.add_node("intent", intent_node)
        builder.add_node("param_extract", param_extract_node)
        builder.add_node("travel_state", travel_state_node)  # Phase 1
        builder.add_node("parse", parse_node)  # 保留：作为降级回退节点
        builder.add_node("search_flights", search_flights_node)          # Agent 2
        builder.add_node("search_hotels", search_hotels_node)            # Agent 2
        builder.add_node("search_attractions", search_attractions_node)  # Agent 2
        builder.add_node("rag", rag_node)
        builder.add_node("aggregate", aggregate_node)   # Agent 2 fan-in
        builder.add_node("plan", plan_node)
        builder.add_node("validate", validate_node)  # Phase 4
        builder.add_node("revise", revise_node)      # Phase 4 定向修订
        builder.add_node("re_retrieve", re_retrieve_node)  # Agent 4 按失败类型分流
        builder.add_node("ask", ask_node)            # Agent 4 追问

        builder.set_entry_point("query_rewrite")
        builder.add_edge("query_rewrite", "intent")
        builder.add_edge("intent", "param_extract")
        builder.add_edge("param_extract", "travel_state")

        # 条件路由
        builder.add_conditional_edges(
            "travel_state",
            route_by_intent,
            {
                "chitchat": "__end__",
                "cancel": "__end__",     # 取消：不继续规划
                "incomplete": "ask",     # 缺目的地/天数时直接向用户澄清
                # proceed 指向 fan-out 锚点：解析成功与降级解析两条路径
                # 共用同一套并行检索，不重复实现。
                "proceed": "retrieve",
            },
        )

        # --- Agent 2：依赖感知的并行检索 ---
        # 单条条件边从锚点 fan-out 到本阶段的任务集：LangGraph 会并行调度
        # 返回的全部分支，每个分支恰好激活一次。
        # 注意不要给 travel_state 再加一条无条件边指向 retrieve——
        # 无条件边与条件边并存时，conditional 的分支判断会被绕过，
        # chitchat/cancel 也会继续往下跑。
        builder.add_node("retrieve", lambda s: {})   # fan-out 锚点
        builder.add_edge("parse", "retrieve")        # 降级路径同样进入并行检索
        builder.add_conditional_edges(
            "retrieve", route_retrieval, list(_RETRIEVAL_BRANCHES),
        )

        # fan-in：所有分支汇入 aggregate。LangGraph 会等齐已激活的入边，
        # 未激活的分支不参与等待（已由测试固化）。
        for _branch in _RETRIEVAL_BRANCHES:
            builder.add_edge(_branch, "aggregate")

        builder.add_edge("aggregate", "plan")
        builder.add_edge("plan", "validate")
        builder.add_conditional_edges(
            "validate",
            route_after_validate,
            {
                "revise": "revise",
                "re_retrieve": "re_retrieve",
                "ask": "ask",
                "done": "__end__",
            },
        )
        builder.add_edge("revise", "validate")   # 修订后回到校验，形成有限闭环
        # 重检索后**重新规划**而不是直接复校：数据变了，行程必须基于新数据
        # 重写；直接复校只会用旧行程对着新数据报错。
        builder.add_edge("re_retrieve", "plan")
        return builder.compile(checkpointer=_PLANNER_CHECKPOINTER)

    async def _invoke(self, payload: TripState | None, config: dict) -> dict:
        """Call ainvoke with config when the graph implementation supports it."""
        try:
            params = inspect.signature(self.graph.ainvoke).parameters
            accepts_config = (
                len(params) >= 2
                or any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in params.values())
            )
        except (TypeError, ValueError):
            accepts_config = True
        if accepts_config:
            return await self.graph.ainvoke(payload, config)
        return await self.graph.ainvoke(payload)

    async def run(self, query: str, context: str | None = None,
                  accumulated_params: dict | None = None,
                  previous_itinerary: Itinerary | None = None,
                  user_id: str | None = None,
                  session_id: str | None = None,
                  request_id: str | None = None,
                  travel_state: TravelState | None = None,
                  skip_transport: bool = False,
                  thread_id: str | None = None) -> TripState:
        """执行一次完整行程规划"""
        rid = request_id or f"req_{uuid.uuid4().hex[:8]}"
        init_progress(rid)
        initial = TripState(
            request_id=rid,
            raw_query=query,
            context=context,
            accumulated_params=accumulated_params or {},
            previous_itinerary=previous_itinerary,
            travel_state=travel_state,
            user_id=user_id or "anonymous",
            session_id=session_id or "anonymous",
            skip_transport=skip_transport,
            disable_thinking=self.disable_thinking,
            t_start=time.perf_counter(),
        )
        config = {"configurable": {"thread_id": thread_id or rid}}
        result = await self._invoke(initial, config)
        # 结果返回后延迟清理进度（给前端足够时间轮询最后一次）
        # 由调用方决定何时 cleanup
        return TripState(**result)

    async def resume(
        self,
        *,
        thread_id: str,
        note: str | None = None,
        request_id: str | None = None,
    ) -> TripState:
        """Resume the last interrupted planner node from its checkpoint."""
        config = {"configurable": {"thread_id": thread_id}}
        snapshot = await self.graph.aget_state(config)
        values = getattr(snapshot, "values", None) or {}
        if not values:
            raise PlannerCheckpointMissing(thread_id)
        updates: dict = {}
        if request_id:
            init_progress(request_id)
            updates["request_id"] = request_id
        if note:
            previous = str(values.get("context") or "").strip()
            addition = f"用户补充：{note}"
            if addition not in previous:
                next_context = f"{previous}\n\n{addition}" if previous else addition
                updates["context"] = next_context
        if updates:
            await self.graph.aupdate_state(config, updates)
        result = await self.graph.ainvoke(None, config)
        return TripState(**result)
