"""按失败类型分流（Agent 4 工作项 ②）。

核心要求来自路线文档：
> 根据失败类型选择修订、重检索或向用户追问，不对所有问题套用同一重试。

此前所有 ERROR 一律走 ``revise``。这会掩盖问题：缺用户输入时 planner 只能
猜，"猜"多少次都不会收敛，最后报"已达修订上限"，让用户以为系统尽力了。

这里的测试分三层：
1. 单个 issue code 的处置分类（纯数据，最容易回归）；
2. 由报告决定整体动作（含优先级与"无进展则停"）；
3. 路由函数对状态的反应（图会真的照它走，写成错的就直接烧调用）。
"""

import pytest

from src.validation import (
    REASK_FIELDS,
    REMEDY_BY_CODE,
    Remedy,
    Severity,
    ValidationIssue,
    ValidationReport,
    classify_remedy,
    dominant_remedy,
    useful_retrieval_nodes,
)


def _issue(code, severity=Severity.ERROR):
    return ValidationIssue(code=code, severity=severity, scope="itinerary", message=code)


def _report(*issues):
    return ValidationReport(issues=list(issues))


def _retrieval(name, status, n=0):
    """构造检索报告的最小替身（只需要 name/status/n_results）。"""
    from src.models import TaskOutcome, TaskReport

    return TaskReport(name=name, status=TaskOutcome(status), n_results=n)


# --- 1. 分类 ---

def test_structural_errors_are_revisable():
    """算错账、排太满这类问题 planner 有能力自己改好。"""
    for code in ("cost_total_inconsistent", "budget_exceeded",
                 "day_overloaded", "time_not_monotonic", "missing_source"):
        assert classify_remedy(_issue(code)) is Remedy.REVISE, code


def test_user_input_gaps_ask_instead_of_retry():
    """缺天数/日期时重试 planner 无意义，必须追问。"""
    assert classify_remedy(_issue("day_count_mismatch")) is Remedy.REASK
    assert classify_remedy(_issue("date_not_consecutive")) is Remedy.REASK


def test_reask_codes_name_the_field_to_ask_about():
    """追问必须落到具体字段，否则用户不知道答什么。"""
    assert REASK_FIELDS["day_count_mismatch"] == ("days",)
    assert REASK_FIELDS["invalid_date_format"] == ("start_date",)


def test_unverified_provenance_is_a_data_gap_not_a_rewrite():
    """来源无证据 = 缺数据，重跑检索而不是重排。"""
    assert classify_remedy(_issue("unverified_provenance")) is Remedy.RETRIEVE


def test_every_registered_code_maps_to_a_real_remedy():
    """登记表必须只含合法的 Remedy——拼错字符串会静默落到默认分支。"""
    for code, remedy in REMEDY_BY_CODE.items():
        assert isinstance(remedy, Remedy), code


def test_unknown_code_falls_back_to_revise_but_is_reported():
    """未登记 code 不失去处置，但必须能被发现（否则漏登记永远藏着）。"""
    report = _report(_issue("brand_new_check"))
    assert classify_remedy(report.issues[0]) is Remedy.REVISE
    assert report.unknown_codes() == {"brand_new_check"}


def test_known_codes_are_not_reported_as_unknown():
    assert _report(_issue("budget_exceeded")).unknown_codes() == set()


# --- 2. 整体动作 ---

def test_passing_report_has_no_action():
    assert dominant_remedy(_report()) is None
    assert _report().dominant_remedy() is None


def test_warnings_and_infos_do_not_drive_actions():
    """只有 warning/info 时不该触发任何重试——那会白烧模型调用。"""
    report = _report(
        _issue("day_overloaded", Severity.WARNING),
        _issue("unverified_claim", Severity.INFO),
    )
    assert report.passed
    assert dominant_remedy(report) is None


def test_reask_outranks_revise():
    """同时存在"缺用户输入"与"可修订"时，必须先问用户。

    否则 planner 会为一个它无法解决的阻塞反复重试，把轮数烧光。
    """
    report = _report(
        _issue("budget_exceeded"),        # REVISE
        _issue("day_count_mismatch"),     # REASK
    )
    assert dominant_remedy(report) is Remedy.REASK


def test_reask_outranks_retrieve():
    report = _report(
        _issue("unverified_provenance"),  # RETRIEVE
        _issue("day_count_mismatch"),     # REASK
    )
    assert dominant_remedy(report) is Remedy.REASK


def test_retrieve_outranks_revise():
    report = _report(
        _issue("cost_total_inconsistent"),  # REVISE
        _issue("unverified_provenance"),    # RETRIEVE
    )
    assert dominant_remedy(report) is Remedy.RETRIEVE


