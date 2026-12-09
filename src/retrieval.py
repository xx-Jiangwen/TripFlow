"""检索任务规划（Agent 2）——把"取什么数据"从"怎么取"里拆出来。

依赖感知的核心是一个问题：**这一轮到底需要查什么？**

此前 `search` 节点固定查航班+酒店+景点、`rag` 固定查攻略，无论用户处于
什么阶段。用户说"机票和酒店都订好了"，系统仍然去查机票和酒店，查回来的
结果与用户已确认的预订并列，既浪费调用也让规划 Agent 面对矛盾信息。

这个模块只做纯决策，不执行检索：给定阶段与锁定项，返回任务清单。
把决策独立出来的收益是**可离线断言**——不需要跑检索就能验证
"已预订阶段不会重复查机酒"。
"""

from dataclasses import dataclass

from src.state.travel_state import LockedItem, TravelStage


@dataclass(frozen=True)
class RetrievalTask:
    """一个检索任务：节点名 + 是否需要执行的判定。

    ``node`` 必须是 LangGraph 图中真实存在的分支节点名——fan-out 路由器
    直接把这些名字当作路由目标返回。
    """

    node: str
    data_kind: str     # DATA_KIND_* 常量之一；校验器按它判断"算不算证据"
    reason: str        # 为什么查或不查（进入报告，用于复盘与追问）


# 任务节点名常量：与图定义共用，避免两处字符串漂移。
NODE_FLIGHTS = "search_flights"
NODE_HOTELS = "search_hotels"
NODE_ATTRACTIONS = "search_attractions"
NODE_RAG = "rag"

# 数据类别常量。**这是校验器认识检索分支的唯一依据**——见下方
# ``SEARCH_EVIDENCE_KINDS`` 的说明，校验器不再硬编码节点名。
DATA_KIND_FLIGHTS = "flights"
DATA_KIND_HOTELS = "hotels"
DATA_KIND_ATTRACTIONS = "attractions"
DATA_KIND_KNOWLEDGE = "knowledge"

# 节点名 → 数据类别。校验侧用它把 ``TaskReport.name`` 还原成类别，
# 于是"改任务清单"不再牵连"改校验器"。
_KIND_BY_NODE: dict[str, str] = {
    NODE_FLIGHTS: DATA_KIND_FLIGHTS,
    NODE_HOTELS: DATA_KIND_HOTELS,
    NODE_ATTRACTIONS: DATA_KIND_ATTRACTIONS,
    NODE_RAG: DATA_KIND_KNOWLEDGE,
}

# 能替 ``source="search:*"`` 作证的**数据类别**（原 ``SEARCH_BRANCHES``）。
#
# 为什么按类别而不按节点名定义：这个集合是**来源核验的证据源集合**，不是
# 任务清单的副本。此前写成 ``("search_flights","search_hotels","search_attractions")``
# 三个硬编码节点名，退役机酒检索就意味着同步改校验器——改一次任务清单就得改
# 一次校验器，两处一旦漂移就会出现"任务没跑但被当作跑过"或反之的静默错误。
#
# 入选标准（**不是**"名字里带 search"）——该类别必须提供：
#   1. **结构化**的条目（有名称、坐标等字段），而不是散文段落；
#   2. **可核实**的实时/准实时事实，而不是"某篇攻略这么说"。
#
# 据此：
#   * ``attractions``（POI 检索）入选；
#   * ``knowledge``（rag 攻略正文）**不入选**——攻略不是实时事实，让它作证
#     会让编造的 ``search:*`` 仅凭一篇攻略就"自证"。成都场景恰好是"攻略 5 条
#     命中 + 结构化检索全空"，用 rag 兜底会让这个缺陷重新隐身；
#   * ``flights`` / ``hotels`` **不入选**——新路线已不做机酒检索，这两个类别
#     正在退役（见 ``docs/technical/TripFlow_M0_Boundary_Audit.md`` §3.1）。
#     **刻意保留它们的登记**而不是直接删掉节点：图上分支尚未摘除，若把类别
#     从映射里移除，它们的报告会退化成"类别不明"，而"类别不明"与"不是证据"
#     在行为上无法区分——退役过程中出现的回归会因此看不见。
#
# 已知代价，写明白以免后人误判为"漏配"：证据源现在只剩一个类别，因此一个
# 城市的 POI 检索命中，会为行程里**所有** ``search:*`` 条目作证（跨城市时
# 尤其宽松）。这是**刻意保留的宽判**——收紧成"每条 src 必须在结果里找得到
# 对应条目"需要在 ``TaskReport`` 里留存结果详情，而当前报告只存条数。
# 等 M1 引入城市级来源（``city_knowledge`` 等）后，证据源会自然变多；届时
# 应连同"逐条核对"一起做，而不是现在把集合收紧到判定不稳的程度。
SEARCH_EVIDENCE_KINDS: frozenset[str] = frozenset({DATA_KIND_ATTRACTIONS})


