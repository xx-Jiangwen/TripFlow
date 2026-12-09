"""来源核验（Agent 4 工作项 ①）。

路线文档要求：
> 把无法确定的事项标记为未知/需核实，避免用推断伪装实时事实。

改造前的缺陷是**只检查来源格式、从不核对证据**：`source="search:osm"` 只要
拼写合法就算通过，哪怕根本没有任何检索结果。实测成都场景：三个搜索分支
全部 `EMPTY(0)`，行程却有 9 项标注 `search:*`——来源是编的，而校验器判它
"通过"。这比缺来源更危险，因为用户看到"来源：search"会以为是查证过的事实。

这里同时守住两个反向要求：
- **推断不该被判死**：`llm:*` 是合法的，只是必须标为"未核实"；
- **不核验 ≠ 核验失败**：没有检索上下文时（如只校验一份已存行程），
  不能因为"拿不到证据"就判 FAIL。
"""

import pytest

from src.models import DayPlan, Itinerary, PlanItem, TaskOutcome, TaskReport
from src.validation import Severity, validate_itinerary


def _item(name="景点A", source="search:osm", lat=30.0, lng=104.0, type="poi"):
    return PlanItem(type=type, name=name, source=source, lat=lat, lng=lng)


def _itinerary(items=None):
    items = items if items is not None else [_item()]
    return Itinerary(
        title="测试行程", total_cost_estimate=0,
        days=[DayPlan(day_index=1, theme="主题", cost_estimate=0, items=items)],
    )


def _search(name="search_flights", status="ok", n=3):
    return TaskReport(name=name, status=TaskOutcome(status), n_results=n)


def _codes(report):
    return {i.code for i in report.issues}


# --- 不核验 ≠ 核验失败 ---

def test_no_retrieval_context_skips_provenance():
    """没有检索上下文时不判来源——否则每份已存行程都会被误判 FAIL。"""
    report = validate_itinerary(_itinerary(), expected_days=1)
    assert "unverified_provenance" not in _codes(report)
    assert report.passed


def test_provenance_check_runs_when_retrieval_given():
    report = validate_itinerary(_itinerary(), retrieval=[])
    assert "provenance" in report.checked


def test_provenance_check_omitted_when_retrieval_is_none():
    """``retrieval=None`` 时连检查项都不该进入 checked，否则报告声称
    "核验过来源"而实际没有——另一种形式的自证清白。"""
    report = validate_itinerary(_itinerary())
    assert "provenance" not in report.checked


# --- 假来源必须判 ERROR ---

def test_search_claim_without_evidence_is_error():
    """声称搜索来源，但没有任何结构化检索结果 → 假称事实依据。"""
    report = validate_itinerary(_itinerary(), retrieval=[
        _search("search_flights", "empty", 0),
        _search("search_hotels", "empty", 0),
    ])
    assert "unverified_provenance" in _codes(report)
    assert not report.passed, "假来源必须阻塞，不能只算提示"
    issue = next(i for i in report.issues if i.code == "unverified_provenance")
    assert issue.severity is Severity.ERROR
    assert issue.actual


def test_search_evidence_present_allows_search_claims():
    report = validate_itinerary(_itinerary(), retrieval=[
        _search("search_attractions", "ok", 3),
    ])
    assert "unverified_provenance" not in _codes(report)
    assert report.passed


# --- 证据源按**数据类别**判定，不按节点名（SEARCH_BRANCHES 重定义）---

def test_flights_and_hotels_are_not_search_evidence():
    """机酒检索命中**不再**替 ``search:*`` 作证。

    证据源已按数据类别重定义（``src/retrieval.SEARCH_EVIDENCE_KINDS``），
    只剩 ``attractions``。理由是新路线已不做机酒检索，而机酒结果本身描述的是
    "可订的机票酒店"，与行程里的景点条目不是同一类事实——拿它作证等于让
    一个正在退役的数据源继续为整份行程背书。

    这条断言同时是**回归哨兵**：若有人把 flights/hotels 加回证据集合，
    此处立刻失败。
    """
    report = validate_itinerary(_itinerary(), retrieval=[
        _search("search_flights", "ok", 3),
        _search("search_hotels", "ok", 5),
    ])
    assert "unverified_provenance" in _codes(report)


def test_evidence_set_is_defined_by_data_kind_not_node_name():
    """改任务清单不该牵连校验器：证据集合里装的是**类别**，不是节点名。

    这是审计 §3.1 指出的隐性成本——此前 ``SEARCH_BRANCHES`` 硬编码三个节点名，
    退役机酒检索就必须同步改校验器，两处漂移会产生静默错误。现在集合里只有
    数据类别，新增/退役节点都不需要动它。
    """
    from src.retrieval import SEARCH_EVIDENCE_KINDS, node_data_kind

    assert SEARCH_EVIDENCE_KINDS == frozenset({"attractions"})
    for kind in SEARCH_EVIDENCE_KINDS:
        assert not kind.startswith("search_"), (
            f"证据集合里出现了节点名 {kind!r}——它会随任务清单改名而失效"
        )
    assert node_data_kind("search_attractions") == "attractions"


