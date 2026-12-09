"""校验问题的结构化表达。

设计的核心目的是让"哪里错了、期望什么、实际什么"成为数据，
而不是一段自然语言，这样修订环节和评估环节都能直接消费它。
"""

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class Severity(str, Enum):
    """问题严重度。

    ERROR 表示硬约束违反，必须修订或向用户澄清；
    WARNING 表示可疑但不必阻塞返回；
    INFO 表示供展示的提示（如"该价格为模型推断，未核实"）。
    """

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class ValidationIssue(BaseModel):
    """一条校验发现。"""

    code: str  # 稳定的机器可读标识，如 budget_exceeded
    severity: Severity
    scope: str  # itinerary / day:2 / item:2:3 —— 定位受影响范围
    message: str  # 给人看的一句话
    expected: Any = None
    actual: Any = None


class Remedy(str, Enum):
    """问题的处置方式（Agent 4 工作项 ②）。

    "所有失败都重跑一遍 planner"是错的：不同失败需要不同处置，用错方式
    不仅浪费调用，还会**掩盖问题**——比如参数缺失时反复重试规划，永远
    修不好，最后把失败说成"已达修订上限"。

    - ``REVISE``：planner 有能力自己修好（算错账、排太满、来源格式）。
    - ``REASK``：planner 修不了——缺的是用户的输入（天数、目的地、预算）。
      重试只会消耗轮数并伪装成"尽力了"。
    - ``RETRIEVE``：缺的是外部数据（搜不到、服务失败），该重试检索而非重排。
    """

    REVISE = "revise"
    REASK = "reask"
    RETRIEVE = "retrieve"


# 每个 issue code 的处置方式。新增 code 时必须在此登记——
# `classify_remedy` 对未登记 code 默认按 REVISE 处理并告警，
# 避免"新问题悄悄走了错误的处置路径"。
REMEDY_BY_CODE: dict[str, Remedy] = {
    # planner 能自己修：账目与预算
    "budget_exceeded": Remedy.REVISE,
    "cost_total_inconsistent": Remedy.REVISE,
    "cost_day_inconsistent": Remedy.REVISE,
    # 缺用户意图 → 重试 planner 无用，必须追问。
    # 天数/日期不符不是 planner"没算对"，而是它无从知道用户到底要几天、
    # 哪天出发。反复重写只会让模型猜一个不同的数字，然后再次不符。
    "day_count_mismatch": Remedy.REASK,
    "invalid_date_format": Remedy.REASK,
    "date_not_consecutive": Remedy.REASK,
    # planner 能自己修：结构与格式
    "day_index_gap": Remedy.REVISE,
    "missing_day_theme": Remedy.REVISE,
    "empty_day": Remedy.REVISE,
    "missing_item_name": Remedy.REVISE,
    "invalid_time_format": Remedy.REVISE,
    "time_not_monotonic": Remedy.REVISE,
    "day_overloaded": Remedy.REVISE,
    "missing_source": Remedy.REVISE,
    "invalid_source_format": Remedy.REVISE,
    # planner 能自己修：路线与坐标（可重排，但坐标本身缺失是数据问题）
    "route_hop_too_far": Remedy.REVISE,
    # 锁定项：planner 有能力遵守，且必须在本次生成内修正
    "locked_kind_missing": Remedy.REVISE,
    "locked_item_dropped": Remedy.REVISE,
    # 未确认的机酒条目：planner 能自己删掉（它本就不该写出来）。
    # 刻意**不是** RETRIEVE：重新检索机酒分支既违背新路线边界
    # （不做机酒搜索），也修不好——查到数据也仍然是"未预订的机酒"。
    "fabricated_booking": Remedy.REVISE,
    # 缺坐标 → 缺的是外部数据，重试检索而非重排
    "missing_coordinates": Remedy.RETRIEVE,
    # 来源不可核实 → 缺的是检索证据，重试检索而非重排
    "unverified_provenance": Remedy.RETRIEVE,
    # 推断类标记：仅提示，不需要动作（非 error，不参与分流）
    "unverified_claim": Remedy.REVISE,
    # 生成彻底失败 / 没有行程 —— 不是"改一改"能解决的
    "itinerary_status_error": Remedy.RETRIEVE,
    "itinerary_missing": Remedy.RETRIEVE,
}

# 需要向用户追问的字段。REASK 类问题只能靠用户补信息解决，
# 记录"该问什么"才能让追问落到具体字段而非笼统地"请补充信息"。
REASK_FIELDS: dict[str, tuple[str, ...]] = {
    "day_count_mismatch": ("days",),
    "invalid_date_format": ("start_date",),
    "date_not_consecutive": ("start_date",),
}


