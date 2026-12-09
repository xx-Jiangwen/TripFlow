"""确定性校验器测试。

校验器是全部评估指标的基础：它算错，报告里每个数字都错。
因此这里既测"该报的问题要报"，也测"不该报的不能误报"。
"""

import pytest

from src.models import DayPlan, Itinerary, PlanItem
from src.validation import Severity, haversine_km, validate_itinerary


def _item(name="景点A", type="poi", **kw):
    base = dict(type=type, name=name, source="search:osm")
    base.update(kw)
    return PlanItem(**base)


def _itinerary(days=None, total=None, status="ok"):
    days = days or [DayPlan(day_index=1, theme="主题", cost_estimate=0, items=[_item()])]
    total = total if total is not None else sum(d.cost_estimate for d in days)
    return Itinerary(title="测试行程", total_cost_estimate=total, days=days, status=status)


def _codes(report):
    return {i.code for i in report.issues}


# --- 距离计算 ---

def test_haversine_known_distance():
    """东京站 → 大阪站 约 400km。"""
    d = haversine_km(35.6812, 139.7671, 34.7024, 135.4959)
    assert 380 < d < 420


def test_haversine_zero_for_same_point():
    assert haversine_km(30.0, 104.0, 30.0, 104.0) == pytest.approx(0.0)


# --- 天数 ---

def test_day_count_mismatch_is_error():
    it = _itinerary(days=[
        DayPlan(day_index=1, theme="a", items=[_item()]),
        DayPlan(day_index=2, theme="b", items=[_item()]),
    ])
    report = validate_itinerary(it, expected_days=3)
    assert "day_count_mismatch" in _codes(report)
    assert not report.passed


def test_day_count_match_passes():
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", items=[_item()])])
    assert validate_itinerary(it, expected_days=1).passed


def test_day_index_must_start_at_one_and_be_continuous():
    it = _itinerary(days=[
        DayPlan(day_index=2, theme="a", items=[_item()]),
        DayPlan(day_index=3, theme="b", items=[_item()]),
    ])
    assert "day_index_gap" in _codes(validate_itinerary(it))


def test_dates_must_be_consecutive():
    it = _itinerary(days=[
        DayPlan(day_index=1, theme="a", date="2026-11-03", items=[_item()]),
        DayPlan(day_index=2, theme="b", date="2026-11-05", items=[_item()]),
    ])
    assert "date_not_consecutive" in _codes(validate_itinerary(it))


def test_consecutive_dates_ok():
    it = _itinerary(days=[
        DayPlan(day_index=1, theme="a", date="2026-11-03", items=[_item()]),
        DayPlan(day_index=2, theme="b", date="2026-11-04", items=[_item()]),
    ])
    assert "date_not_consecutive" not in _codes(validate_itinerary(it))


# --- 预算 ---

def test_budget_exceeded_is_error():
    it = _itinerary(
        days=[DayPlan(day_index=1, theme="a", cost_estimate=5000, items=[_item(cost=5000)])],
    )
    report = validate_itinerary(it, budget_cny=3000)
    assert "budget_exceeded" in _codes(report)
    assert not report.passed


def test_budget_within_passes():
    it = _itinerary(
        days=[DayPlan(day_index=1, theme="a", cost_estimate=2000, items=[_item(cost=2000)])],
    )
    assert validate_itinerary(it, budget_cny=3000).passed


def test_budget_exactly_at_limit_passes():
    """恰好等于预算是合法的，不应报错。"""
    it = _itinerary(
        days=[DayPlan(day_index=1, theme="a", cost_estimate=3000, items=[_item(cost=3000)])],
    )
    assert validate_itinerary(it, budget_cny=3000).passed


def test_cost_total_inconsistency_is_warning_not_error():
    it = _itinerary(
        days=[DayPlan(day_index=1, theme="a", cost_estimate=100, items=[_item(cost=100)])],
        total=999,
    )
    report = validate_itinerary(it)
    assert "cost_total_inconsistent" in _codes(report)
    assert report.passed  # 记账不一致是警告，不阻塞


def test_consistent_costs_produce_no_cost_issues():
    it = _itinerary(days=[
        DayPlan(day_index=1, theme="a", cost_estimate=100,
                items=[_item(cost=60), _item("餐", type="meal", cost=40)]),
        DayPlan(day_index=2, theme="b", cost_estimate=50, items=[_item(cost=50)]),
    ])
    report = validate_itinerary(it)
    assert not any(c.startswith("cost_") for c in _codes(report)), _codes(report)