def test_unregistered_branch_is_not_evidence_rather_than_unknown_kind():
    """图上的分支必须都登记数据类别；未登记**不**静默当作"非证据"。

    "未登记"（新分支忘了登记类别）与"已登记但类别不作证"是两件事。前者会让
    新分支既不报错也不作证，退役/新增过程中的回归因此不可见。
    """
    from src.retrieval import all_nodes, node_data_kind

    for node in all_nodes():
        assert node_data_kind(node) is not None, f"分支 {node} 未登记数据类别"


def test_timeout_is_not_evidence():
    """超时意味着数据源"没回答"，不是"回答了有内容"——不能当作有证据。"""
    report = validate_itinerary(_itinerary(), retrieval=[
        _search("search_flights", "timeout", 0),
    ])
    assert "unverified_provenance" in _codes(report)


def test_error_is_not_evidence():
    report = validate_itinerary(_itinerary(), retrieval=[
        _search("search_flights", "error", 0),
    ])
    assert "unverified_provenance" in _codes(report)


def test_ok_with_zero_results_is_not_evidence():
    """状态 ok 但 0 条结果同样不构成证据。"""
    report = validate_itinerary(_itinerary(), retrieval=[
        _search("search_flights", "ok", 0),
    ])
    assert "unverified_provenance" in _codes(report)


def test_rag_hits_do_not_count_as_search_evidence():
    """攻略正文不是实时事实，不能替 search:* 作证。

    这是刻意收紧的：若把 rag 算作证据，只要有一篇攻略命中，
    'search:osm' 就能"自证"，而那正是要防的伪造来源——
    成都场景恰好是攻略 5 条命中 + 结构化检索全空。
    """
    report = validate_itinerary(_itinerary(), retrieval=[
        _search("rag", "ok", 5),
    ])
    assert "unverified_provenance" in _codes(report)


def test_skipped_branches_are_not_evidence():
    """已预订阶段会跳过机酒检索；跳过不等于查到了。"""
    report = validate_itinerary(_itinerary(), retrieval=[
        _search("search_flights", "skipped", 0),
    ])
    assert "unverified_provenance" in _codes(report)


def test_false_source_count_reflects_every_offending_item():
    items = [
        _item("A", source="search:osm"),
        _item("B", source="search:mcp"),
        _item("C", source="llm:推理"),
    ]
    report = validate_itinerary(_itinerary(items), retrieval=[])
    issue = next(i for i in report.issues if i.code == "unverified_provenance")
    assert "2" in str(issue.actual), f"应指出 2 项假来源: {issue.actual}"


# --- 推断：标为未核实，但不判死 ---

def test_llm_inference_is_flagged_but_not_blocking():
    """推断本身合理，禁止推断会让数据缺失时给不出任何结果。

    要防的是"把推断说成事实"，所以标 INFO 而不是 ERROR。
    """
    it = _itinerary([_item(source="llm:推理")])
    report = validate_itinerary(it, retrieval=[_search("search_flights", "ok", 3)])
    assert "unverified_claim" in _codes(report)
    issue = next(i for i in report.issues if i.code == "unverified_claim")
    assert issue.severity is Severity.INFO
    assert report.passed, "推断类标记不应阻塞返回"


def test_missing_coordinates_marks_item_unverified():
    """没有可核实坐标的内容，同样不能当作已确认事实。"""
    it = _itinerary([_item(source="rag:东京攻略.md", lat=None, lng=None)])
    report = validate_itinerary(it, retrieval=[_search("search_flights", "ok", 3)])
    assert "unverified_claim" in _codes(report)


def test_fully_verified_itinerary_has_no_provenance_issues():
    it = _itinerary([_item(source="search:osm")])
    report = validate_itinerary(it, retrieval=[_search("search_attractions", "ok", 3)])
    assert "unverified_provenance" not in _codes(report)
    assert "unverified_claim" not in _codes(report)


def test_confirmed_booking_with_coords_is_not_flagged():
    """已确认预订是事实，不该被当成"推断未核实"。"""
    it = _itinerary([_item("新宿酒店", source="confirmed:hotel", type="stay")])
    report = validate_itinerary(it, retrieval=[_search("search_flights", "ok", 3)])
    assert "unverified_claim" not in _codes(report)


# --- 端到端：真实的忽略场景 ---

@pytest.mark.asyncio
async def test_chengdu_scenario_flags_fabricated_search_sources():
    """成都场景：结构化检索全空但行程标注 search:*，必须被判为假来源。

    这是本工作项存在的原因。改造前该场景 ``validation_passed=True`` 且
    问题码为空——校验器把伪造的来源认证成了干净。
    """
    from evals.harness.runner import run_scenario
    from evals.harness.scenarios import SCENARIO_DIR, load_scenario

    r = await run_scenario(load_scenario(SCENARIO_DIR / "unbooked-chengdu-4d.yaml"))
    assert r.error is None, r.error
    # 前提：检索确实全空，行程却声称有搜索来源
    branch = {b["name"]: b["status"] for b in r.retrieval_branches}
    assert branch["search_flights"] == "empty"
    assert branch["search_hotels"] == "empty"
    assert branch["search_attractions"] == "empty"
    assert r.item_sources.get("search", 0) > 0, "前提失效：行程没有 search 来源"
    # 结论：流水线必须抓到，而不是认证为通过
    assert r.validation_passed is False
    assert "unverified_provenance" in r.validation_issue_codes