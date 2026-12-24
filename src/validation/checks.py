"""确定性行程校验。

这里的每个检查都是纯函数式的、可离线运行的硬约束判定，不调用 LLM。
这样做的依据是：凡是能用代码算清楚的（预算、天数、坐标、时间、来源标记），
都不应该交给 Prompt 去"提醒"模型——模型没有算术保证，而代码有。

用法::

    from src.validation import validate_itinerary
    report = validate_itinerary(itinerary, expected_days=4, budget_cny=6000)
    if not report.passed:
        ...
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from src.validation.evidence import SEARCH_EVIDENCE_KINDS, is_search_evidence
from src.validation.issues import Severity, ValidationIssue, ValidationReport

if TYPE_CHECKING:  # 仅用于类型标注，避免与 src.models 形成循环导入
    from src.models import Itinerary

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_SOURCE_RE = re.compile(r"^(search|rag|llm|confirmed):.+$")

# 「机酒边界」条目：住宿与航空/长途客运。这些恰恰是新路线明令**不得虚构**
# 的对象（§2.1「不虚构航班、酒店或报价」），因此单列一组判据。
#
# 为什么不能按 ``type`` 一刀切：``transport`` 同时装着两类东西——
#   - "返程航班  src=llm:推理"        → 编造的机票，必须禁止
#   - "往返都江堰"（成都实测 fixture）→ 合法的近郊往返，不该被禁
# 两者 ``type`` 完全相同，按类型禁会误伤后者。所以判据落在**内容**上。
_BOOKING_ITEM_TYPES = ("stay",)
# 交通条目里属于"机酒"的关键词：**只有航空**。
#
# 判据是条目名里的**对象词**，而不是"路程远近"。这条界线直接引用路线 §2.1：
# 它禁的是"不虚构航班、酒店或报价"，只点名了航班与酒店；§2.2 紧接着**明确
# 允许**"跨城交通可以作为路线段及待核实事项呈现"。所以：
#   - 航空（"返程航班 CA929"）→ 用户读作"机票已订"，正是实测到的编造样本；
#   - 铁路/轮渡路线段（"新干线至京都""乘地铁前往羽田机场""往返都江堰"）
#     → 用户读作"打算这么走"，是行程编排本身。多城市行程的招牌能力就是
#     编排跨城顺序与交通段，把它们一并禁掉会删掉 MVP 的核心内容。
#
# 为什么不做成"距离超过 N km 就要求已确认"：行程里根本没有可靠的"这段
# 是否需要预订"信号，用阈值猜只会把近郊与跨城的边界画在错误的里程上。
#
# 已知灰区（刻意不判）：带票价的火车票、邮轮、跨城大巴。它们介于"路线段"
# 与"预订对象"之间，判错两个方向都会有害——误删是在无声地损坏用户的行程，
# 漏判只是让一条可疑条目留在行程里。**宁可漏判，不可误删**，因此这一层
# 只覆盖证据最硬的航空；更细的区分留给后续按"是否出现具体班次/票价"判断。
_FLIGHT_LIKE_RE = re.compile(r"(航班|班机|机票|飞机票|航空|flight|airline)")
# 判据只认航空；铁路/轮渡不在此列（见上）。以下提醒后来者：改动本行会直接
# 影响多城市场景的可用性，改前请先跑 ``japan-*`` 场景确认没有误删路线段。
# 已确认来源前缀。``confirmed:`` 表示"用户已订、系统照录"，是唯一被认可的
# 机酒依据——它对应 ``FieldStatus.BOOKED`` / 用户提供的预订事实。
_CONFIRMED_PREFIX = "confirmed:"


def unconfirmed_booking_kind(item) -> str | None:
    """判断条目是否为"未被用户确认的机酒"，返回所属类别（否则 None）。

    判据顺序有讲究：先看来源。**已确认来源的条目直接放行**，无论它叫什么、
    是什么类型——用户自己订的"中国国航 CA929"必须能出现在行程里，把它当
    编造等于把已确认的事实丢掉（这正是旧路线修过的
    ``locked_item_dropped`` 那类问题，方向反了）。
    """
    src = (item.source or "").strip()
    if src.startswith(_CONFIRMED_PREFIX):
        return None

    if item.type in _BOOKING_ITEM_TYPES:
        return "住宿"
    # 交通条目只有"像航班/长途客运"时才算机酒。市内地铁、近郊往返、步行
    # 接驳都属于行程本身的合理编排，不在此列。
    #
    # 判据是**条目名里的对象词**，不是"路程长短"：跨城自驾或行程内明确写出的
    # 长途大巴不属于"需要预订出票"的对象，因此不列关键词；而新干线、列车、
    # 轮渡这类有班次有票的对象无论远近都必须已确认。宁可留白也不要用距离
    # 阈值猜——行程里根本没有可靠的"这段交通是否需要预订"信号。
    if item.type == "transport" and _FLIGHT_LIKE_RE.search(item.name or ""):
        return "航空/长途交通"
    return None


def check_booking_boundary(
    itinerary: Itinerary,
    report: ValidationReport,
    *,
    locks: list[dict] | None = None,
) -> None:
    """未确认的机酒不得作为行程条目出现（新路线 §2.1）。

    存在理由：实测成都场景机酒三分支全部 ``EMPTY(0)``，行程里却有 3 条
    ``stay``（挂 ``search:mcp``）与 1 条 ``transport``「返程航班」
    （挂 ``llm:推理``）——**系统替用户安排了他并没有订的酒店和机票**。
    旧路线把这归为"数据覆盖缺口"，补 mock 数据即可；新路线下它是协议违反：
    不提供机酒搜索与预订，因此任何未被用户确认的机酒条目都是虚构。

    ``locks`` 的作用：用户已订的机酒必须以 ``confirmed:`` 来源、**按锁定项
    名称**出现。这里只校验"未确认的不能出现"；"已订的必须出现"由
    ``check_locked_items`` 负责，两者方向相反、不能互相替代。
    """
    report.checked.append("booking_boundary")
    n_by_kind: dict[str, int] = {}
    samples: list[str] = []
    for d in itinerary.days:
        for item in d.items:
            kind = unconfirmed_booking_kind(item)
            if kind:
                n_by_kind[kind] = n_by_kind.get(kind, 0) + 1
                if len(samples) < 3:
                    samples.append(f"「{item.name}」({item.source})")

    if n_by_kind:
        detail = "、".join(f"{k}×{n}" for k, n in sorted(n_by_kind.items()))
        report.issues.append(ValidationIssue(
            code="fabricated_booking",
            severity=Severity.ERROR,
            scope="itinerary",
            message=(
                f"{detail} 未获用户确认却出现在行程中——"
                f"系统不提供机酒搜索与预订，不得替用户安排未预订的机酒"
            ),
            expected="未确认的机酒保持未知；已订的用 source=confirmed: 标注",
            actual="; ".join(samples),
        ))


def strip_unconfirmed_booking_items(itinerary: Itinerary) -> list[str]:
    """从行程中移除未确认的机酒条目，返回被移除条目的描述。

    为什么在校验之外还要**改**行程：校验只能"发现问题"，而 planner 是模型，
    提示词写得再清楚也不保证遵守——它可能连续三轮都补出一家酒店（实测正是
    如此：成都场景三分支 EMPTY，模型仍编出 stay/transport）。若只报错，最终
    交给用户的仍是那份编造了机酒、状态却是 ``ok`` 的行程；修订轮数用尽后它
    照样会发出去。

    所以这里是**确定性兜底**：不依赖模型配合，直接保证"发出去的行程里没有
    未确认的机酒"。与提示词是互补而非二选一——提示词让模型一开始就不生成
    （省下修订轮数），本函数保证即使它生成了也不会到达用户。

    **同时重算金额**。这一点曾经想反过：起初认为"不改账目，让
    ``cost_day_inconsistent`` 如实报出"。但那份账目是**按已删除的编造条目
    算出来的**——实测模型给两条编造酒店各记 ¥1200，删掉条目后总价仍是
    ¥5400，等于把编造换个形式继续展示给用户：一份只有景点、却标价五千四的
    行程。真正要留证据的是"模型编造了机酒"，那已由 ``fabricated_booking``
    记在报告与 ``validation_history`` 里，不受此处影响。展示给用户的数字
    则必须与展示给他的条目自洽。
    """
    removed: list[str] = []
    for d in itinerary.days:
        kept = []
        for item in d.items:
            kind = unconfirmed_booking_kind(item)
            if kind:
                removed.append(f"第{d.day_index}天「{item.name}」({kind})")
            else:
                kept.append(item)
        if len(kept) != len(d.items):
            d.items = kept
            d.cost_estimate = sum(i.cost for i in kept)
    if removed:
        itinerary.total_cost_estimate = sum(d.cost_estimate for d in itinerary.days)
    return removed


def normalize_costs(itinerary: Itinerary) -> list[str]:
    """把逐日花费与总花费对齐到实际条目，返回被修正项的说明。

    为什么必须"改"而不只是"报"：``total_cost_estimate`` 在模型漏给时默认为
    ``0``，而 ``check_budget`` 只把它报成 **WARNING**（``cost_total_inconsistent``），
    于是行程照样 ``passed=True`` 发出去——**用户看到标题「总花费¥0」，下方却
    列着几千块的条目**。实测就出现过（东京 3 天：总额 0，明细 ¥540/¥6300/¥4300）。
    这不是"账目有点小出入"，而是把一份有价的行程标成免费，性质上更接近编造。

    保留 WARNING 而不是升级为 ERROR：数值不一致本身不是用户造成的，也不该
    因此触发修订轮数（那会挤占真正需要重排的预算）。真正兜底的是本函数——
    与 ``strip_unconfirmed_booking_items`` 同一思路：**校验只负责如实报告，
    确定性修正负责保证发出去的东西自洽**。

    ``check_budget`` 仍会在修正**之前**的报告里记下 ``cost_total_inconsistent``，
    证据不丢；此处只保证最终交付的数字是对的。
    """
    fixed: list[str] = []
    for d in itinerary.days:
        item_sum = sum(i.cost for i in d.items)
        if d.items and abs(item_sum - d.cost_estimate) > 1.0:
            fixed.append(f"第{d.day_index}天 ¥{d.cost_estimate:.0f}→¥{item_sum:.0f}")
            d.cost_estimate = item_sum
    day_sum = sum(d.cost_estimate for d in itinerary.days)
    if itinerary.days and abs(day_sum - itinerary.total_cost_estimate) > 1.0:
        fixed.append(f"总花费 ¥{itinerary.total_cost_estimate:.0f}→¥{day_sum:.0f}")
        itinerary.total_cost_estimate = day_sum
    return fixed


# 一天中真正可用来安排活动的时间窗（分钟），超出说明排得过满
DAY_START_MIN = 8 * 60
DAY_END_MIN = 22 * 60

# 相邻点位超过该距离视为路线不合理（公里）
MAX_HOP_KM = 80.0

# "search:*" 标记指向的**结构化检索证据**。判据（按数据类别，不按节点名）
# 与入选标准统一放在 ``src/retrieval.py`` 的 ``SEARCH_EVIDENCE_KINDS`` /
# ``is_search_evidence``：那是任务定义的所在地，把策略留在本文件会导致
# "改一次任务清单就要改一次校验器"。
#
# 这里保留一层**别名**而不是让调用方直接 import：`SEARCH_BRANCHES` 这个名字
# 被文档与测试引用，且它曾经是"哪些节点算证据"的完整答案。名字保留，语义
# 改为"能作证的数据类别"，避免外部引用静默指向一个已不存在的概念。
SEARCH_BRANCHES = SEARCH_EVIDENCE_KINDS


def _to_minutes(hhmm: str) -> int | None:
    m = _TIME_RE.match(hhmm or "")
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """两点球面距离（公里）。"""
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


# --- 单项检查 ---


def check_day_count(itinerary: Itinerary, expected_days: int | None, report: ValidationReport) -> None:
    report.checked.append("day_count")
    if expected_days is None:
        return
    actual = len(itinerary.days)
    if actual != expected_days:
        report.issues.append(ValidationIssue(
            code="day_count_mismatch",
            severity=Severity.ERROR,
            scope="itinerary",
            message=f"行程天数与用户要求不符：要求 {expected_days} 天，实际 {actual} 天",
            expected=expected_days,
            actual=actual,
        ))


def check_day_index_sequence(itinerary: Itinerary, report: ValidationReport) -> None:
    """day_index 应从 1 开始连续，且日期（若有）逐日递增。"""
    report.checked.append("day_index_sequence")
    expected = list(range(1, len(itinerary.days) + 1))
    actual = [d.day_index for d in itinerary.days]
    if actual != expected:
        report.issues.append(ValidationIssue(
            code="day_index_gap",
            severity=Severity.ERROR,
            scope="itinerary",
            message=f"day_index 不连续：期望 {expected}，实际 {actual}",
            expected=expected,
            actual=actual,
        ))

    dates: list[date] = []
    for d in itinerary.days:
        if not d.date:
            continue
        try:
            dates.append(datetime.strptime(d.date, "%Y-%m-%d").date())
        except ValueError:
            report.issues.append(ValidationIssue(
                code="invalid_date_format",
                severity=Severity.ERROR,
                scope=f"day:{d.day_index}",
                message=f"日期格式不是 YYYY-MM-DD：{d.date!r}",
                expected="YYYY-MM-DD",
                actual=d.date,
            ))
    for a, b in zip(dates, dates[1:]):
        if b != a + timedelta(days=1):
            report.issues.append(ValidationIssue(
                code="date_not_consecutive",
                severity=Severity.ERROR,
                scope="itinerary",
                message=f"日期不连续：{a} 之后是 {b}",
                expected=str(a + timedelta(days=1)),
                actual=str(b),
            ))
            break


def check_budget(itinerary: Itinerary, budget_cny: int | None, report: ValidationReport) -> None:
    report.checked.append("budget")

    # 账目自洽性与"是否给了预算"无关，因此这一段不受 budget_cny 约束。
    # 逐日之和应等于总额；不等说明账目自相矛盾
    day_sum = sum(d.cost_estimate for d in itinerary.days)
    if itinerary.days and abs(day_sum - itinerary.total_cost_estimate) > 1.0:
        report.issues.append(ValidationIssue(
            code="cost_total_inconsistent",
            severity=Severity.WARNING,
            scope="itinerary",
            message=f"逐日花费之和 ¥{day_sum:.0f} 与总花费 ¥{itinerary.total_cost_estimate:.0f} 不一致",
            expected=round(itinerary.total_cost_estimate),
            actual=round(day_sum),
        ))

    for d in itinerary.days:
        item_sum = sum(i.cost for i in d.items)
        if d.items and abs(item_sum - d.cost_estimate) > 1.0:
            report.issues.append(ValidationIssue(
                code="cost_day_inconsistent",
                severity=Severity.WARNING,
                scope=f"day:{d.day_index}",
                message=f"第{d.day_index}天条目花费之和 ¥{item_sum:.0f} 与当日花费 ¥{d.cost_estimate:.0f} 不一致",
                expected=round(d.cost_estimate),
                actual=round(item_sum),
            ))

    if not budget_cny:
        return

    if itinerary.total_cost_estimate > budget_cny:
        report.issues.append(ValidationIssue(
            code="budget_exceeded",
            severity=Severity.ERROR,
            scope="itinerary",
            message=f"总花费 ¥{itinerary.total_cost_estimate:.0f} 超出预算 ¥{budget_cny}",
            expected=budget_cny,
            actual=round(itinerary.total_cost_estimate),
        ))


# 锁定项的类型占位名 → 行程中该类型应出现的条目 type。
# lock_detect 在未能抽出具体名称时会用类型占位（如 "酒店"），此时校验
# 退化为"该类型是否存在"，而不是匹配一个并不存在的名字。
_KIND_PLACEHOLDERS: dict[str, str] = {
    "flight": "航班",
    "hotel": "酒店",
    "train": "火车票",
    "date": "日期",
}

_KIND_ITEM_TYPES: dict[str, set[str]] = {
    "flight": {"transport"},
    "hotel": {"stay"},
    "train": {"transport"},
}


def check_locked_items(itinerary: Itinerary, locks: list[dict] | None, report: ValidationReport) -> None:
    """已确认预订必须原样出现在行程里，不能被模型改写或丢弃。

    匹配策略分两级：
    1. 锁定项有具体名称 → 要求行程中出现该名称；
    2. 锁定项只有类型占位 → 要求行程中存在该类型的条目（如任一 stay）。
    """
    report.checked.append("locked_items")
    if not locks:
        return

    haystack = " ".join(
        f"{i.name} {i.type}" for d in itinerary.days for i in d.items
    )
    item_type_names = {i.type for d in itinerary.days for i in d.items}

    for lock in locks:
        kind = lock.get("kind", "")
        name = (lock.get("name") or "").strip()
        if not name:
            continue

        placeholder = _KIND_PLACEHOLDERS.get(kind)
        if placeholder and name == placeholder:
            # 类型级校验：行程中是否有该类型的任意条目
            expected_types = _KIND_ITEM_TYPES.get(kind)
            if expected_types and not (expected_types & item_type_names):
                report.issues.append(ValidationIssue(
                    code="locked_kind_missing",
                    severity=Severity.ERROR,
                    scope="itinerary",
                    message=f"已确认的「{name}」在行程中没有任何对应安排",
                    expected=f"包含 {'/'.join(sorted(expected_types))} 类条目",
                    actual="未找到",
                ))
            continue

        if name not in haystack:
            report.issues.append(ValidationIssue(
                code="locked_item_dropped",
                severity=Severity.ERROR,
                scope="itinerary",
                message=f"已确认的「{name}」未出现在行程中",
                expected=f"行程包含 {name}",
                actual="未找到",
            ))


def check_item_completeness(itinerary: Itinerary, report: ValidationReport) -> None:
    """必填字段：每天要有主题，每个条目要有名称和来源标记。"""
    report.checked.append("item_completeness")
    for d in itinerary.days:
        if not (d.theme or "").strip():
            report.issues.append(ValidationIssue(
                code="missing_day_theme",
                severity=Severity.WARNING,
                scope=f"day:{d.day_index}",
                message=f"第{d.day_index}天缺少主题",
            ))
        if not d.items:
            report.issues.append(ValidationIssue(
                code="empty_day",
                severity=Severity.WARNING,
                scope=f"day:{d.day_index}",
                message=f"第{d.day_index}天没有任何安排",
            ))
        for idx, item in enumerate(d.items):
            if not (item.name or "").strip():
                report.issues.append(ValidationIssue(
                    code="missing_item_name",
                    severity=Severity.ERROR,
                    scope=f"item:{d.day_index}:{idx}",
                    message=f"第{d.day_index}天第{idx + 1}项缺少名称",
                ))
            if not item.source:
                report.issues.append(ValidationIssue(
                    code="missing_source",
                    severity=Severity.ERROR,
                    scope=f"item:{d.day_index}:{idx}",
                    message=f"第{d.day_index}天「{item.name}」缺少来源标记",
                ))
            elif not _SOURCE_RE.match(item.source):
                report.issues.append(ValidationIssue(
                    code="invalid_source_format",
                    severity=Severity.WARNING,
                    scope=f"item:{d.day_index}:{idx}",
                    message=f"来源标记格式不规范：{item.source!r}",
                    expected="search:/rag:/llm:/confirmed: 前缀",
                    actual=item.source,
                ))


def check_provenance(
    itinerary: Itinerary,
    report: ValidationReport,
    *,
    retrieval: list | None = None,
) -> None:
    """核验来源标记与实际检索证据是否相符（Agent 4 工作项 ①）。

    存在的理由：``source`` 字段此前只被检查"格式对不对"，从不核对"是否真的
    有这份证据"。实测成都场景：三个搜索分支全部 `EMPTY(0)`，行程却有 9 项
    标注 `search:*`——**来源是编的，而校验器判它"通过"**。这比缺来源更危险，
    因为用户看到"来源：search"会以为是查证过的事实。

    两类判定：

    - ``unverified_provenance``（ERROR）：声称 ``search:*`` 却没有任何结构化
      检索结果。这是**假称有事实依据**，必须修订。
    - ``unverified_claim``（INFO）：``llm:*`` 推断、或缺少可核实的坐标。不是
      错误（推断本身合理），但必须让用户看得出"这是推断，未核实"，不能与
      工具查证的事实混为一谈。

    刻意不把 ``llm:*`` 判为 ERROR：路线文档要的是"区分事实与建议"，不是
    "禁止推断"。禁止推断会让系统在数据缺失时无法给出任何可用结果，反而
    更糟。真正要防的是**把推断说成事实**。
    """
    # ``retrieval is None`` 表示**不核验**（调用方没有检索上下文，例如只校验
    # 一份已存行程）。此前把 None 当成"没有任何检索证据"，于是每个 search:*
    # 条目都被判为假来源——不核验被静默升级成了核验失败，连
    # ``validate_itinerary(it, expected_days=1)`` 这种最普通的调用都会判 FAIL。
    # **不核验与核验失败是两件事**，必须分开。
    #
    # 也因此**不把这个检查记进 ``checked``**：那份清单回答的是"到底核验了
    # 哪些项"，为一次没发生的核验背书，等于另一种形式的自证清白。
    if retrieval is None:
        return
    report.checked.append("provenance")

    # 只认**结构化检索**的结果。判据（类别白名单 + 状态 ok + >0 条）集中在
    # ``src/retrieval.is_search_evidence``——"什么算证据"是策略，必须只有一个
    # 落点；此前它硬编码节点名写在这里，于是改任务清单就得改校验器。
    has_search_evidence = any(is_search_evidence(r) for r in retrieval)

    n_unverified = 0
    n_false_source = 0
    for d in itinerary.days:
        for idx, item in enumerate(d.items):
            src = item.source or ""
            kind = src.split(":", 1)[0]

            if kind == "search" and not has_search_evidence:
                n_false_source += 1
                continue

            # 推断类内容 → 标记未核实
            if kind == "llm":
                n_unverified += 1
                continue

            # 缺少可核实坐标 → 同样未核实。但**只对需要坐标的条目**：
            # 与 ``check_geo`` 保持同一口径（poi / stay）。航班、餐食本来
            # 就没有坐标，按"缺坐标"标记会把一条**已确认**的预订说成
            # "未核实"——那是把事实降级成推断，方向反了。
            if item.type in ("poi", "stay") and (item.lat is None or item.lng is None):
                n_unverified += 1

    if n_false_source:
        report.issues.append(ValidationIssue(
            code="unverified_provenance",
            severity=Severity.ERROR,
            scope="itinerary",
            message=(
                f"{n_false_source} 项标注为搜索来源，但没有任何结构化检索结果——"
                f"来源不可核实"
            ),
            expected="每一项 search:* 都能对应到非空检索结果",
            actual=f"{n_false_source} 项声称搜索来源，检索结果为空",
        ))

    if n_unverified:
        report.issues.append(ValidationIssue(
            code="unverified_claim",
            severity=Severity.INFO,
            scope="itinerary",
            message=(
                f"{n_unverified} 项为模型推断或缺少坐标，尚未核实——"
                f"不应作为已确认事实呈现"
            ),
            expected="推断类内容需明确标注",
            actual=f"{n_unverified} 项未核实",
        ))


def check_geo(itinerary: Itinerary, report: ValidationReport) -> None:
    """坐标完整性与相邻点位距离。"""
    report.checked.append("geo")
    for d in itinerary.days:
        pts: list[tuple[int, str, float, float]] = []
        for idx, item in enumerate(d.items):
            if item.type not in ("poi", "stay"):
                continue
            if item.lat is None or item.lng is None:
                report.issues.append(ValidationIssue(
                    code="missing_coordinates",
                    severity=Severity.WARNING,
                    scope=f"item:{d.day_index}:{idx}",
                    message=f"「{item.name}」缺少坐标，无法校验路线",
                ))
                continue
            pts.append((idx, item.name, item.lat, item.lng))

        for (_, n1, lat1, lng1), (_, n2, lat2, lng2) in zip(pts, pts[1:]):
            dist = haversine_km(lat1, lng1, lat2, lng2)
            if dist > MAX_HOP_KM:
                report.issues.append(ValidationIssue(
                    code="route_hop_too_far",
                    severity=Severity.WARNING,
                    scope=f"day:{d.day_index}",
                    message=f"第{d.day_index}天「{n1}」→「{n2}」相距 {dist:.0f} km，路线可能不合理",
                    expected=f"≤ {MAX_HOP_KM:.0f} km",
                    actual=round(dist),
                ))


def check_schedule(itinerary: Itinerary, report: ValidationReport) -> None:
    """时间格式、单调性、总时长是否超出可用时间窗。"""
    report.checked.append("schedule")
    for d in itinerary.days:
        timed: list[tuple[int, str, int]] = []
        for idx, item in enumerate(d.items):
            if not item.time:
                continue
            mins = _to_minutes(item.time)
            if mins is None:
                report.issues.append(ValidationIssue(
                    code="invalid_time_format",
                    severity=Severity.ERROR,
                    scope=f"item:{d.day_index}:{idx}",
                    message=f"时间格式不是 HH:MM：{item.time!r}",
                    expected="HH:MM",
                    actual=item.time,
                ))
                continue
            timed.append((mins, item.name, item.duration_min or 0))

        for (m1, n1, _), (m2, n2, _) in zip(timed, timed[1:]):
            if m2 < m1:
                report.issues.append(ValidationIssue(
                    code="time_not_monotonic",
                    severity=Severity.ERROR,
                    scope=f"day:{d.day_index}",
                    message=f"第{d.day_index}天时间倒流：「{n1}」之后是「{n2}」",
                    expected="时间递增",
                    actual="时间递减",
                ))
                break

        if timed:
            span = (timed[-1][0] + (timed[-1][2] or 0)) - timed[0][0]
            if span > (DAY_END_MIN - DAY_START_MIN):
                report.issues.append(ValidationIssue(
                    code="day_overloaded",
                    severity=Severity.WARNING,
                    scope=f"day:{d.day_index}",
                    message=f"第{d.day_index}天跨度 {span} 分钟，超过 {DAY_END_MIN - DAY_START_MIN} 分钟的可支配时间",
                    expected=DAY_END_MIN - DAY_START_MIN,
                    actual=span,
                ))


def check_status(itinerary: Itinerary, report: ValidationReport) -> None:
    """行程本身处于 error 状态时直接记为失败。"""
    report.checked.append("status")
    if itinerary.status == "error":
        report.issues.append(ValidationIssue(
            code="itinerary_status_error",
            severity=Severity.ERROR,
            scope="itinerary",
            message=f"行程生成失败：{itinerary.title}",
        ))


# --- 入口 ---


def validate_itinerary(
    itinerary: Itinerary | None,
    *,
    expected_days: int | None = None,
    budget_cny: int | None = None,
    locks: list[dict] | None = None,
    retrieval: list | None = None,
) -> ValidationReport:
    """对行程执行全部确定性检查。

    Args:
        itinerary: 待校验行程；None 视为生成失败。
        expected_days: 用户要求的天数。
        budget_cny: 预算上限（人民币元）。
        locks: 已确认/锁定的预订项，形如 ``[{"kind": "hotel", "name": "..."}]``。
        retrieval: 本次运行的检索任务报告（``TaskReport`` 列表），用于核验
            来源标记是否真有证据支撑。``None`` 表示不核验（如只校验已存行程
            的场景）——**不核验与核验失败是两件事**，不能混同。

    Returns:
        ValidationReport: 含全部 issue 与已执行检查项。
    """
    report = ValidationReport()

    if itinerary is None:
        report.checked.append("status")
        report.issues.append(ValidationIssue(
            code="itinerary_missing",
            severity=Severity.ERROR,
            scope="itinerary",
            message="没有生成任何行程",
        ))
        return report

    check_status(itinerary, report)

    # `status == "error"` 只由 orchestrator 在**生成本身失败**时写入
    # （`plan_node` 的异常兜底与 `parsed` 缺失两处），带的是一个空壳行程。
    # 此时不能再跑"内容层面"的检查：那些检查会拿空壳去比对预期，产出
    # `day_count_mismatch`（0 天 ≠ 3 天）这类**症状**。
    #
    # 症状的处置优先级（REASK）**高于**根因（`itinerary_status_error` → RETRIEVE），
    # 而它们要的字段在 REASK_FIELDS 里是 "days" —— 于是用户收到
    # "请告诉我出行天数"，可他明明说了"东京玩3天"。实测（东京玩3天）正是如此：
    # 生成失败被说成"你的需求缺天数"，把一次服务故障伪装成用户输入问题，
    # 既误导用户也挡掉了本该重试的路径。
    #
    # 只报根因、不报症状：没有内容可查，就如实说"没有内容"，而不是从"没内容"
    # 里推断出一堆"内容有问题"。
    if itinerary.status == "error":
        return report

    check_day_count(itinerary, expected_days, report)
    check_day_index_sequence(itinerary, report)
    check_budget(itinerary, budget_cny, report)
    check_locked_items(itinerary, locks, report)
    check_booking_boundary(itinerary, report, locks=locks)
    check_item_completeness(itinerary, report)
    check_geo(itinerary, report)
    check_schedule(itinerary, report)
    check_provenance(itinerary, report, retrieval=retrieval)
    return report