# --- 3. 重检索的分支选择 ---

def test_only_failed_branches_are_retried():
    """成功分支重跑只会拿到同样的数据，纯浪费。"""
    reps = [
        _retrieval("search_flights", "ok", 3),
        _retrieval("search_hotels", "timeout"),
    ]
    assert useful_retrieval_nodes(reps, Remedy.RETRIEVE) == ["search_hotels"]


def test_empty_is_not_retried():
    """``empty`` 不是失败：数据源已经明确回答"没有"。

    把 empty 当可重试是这里最容易犯的错——它俩在"没有结果"上长得一样，
    但因果相反。重跑注定还空，把一次没数据变成每轮都没数据。
    """
    reps = [
        _retrieval("search_flights", "empty"),
        _retrieval("search_attractions", "empty"),
    ]
    assert useful_retrieval_nodes(reps, Remedy.RETRIEVE) == []


def test_error_and_timeout_are_both_retried():
    reps = [
        _retrieval("search_flights", "error"),
        _retrieval("search_hotels", "timeout"),
    ]
    assert set(useful_retrieval_nodes(reps, Remedy.RETRIEVE)) == {
        "search_flights", "search_hotels"
    }


def test_retry_selection_is_empty_for_non_retrieve_remedies():
    """只有 RETRIEVE 才谈得上重检索；其它动作调它不该返回分支。"""
    reps = [_retrieval("search_flights", "error")]
    for remedy in (Remedy.REVISE, Remedy.REASK):
        assert useful_retrieval_nodes(reps, remedy) == []


def test_retry_selection_handles_missing_reports():
    assert useful_retrieval_nodes(None, Remedy.RETRIEVE) == []
    assert useful_retrieval_nodes([], Remedy.RETRIEVE) == []


def test_duplicate_node_reports_are_deduped():
    """重检索后同一分支会有多条报告，不能因此重复发起同一个请求。"""
    reps = [
        _retrieval("search_flights", "error"),
        _retrieval("search_flights", "timeout"),
    ]
    assert useful_retrieval_nodes(reps, Remedy.RETRIEVE) == ["search_flights"]


# --- 4. 路由（图会照此执行） ---

def _state(validation=None, revision_round=0, retrieval_reports=None, history=None):
    from src.state.trip_state import TripState

    return TripState(
        request_id="t", raw_query="q",
        validation=validation,
        revision_round=revision_round,
        retrieval_reports=retrieval_reports or [],
        validation_history=history or [],
    )


def test_route_passes_through_when_validation_passed():
    from src.orchestrator import route_after_validate

    assert route_after_validate(_state(_report())) == "done"


def test_route_asks_on_user_input_gap():
    from src.orchestrator import route_after_validate

    s = _state(_report(_issue("day_count_mismatch")))
    assert route_after_validate(s) == "ask"


def test_route_retrieves_when_a_branch_actually_failed():
    from src.orchestrator import route_after_validate

    s = _state(
        _report(_issue("unverified_provenance")),
        retrieval_reports=[_retrieval("search_flights", "timeout")],
    )
    assert route_after_validate(s) == "re_retrieve"


def test_route_stops_when_every_branch_answered():
    """全部 empty ⇒ 不是"没拿到"，是"确实没有"。

    此时重检索注定重复，**修订同样注定重复**：planner 面对的仍是同一批空
    数据，再写一遍只会得到另一个同样编造的来源标记。所以两条路都该停，
    而不是换成"改为修订"再烧一轮。
    """
    from src.orchestrator import route_after_validate

    s = _state(
        _report(_issue("unverified_provenance")),
        retrieval_reports=[
            _retrieval("search_flights", "empty"),
            _retrieval("search_hotels", "empty"),
        ],
    )
    assert route_after_validate(s) == "done"


def test_route_stops_at_cap_for_every_action():
    """追问与重检索同样消耗轮次预算，否则可以无限交替。"""
    from src.config_limits import MAX_REVISION_ROUNDS
    from src.orchestrator import route_after_validate

    assert route_after_validate(_state(
        _report(_issue("day_count_mismatch")),
        revision_round=MAX_REVISION_ROUNDS,
    )) == "done"
    assert route_after_validate(_state(
        _report(_issue("unverified_provenance")),
        revision_round=MAX_REVISION_ROUNDS,
        retrieval_reports=[_retrieval("search_flights", "timeout")],
    )) == "done"