# --- 锁定项 ---

def test_locked_item_dropped_is_error():
    it = _itinerary()
    report = validate_itinerary(it, locks=[{"kind": "hotel", "name": "新宿酒店"}])
    assert "locked_item_dropped" in _codes(report)
    assert not report.passed


def test_locked_item_present_passes():
    it = _itinerary(days=[DayPlan(
        day_index=1, theme="a", items=[_item("新宿酒店", type="stay", source="confirmed:hotel")],
    )])
    report = validate_itinerary(it, locks=[{"kind": "hotel", "name": "新宿酒店"}])
    assert "locked_item_dropped" not in _codes(report)


def test_no_locks_means_no_lock_check_issues():
    assert "locked_item_dropped" not in _codes(validate_itinerary(_itinerary()))


# --- 必填字段 ---

def test_missing_source_is_error():
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", items=[_item(source="")])])
    assert "missing_source" in _codes(validate_itinerary(it))


def test_missing_item_name_is_error():
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", items=[_item(name="")])])
    assert "missing_item_name" in _codes(validate_itinerary(it))


def test_missing_day_theme_is_warning():
    it = _itinerary(days=[DayPlan(day_index=1, theme="", items=[_item()])])
    report = validate_itinerary(it)
    assert "missing_day_theme" in _codes(report)
    assert report.passed


def test_empty_day_is_warning():
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", items=[])])
    report = validate_itinerary(it)
    assert "empty_day" in _codes(report)
    assert report.passed


def test_valid_source_prefixes_accepted():
    for src in ("search:osm", "rag:成都.md", "llm:推理", "confirmed:flight"):
        it = _itinerary(days=[DayPlan(day_index=1, theme="a", items=[_item(source=src)])])
        assert "invalid_source_format" not in _codes(validate_itinerary(it)), src


def test_unknown_source_prefix_is_warning():
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", items=[_item(source="听说")])])
    report = validate_itinerary(it)
    assert "invalid_source_format" in _codes(report)
    assert report.passed


# --- 地理 ---

def test_far_hop_is_flagged():
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", items=[
        _item("东京站", lat=35.6812, lng=139.7671),
        _item("大阪城", lat=34.6873, lng=135.5262),
    ])])
    assert "route_hop_too_far" in _codes(validate_itinerary(it))


def test_near_hop_not_flagged():
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", items=[
        _item("浅草寺", lat=35.7148, lng=139.7967),
        _item("晴空塔", lat=35.7101, lng=139.8107),
    ])])
    assert "route_hop_too_far" not in _codes(validate_itinerary(it))


def test_missing_coordinates_is_warning():
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", items=[_item("某景点")])])
    report = validate_itinerary(it)
    assert "missing_coordinates" in _codes(report)
    assert report.passed


def test_transport_without_coords_not_flagged():
    """交通项不需要坐标，不应因此报警。"""
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", items=[
        _item("返程航班", type="transport"),
    ])])
    assert "missing_coordinates" not in _codes(validate_itinerary(it))


# --- 时间 ---

def test_time_not_monotonic_is_error():
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", items=[
        _item("A", time="14:00", duration_min=60),
        _item("B", time="09:00", duration_min=60),
    ])])
    assert "time_not_monotonic" in _codes(validate_itinerary(it))


def test_invalid_time_format_is_error():
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", items=[_item("A", time="25:99")])])
    assert "invalid_time_format" in _codes(validate_itinerary(it))


def test_monotonic_times_pass():
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", items=[
        _item("A", time="09:00", duration_min=60),
        _item("B", time="11:00", duration_min=60),
    ])])
    assert "time_not_monotonic" not in _codes(validate_itinerary(it))


def test_day_overloaded_is_warning():
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", items=[
        _item("A", time="08:00", duration_min=600),   # 08:00–18:00
        _item("B", time="19:30", duration_min=180),   # 到 22:30，跨度 870min > 840
    ])])
    report = validate_itinerary(it)
    assert "day_overloaded" in _codes(report)
    assert report.passed


def test_exactly_full_day_is_not_flagged():
    """跨度恰好等于可用窗口（840min）应视为合法，不误报。"""
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", items=[
        _item("A", time="08:00", duration_min=600),
        _item("B", time="19:00", duration_min=180),   # 到 22:00，跨度正好 840min
    ])])
    assert "day_overloaded" not in _codes(validate_itinerary(it))


# --- 空/失败状态 ---

def test_none_itinerary_is_error():
    report = validate_itinerary(None)
    assert "itinerary_missing" in _codes(report)
    assert not report.passed