def classify_remedy(issue: ValidationIssue) -> Remedy:
    """判定单个问题的处置方式。

    未登记的 code 默认 ``REVISE``：与改造前的行为一致，不会因为漏登记
    而让问题失去处置。但**默认不是静默的**——调用方应关注
    ``report.unknown_codes()``，它会把未登记项暴露出来。
    """
    return REMEDY_BY_CODE.get(issue.code, Remedy.REVISE)


class ValidationReport(BaseModel):
    """一次校验的完整结果。"""

    issues: list[ValidationIssue] = Field(default_factory=list)
    checked: list[str] = Field(default_factory=list)  # 实际执行过的检查项 code

    @property
    def errors(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity is Severity.ERROR]

    @property
    def warnings(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity is Severity.WARNING]

    @property
    def infos(self) -> list[ValidationIssue]:
        """非阻塞提示（如"该内容为推断，未核实"）。"""
        return [i for i in self.issues if i.severity is Severity.INFO]

    @property
    def passed(self) -> bool:
        """是否存在硬约束违反。

        注意：INFO 与 WARNING **不影响**通过与否。若把"存在未核实推断"
        也算失败，系统在数据缺失时会陷入永远无法通过的修订循环——
        而正确行为恰恰是**带标注地返回部分结果**。
        """
        return not self.errors

    def by_code(self) -> dict[str, int]:
        """按 code 计数，便于指标聚合。"""
        counts: dict[str, int] = {}
        for issue in self.issues:
            counts[issue.code] = counts.get(issue.code, 0) + 1
        return counts

    def unknown_codes(self) -> set[str]:
        """未在 ``REMEDY_BY_CODE`` 登记处置方式的 code。

        用于暴露"新增了检查项但忘了登记处置"的疏漏——否则它会静默
        落到默认处置上，看起来一切正常。
        """
        return {i.code for i in self.issues if i.code not in REMEDY_BY_CODE}

    def remedies(self) -> dict[Remedy, list[ValidationIssue]]:
        """按处置方式归类全部 error（不含 warning/info）。

        只归类 error：warning 与 info 不阻塞通过，也就不需要处置动作，
        把它们混进来会让"该不该重试"的判断被无关项干扰。
        """
        grouped: dict[Remedy, list[ValidationIssue]] = {}
        for issue in self.errors:
            grouped.setdefault(classify_remedy(issue), []).append(issue)
        return grouped

    def dominant_remedy(self) -> Remedy | None:
        """决定整体走向的处置方式（``dominant_remedy(self)`` 的便捷写法）。"""
        return dominant_remedy(self)


# 整体走向的优先级：追问 > 重检索 > 修订。
# 同时存在"缺用户输入"与"planner 能修"的问题时必须先问用户——
# 否则会把重试轮数浪费在一个 planner 无法解决的阻塞上，
# 最后报"已达上限"，让用户以为系统尽力了。
_REMEDY_PRECEDENCE = (Remedy.REASK, Remedy.RETRIEVE, Remedy.REVISE)


def dominant_remedy(report: ValidationReport) -> Remedy | None:
    """由一份报告决定整体下一步该怎么做；无 error 时返回 ``None``。

    只看 error：warning / info 不阻塞通过，也就不需要动作。
    """
    errors = report.errors
    if not errors:
        return None
    kinds = {classify_remedy(i) for i in errors}
    for remedy in _REMEDY_PRECEDENCE:
        if remedy in kinds:
            return remedy
    return Remedy.REVISE


def useful_retrieval_nodes(retrieval: list | None, remedy: Remedy) -> list[str]:
    """重检索时值得重跑的分支名。

    只对 ``Remedy.RETRIEVE`` 有意义。两条筛选规则，都针对"重跑是否会得到
    不同结果"：

    - **只重跑本次失败的分支**（``timeout`` / ``error``）。跑成功的分支
      重跑一遍只会拿到同样的数据，是纯粹的浪费。
    - **不重跑 ``empty``**。这是本函数最容易写错的地方：``empty`` 与
      ``timeout`` 在"没有结果"上长得一样，但因果相反——前者是数据源回答
      "没有"，后者是数据源没回答。把 empty 当作可重试，会让每次运行都
      白白重跑一遍注定为空的检索。

    返回空列表是**合法且有意义的**结论：本次没有任何分支失败，说明问题
    不在"数据没拿到"，调用方应回退到修订（见 `route_after_validate`）。
    """
    if remedy is not Remedy.RETRIEVE or not retrieval:
        return []
    nodes: list[str] = []
    for r in retrieval:
        status = getattr(getattr(r, "status", None), "value", "")
        if status in ("timeout", "error"):
            name = getattr(r, "name", "")
            if name and name not in nodes:
                nodes.append(name)
    return nodes