def test_route_stops_when_no_progress():
    """问题码与上一轮相同 ⇒ 同样的输入重跑只会得到同样的结果。

    这里同时守着 INFO 混入的坑：``validation_history`` 的 ``codes`` 是全量
    计数（含 INFO/WARNING），若拿它比较，含有任一 INFO 时永远判不出"没变"，
    守卫形同虚设。
    """
    from src.orchestrator import route_after_validate

    s = _state(
        _report(_issue("budget_exceeded"), _issue("unverified_claim", Severity.INFO)),
        revision_round=1,
        history=[
            # 上一轮：同样是 budget_exceeded，且同样带着那条 INFO
            {"round": 0, "passed": False,
             "codes": {"budget_exceeded": 1, "unverified_claim": 1},
             "error_codes": ["budget_exceeded"]},
            {"round": 1, "passed": False,
             "codes": {"budget_exceeded": 1, "unverified_claim": 1},
             "error_codes": ["budget_exceeded"]},
        ],
    )
    assert route_after_validate(s) == "done"


def test_route_continues_when_problem_set_shrinks():
    """同类问题从 3 项降到 1 项算有进展，值得再试一轮。"""
    from src.orchestrator import route_after_validate

    s = _state(
        _report(_issue("budget_exceeded"), _issue("day_overloaded", Severity.WARNING)),
        revision_round=1,
        history=[
            {"round": 0, "passed": False,
             "codes": {"budget_exceeded": 3},
             "error_codes": ["budget_exceeded", "missing_source"]},
        ],
    )
    assert route_after_validate(s) == "revise"


def test_validation_history_records_error_codes_separately():
    """节点必须同时写 error_codes，否则"无进展"守卫拿不到可比的数据。"""
    import asyncio

    from src.models import DayPlan, Itinerary, PlanItem
    from src.orchestrator import validate_node

    # validate_node 会重新校验当前行程，所以要放一份**非空**行程；
    # 行程为 None 时报告的 error 是 itinerary_missing，跟这里要测的无关。
    it = Itinerary(
        title="t", total_cost_estimate=0,
        days=[DayPlan(day_index=1, theme="ok", cost_estimate=0, items=[
            PlanItem(type="poi", name="A", source="llm:guess", lat=1.0, lng=1.0),
        ])],
    )
    from src.state.trip_state import TripState

    s = TripState(
        request_id="t", raw_query="q", itinerary=it,
        validation=_report(),  # 占位，节点会重新计算
    )
    out = asyncio.run(validate_node(s))
    entry = out["validation_history"][0]
    # 这份行程只有 llm:* 推断 → 只有 INFO，没有 ERROR
    assert entry["error_codes"] == []
    assert "unverified_claim" in entry["codes"], (
        "全量计数应保留 INFO，供复盘看有哪些提示"
    )


def test_ask_node_produces_an_answerable_question():
    """追问要落到用户能直接回答的字段，而不是内部字段名。"""
    import asyncio

    from src.orchestrator import ask_node

    out = asyncio.run(ask_node(_state(_report(_issue("day_count_mismatch")))))
    reply = out["param_result"].reply
    assert "出行天数" in reply
    assert "days" not in reply, "不该把内部字段名暴露给用户"
    assert out["param_result"].complete is False
    assert out["recovery_action"] == "ask"


def test_ask_node_degrades_without_known_fields():
    """REASK 但没有登记字段时，也要给一句可用的追问，不能返回空串。"""
    import asyncio

    from src.orchestrator import ask_node

    out = asyncio.run(ask_node(_state(_report())))
    assert out["param_result"].reply.strip()

def test_route_does_not_ask_user_when_generation_failed():
    """生成彻底失败时，绝不能退化成"向用户追问"。

    回归（真实 UI 实测复现）：provider `Connection error` 让 `plan_node` 兜底写入
    空壳行程（`status="error"`，0 天）。修复前校验器继续跑 `check_day_count`，报出
    症状 `day_count_mismatch`；因 `_REMEDY_PRECEDENCE` 里 REASK 压过 RETRIEVE，
    路由走到 `ask`，用户看到的是——

        "这个行程还差一点信息才能定下来：请告诉我出行天数。"

    而用户输入正是"东京玩3天"。**一次服务故障被说成"你的需求缺天数"**。
    这条测试锁住"用户可见的结论"：失败就不该是 ask。
    """
    from src.models import Itinerary
    from src.orchestrator import route_after_validate
    from src.validation import validate_itinerary

    shell = Itinerary(title="生成失败", status="error")
    report = validate_itinerary(shell, expected_days=3, budget_cny=5000)
    s = _state(report, retrieval_reports=[_retrieval("search_flights", "error")])

    action = route_after_validate(s)
    assert action != "ask", "生成失败被误判为缺用户输入——会去追问用户已经说过的天数"
    assert action == "re_retrieve", f"应走重检索补数据，实际: {action}"