def test_error_status_itinerary_fails():
    it = _itinerary(status="error")
    assert "itinerary_status_error" in _codes(validate_itinerary(it))


def test_partial_status_is_not_error():
    it = _itinerary(status="partial")
    assert "itinerary_status_error" not in _codes(validate_itinerary(it))


# --- 报告结构 ---

def test_report_records_checked_checks():
    report = validate_itinerary(_itinerary())
    for expected in ("day_count", "budget", "geo", "schedule", "item_completeness"):
        assert expected in report.checked


def test_error_and_warning_partition():
    it = _itinerary(days=[DayPlan(day_index=1, theme="", items=[_item(source="")])])
    report = validate_itinerary(it)
    assert all(i.severity is Severity.ERROR for i in report.errors)
    assert all(i.severity is Severity.WARNING for i in report.warnings)


def test_issues_carry_scope_and_expected_actual():
    """问题必须可定位、可解释——修订环节依赖这两个字段。"""
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", cost_estimate=9000,
                                  items=[_item(cost=9000)])])
    report = validate_itinerary(it, budget_cny=1000)
    issue = next(i for i in report.issues if i.code == "budget_exceeded")
    assert issue.scope == "itinerary"
    assert issue.expected == 1000
    assert issue.actual == 9000


def test_by_code_counts_duplicates():
    it = _itinerary(days=[
        DayPlan(day_index=1, theme="a", items=[_item("A", source="")]),
        DayPlan(day_index=2, theme="b", items=[_item("B", source="")]),
    ])
    counts = validate_itinerary(it).by_code()
    assert counts["missing_source"] == 2


# --- 机酒边界（新路线 §2.1：不虚构机酒） ---
#
# 这一组测试的要害**不在于"该报的报了"，而在于"不该报的没报"**。
# 判据若按 type 一刀切（禁掉全部 stay+transport），下面一半用例会失败——
# 而现实中那些被误杀的条目（往返都江堰、乘地铁去机场）恰恰是行程的正当内容。

def test_unbooked_hotel_is_fabrication():
    """无 confirmed: 来源的住宿条目 = 系统替用户安排了没订的酒店。"""
    it = _itinerary(days=[DayPlan(day_index=1, theme="a",
                                  items=[_item("浅草附近酒店", type="stay", source="search:mcp")])])
    report = validate_itinerary(it)
    assert "fabricated_booking" in _codes(report)
    assert report.by_code()["fabricated_booking"] == 1
    assert report.errors, "必须是 ERROR：它让用户误以为住宿已安排"


def test_confirmed_hotel_is_allowed():
    """已确认来源的住宿必须放行——用户自己订的酒店不得被当成编造删掉。

    这是判据顺序的护栏：先看来源、后看类型。若反过来先按类型判，已订酒店
    会被误杀，且失败方向与 ``locked_item_dropped`` 一致（把已确认的事实丢掉）。
    """
    it = _itinerary(days=[DayPlan(day_index=1, theme="a",
                                  items=[_item("东京湾希尔顿", type="stay", source="confirmed:hotel")])])
    assert "fabricated_booking" not in _codes(validate_itinerary(it))


def test_llm_sourced_flagged_flight_is_fabrication():
    """「返程航班 src=llm:推理」是实测到的编造样本。"""
    it = _itinerary(days=[DayPlan(day_index=1, theme="a",
                                  items=[_item("返程航班 CA929", type="transport", source="llm:推理")])])
    report = validate_itinerary(it)
    assert "fabricated_booking" in _codes(report)


@pytest.mark.parametrize("name,source", [
    ("乘地铁前往羽田机场", "rag:东京交通"),
    ("往返都江堰", "search:osm"),
    ("步行至浅草寺", "llm:推理"),
    ("市内公交至新宿", "search:osm"),
])
def test_intra_city_transport_is_not_fabrication(name, source):
    """市内/近郊交通是行程的正当内容，**不得**被机酒边界误伤。

    这些用例来自实测 fixture 的真实条目名：判据若匹配"机场"或泛化的"交通"，
    "乘地铁前往羽田机场"就会中招——而它只是一段地铁接驳，不是机票。
    """
    it = _itinerary(days=[DayPlan(day_index=1, theme="a",
                                  items=[_item(name, type="transport", source=source)])])
    assert "fabricated_booking" not in _codes(validate_itinerary(it))