def node_data_kind(node: str) -> str | None:
    """节点名 → 数据类别；未登记的节点返回 ``None``。

    ``None`` 与"已登记但不在证据集合里"必须区别对待：前者是"这个分支是什么
    类别我们还不知道"（新增分支忘了登记），后者是"已知类别，按规则不作证"。
    合并两者会让新增分支**静默**地既不作证也不报错。
    """
    return _KIND_BY_NODE.get(node)


def is_search_evidence(report) -> bool:
    """该检索报告能否替 ``source="search:*"`` 作证。

    判定集中在这里，而不是散在校验器里，理由就是这个函数本身——"什么算证据"
    是一条**策略**，它必须只有一个落点。此前它写在 ``checks.py`` 里并硬编码
    节点名，于是策略与任务定义分居两个模块。

    三个条件缺一不可：

    - **类别**在 ``SEARCH_EVIDENCE_KINDS`` 内（见上）；
    - **状态为 ``ok``**：``empty`` 意味着数据源明确回答"没有"，``timeout``/
      ``error`` 意味着数据源根本没回答——两者都不构成证据；
    - **``n_results > 0``**：状态 ok 但零条同样不构成证据。
    """
    if node_data_kind(getattr(report, "name", "")) not in SEARCH_EVIDENCE_KINDS:
        return False
    if (getattr(report, "n_results", 0) or 0) <= 0:
        return False
    return getattr(getattr(report, "status", None), "value", "") == "ok"

# 锁定项 kind → 被它覆盖的检索任务。
# 用户已订机票 ⇒ 不必再查航班；已订酒店 ⇒ 不必再查酒店。
_LOCK_COVERS: dict[str, tuple[str, ...]] = {
    "flight": (NODE_FLIGHTS,),
    "hotel": (NODE_HOTELS,),
    "train": (NODE_FLIGHTS,),   # 火车票同样替代航班查询
}


def locked_nodes(locked_items: list[LockedItem] | None) -> dict[str, str]:
    """返回 被锁定项覆盖的节点 → 覆盖原因。"""
    covered: dict[str, str] = {}
    for item in locked_items or []:
        for node in _LOCK_COVERS.get(item.kind, ()):
            # 只记首次覆盖，保留最先命中的锁定项名称作为理由
            covered.setdefault(node, f"用户已确认{item.kind}({item.name})，不再重复检索")
    return covered


def _base_tasks() -> list[RetrievalTask]:
    return [
        RetrievalTask(NODE_FLIGHTS, DATA_KIND_FLIGHTS, "查询到达日航班价格"),
        RetrievalTask(NODE_HOTELS, DATA_KIND_HOTELS, "查询住宿价格与位置"),
        RetrievalTask(NODE_ATTRACTIONS, DATA_KIND_ATTRACTIONS, "按兴趣查询景点"),
        RetrievalTask(NODE_RAG, DATA_KIND_KNOWLEDGE, "检索攻略知识"),
    ]


def all_nodes() -> list[str]:
    """全部候选检索分支节点名。

    供评估侧做"计划 vs 实际执行"的差集：**没有报告的分支不一定是漏执行，
    也可能是被阶段主动跳过**，两者含义完全相反。只有对比候选全集才能区分，
    否则跳过的分支在报告里会凭空消失，看起来像"一切正常"。
    """
    return [t.node for t in _base_tasks()]


def plan_tasks(
    stage: TravelStage | None,
    locked_items: list[LockedItem] | None = None,
) -> list[RetrievalTask]:
    """按阶段与锁定项生成本轮检索任务清单。

    阶段语义：

    - ``BOOKED``：机酒已成事实，只补**景点**。锁定项若只覆盖了其中一类
      （例如只订了机票），另一类仍要查。
    - ``BOOKING``：正在比价预订，机酒景全查——此时用户最需要价格对比。
    - ``EXPLORING`` / ``RESEARCHING`` / ``UNKNOWN``：全查。
      未知阶段刻意**不缩减**任务：宁可多查也不能漏查，缩减必须以
      "确认已订"为前提。

    无论哪个阶段都保留 `rag`：攻略属于背景知识，不因阶段而失去价值，
    且它是 `booked` 阶段唯一还能提供新信息的来源。

    返回顺序固定（机→酒→景→攻略），保证跨运行可复现；实际执行顺序由
    图引擎的并行调度决定，不依赖此顺序。
    """
    covered = locked_nodes(locked_items)
    return [t for t in _base_tasks() if t.node not in covered]