@pytest.mark.parametrize("name", ["新干线至京都", "京都→大阪 列车", "伊斯坦布尔轮渡"])
def test_rail_and_ferry_route_segments_are_not_fabrication(name):
    """跨城铁路/轮渡是**路线段**，不是机酒——不得被删。

    依据路线 §2.2：「跨城交通可以作为路线段及待核实事项呈现」。多城市行程的
    招牌能力就是编排跨城顺序与交通段，把铁路一并禁掉等于删掉 MVP 的核心内容。

    这条与上面的 ``test_llm_sourced_flagged_flight_is_fabrication`` 是一对
    反向对照：同是 ``source=llm:推理`` 的 transport，差别只在**对象是不是
    航空**。判据若退化成"禁掉所有 llm 来源的 transport"，本用例立刻失败。
    """
    it = _itinerary(days=[DayPlan(day_index=1, theme="a",
                                  items=[_item(name, type="transport", source="llm:推理")])])
    assert "fabricated_booking" not in _codes(validate_itinerary(it))


def test_poi_and_meal_are_never_booking_items():
    """正向对照：边界只管机酒，不能蔓延到景点和餐饮。"""
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", items=[
        _item("浅草寺", type="poi", source="search:osm"),
        _item("一兰拉面", type="meal", source="rag:美食"),
    ])])
    assert "fabricated_booking" not in _codes(validate_itinerary(it))


def test_booking_boundary_check_is_recorded_even_when_clean():
    """未触发也要记进 ``checked``：否则"没报错"与"没检查"无法区分。"""
    assert "booking_boundary" in validate_itinerary(_itinerary()).checked


def test_booking_issue_names_the_offending_items():
    """问题描述必须点名条目——修订环节要靠它知道该删什么。"""
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", items=[
        _item("春熙路酒店", type="stay", source="search:mcp"),
        _item("返程航班", type="transport", source="llm:推理"),
    ])])
    issue = next(i for i in validate_itinerary(it).issues if i.code == "fabricated_booking")
    assert "春熙路酒店" in issue.actual
    assert "住宿×1" in issue.message and "航空/长途交通×1" in issue.message


# --- 机酒兜底移除 ---
#
# 校验只负责"说"，移除负责"做"。为什么两层都要：planner 是模型，提示词不保证
# 被遵守，实测它连续三轮都补出酒店；只报不删，用户拿到的仍是那份编造了机酒、
# 状态却是 ``ok`` 的行程。

def test_strip_removes_fabricated_items_and_recomputes_cost():
    """移除后金额必须重算。

    否则编造以另一种形式留在用户眼前：条目没了，总价里那 ¥2400 还在。
    这是首轮实测踩到的坑——两条各 ¥1200 的编造酒店被删，总价仍是 ¥5400。
    """
    from src.validation import strip_unconfirmed_booking_items
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", items=[
        _item("浅草寺", type="poi", source="search:osm", cost=100),
        _item("浅草附近酒店", type="stay", source="search:mcp", cost=1200),
        _item("返程航班", type="transport", source="llm:推理", cost=2000),
    ])])
    removed = strip_unconfirmed_booking_items(it)
    assert len(removed) == 2
    assert [i.name for i in it.days[0].items] == ["浅草寺"]
    assert it.days[0].cost_estimate == 100, "当日金额应随条目重算"
    assert it.total_cost_estimate == 100, "总金额应随条目重算"


def test_strip_keeps_confirmed_and_intra_city_items():
    """兜底不能变成"清空机酒"：已订的与市内交通必须留下。"""
    from src.validation import strip_unconfirmed_booking_items
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", items=[
        _item("东京湾希尔顿", type="stay", source="confirmed:hotel"),
        _item("往返都江堰", type="transport", source="search:osm"),
        _item("春熙路酒店", type="stay", source="llm:推理"),
    ])])
    strip_unconfirmed_booking_items(it)
    assert [i.name for i in it.days[0].items] == ["东京湾希尔顿", "往返都江堰"]


def test_strip_returns_empty_when_nothing_to_remove():
    """无变动时返回空列表——调用方据此判断"是否发生了移除"，不要误报。"""
    from src.validation import strip_unconfirmed_booking_items
    it = _itinerary()
    assert strip_unconfirmed_booking_items(it) == []


# --- 账目对齐（normalize_costs）---

def test_normalize_costs_fixes_missing_total():
    """模型漏给 total_cost_estimate 时必须兜底。

    默认值是 0，而 ``check_budget`` 只把不一致报成 WARNING，于是行程
    ``passed=True`` 照发：标题写「总花费¥0」，下面列着几千块的条目。
    实机踩到过（东京 3 天：总额 0，明细 ¥540/¥6300/¥4300）。
    """
    from src.validation import normalize_costs
    it = _itinerary(days=[
        DayPlan(day_index=1, theme="a", cost_estimate=800,
                items=[_item("A", cost=800)]),
        DayPlan(day_index=2, theme="b", cost_estimate=1600,
                items=[_item("B", cost=1600)]),
    ], total=0)
    fixed = normalize_costs(it)
    assert it.total_cost_estimate == 2400, "总花费应对齐到逐日之和"
    assert fixed, "发生修正时应返回说明"


def test_normalize_costs_aligns_day_to_items():
    """当日金额与条目之和不符时，以条目为准重算。"""
    from src.validation import normalize_costs
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", cost_estimate=999,
                                  items=[_item("A", cost=100)])], total=999)
    normalize_costs(it)
    assert it.days[0].cost_estimate == 100
    assert it.total_cost_estimate == 100


def test_normalize_costs_leaves_consistent_itinerary_alone():
    """已自洽的行程不得被改动——兜底不该顺手改写正确数据。"""
    from src.validation import normalize_costs
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", cost_estimate=100,
                                  items=[_item("A", cost=100)])], total=100)
    assert normalize_costs(it) == []
    assert it.total_cost_estimate == 100
    assert it.days[0].cost_estimate == 100


def test_normalize_costs_preserves_report_evidence():
    """修正要在校验**之后**发生：报告必须仍记下不一致这一事实。

    若先修再校验，``cost_total_inconsistent`` 永不触发，缺陷从观测里消失。
    """
    from src.validation import normalize_costs
    it = _itinerary(days=[DayPlan(day_index=1, theme="a", cost_estimate=800,
                                  items=[_item("A", cost=800)])], total=0)
    report = validate_itinerary(it)
    assert "cost_total_inconsistent" in _codes(report), "报告应如实记录不一致"
    normalize_costs(it)
    assert it.total_cost_estimate == 800


# ---------------------------------------------------------------------------
# 生成失败（status="error"）只报根因，不从空壳里推断"内容问题"
# ---------------------------------------------------------------------------

def test_error_itinerary_reports_only_root_cause():
    """空壳行程（生成失败）只报 `itinerary_status_error`。

    回归：修复前 `validate_itinerary` 会继续跑 `check_day_count`，而空壳是 0 天，
    于是额外产出 `day_count_mismatch`。该症状的处置优先级（REASK）**高于**根因
    （`itinerary_status_error` → RETRIEVE），用户因此收到
    "请告诉我出行天数"——可他明明说了"东京玩3天"。实测（东京玩3天）正是如此：
    一次 provider `Connection error` 被说成"你的需求缺天数"。
    """
    from src.models import Itinerary
    from src.validation import Remedy, dominant_remedy, validate_itinerary

    shell = Itinerary(title="生成失败", status="error")
    report = validate_itinerary(shell, expected_days=3, budget_cny=5000)

    codes = {i.code for i in report.issues}
    assert codes == {"itinerary_status_error"}, f"不应从空壳推出症状码，实际: {sorted(codes)}"
    assert not report.passed
    # 处置必须是"根因"的 RETRIEVE，而不是症状的 REASK
    assert dominant_remedy(report) is Remedy.RETRIEVE


def test_error_itinerary_does_not_ask_user_for_days():
    """生成失败不得退化成"向用户追问天数"。

    这条锁的是**用户可见的结论**：reason 里不能再出现 days 这个追问字段。
    """
    from src.models import Itinerary
    from src.validation import REASK_FIELDS, Remedy, classify_remedy, validate_itinerary

    shell = Itinerary(title="生成失败", status="error")
    report = validate_itinerary(shell, expected_days=3)
    for issue in report.errors:
        assert classify_remedy(issue) is not Remedy.REASK, (
            f"{issue.code} 被当成了缺用户输入，会问用户要 "
            f"{REASK_FIELDS.get(issue.code)}——但生成本身失败了"
        )


def test_partial_itinerary_still_gets_content_checks():
    """只有 error 短路；partial 仍要照常做内容检查。

    防止把短路条件写宽——`partial` 是有内容的部分结果，必须继续校验。
    """
    from src.models import Itinerary
    from src.validation import validate_itinerary

    pt = Itinerary(title="部分结果", status="partial")
    report = validate_itinerary(pt, expected_days=3)
    assert "day_count" in report.checked, "partial 行程必须继续做天数检查"
    assert any(i.code == "day_count_mismatch" for i in report.issues)
