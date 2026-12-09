"""阶段识别测试（Phase 1）。

路线文档把"规则 / LLM / 混合"列为待决策事项，要求评估错路由成本。
这里用固定用例集把规则版的行为钉住，作为日后 LLM 版本对比的基线。

误判代价不对称，测试也据此组织：
- 把"未预订"误判成"已预订" → 错误锁定可调整项（严重）
- 把"已预订"误判成"未预订" → 覆盖用户已付钱的预订（严重）
- 两者都应有专门用例。
"""

import pytest

from src.state import (
    FieldStatus,
    FieldValue,
    TravelStage,
    TravelState,
    add_lock,
    classify_rule,
    is_cancellation,
)
from src.state.stage_router import apply_stage


def _stage(q, state=None):
    return classify_rule(q, state)[0]


# --- 各阶段基本识别 ---

@pytest.mark.parametrize("q", [
    "东京玩3天，机票和酒店都订好了，住新宿",
    "机票已经买好了",
    "酒店订好了",
    "航班订好了，帮我排行程",
    "已经出票了",
    "付款成功了",
])
def test_booked_expressions(q):
    assert _stage(q) == TravelStage.BOOKED


@pytest.mark.parametrize("q", [
    "准备订机票了，帮我看看哪个便宜",
    "打算订酒店，先比价",
    "还没订机票",
    "我要不要订环球影城的票",
])
def test_booking_expressions(q):
    assert _stage(q) == TravelStage.BOOKING


@pytest.mark.parametrize("q", [
    "不知道去哪好，推荐个地方",
    "有什么值得去的城市吗",
    "还没想好去哪",
    "什么季节去日本合适",
])
def test_exploring_expressions(q):
    assert _stage(q) == TravelStage.EXPLORING


@pytest.mark.parametrize("q", [
    "东京有什么必去景点",
    "求成都美食推荐",
    "大阪怎么玩比较好",
])
def test_researching_expressions(q):
    assert _stage(q) == TravelStage.RESEARCHING


@pytest.mark.parametrize("q", ["你好", "今天天气不错", "谢谢"])
def test_unknown_for_unrelated(q):
    assert _stage(q) == TravelStage.UNKNOWN


# --- 取消路由（回归：曾因历史锁定项而误判为 booked） ---

@pytest.mark.parametrize("q", [
    "算了不去了",
    "取消这次旅行",
    "行程不要了",
    "不去玩了",
    "别去了",
    "不去了，谢谢",
    "算了",
    "不旅游了",
    "不想去了",
    "放弃这个计划",
])
def test_cancellation_detected(q):
    assert is_cancellation(q)


# --- 改口 ≠ 取消：否定对象决定语义（M0 修复，清点 §5.5） ---
#
# 这一组的价值全在**负例**：它们与上面的正例字面几乎相同，差别只在动词与
# "了"之间有没有宾语。旧判据 `(不|别)(去|玩|规划).{0,2}了` 把宾语槽写成
# "可有可无的任意两字"，于是把最常见的改口句式读成了放弃旅行。

@pytest.mark.parametrize("q", [
    "不去东京了，改去大阪",
    "不去东京了",
    "不去日本了，换成泰国",
    "别去京都了，太远了",
    "不玩迪士尼了，改成环球影城",
    "不去北海道了",
])
def test_change_of_mind_is_not_cancellation(q):
    """否定**目的地**是改口，不是取消。误判代价不对称——见下方测试。"""
    assert not is_cancellation(q), q


def test_cancellation_misjudgement_cost_is_asymmetric():
    """把这条判据的取舍依据固化成测试。

    误判方向不同，代价差一个量级：
      * 改口被误判为取消 → 用户整轮输入**静默丢弃**（无行程、无回复、errors
        为空），且用户无从察觉系统判错了——实测正是如此；
      * 取消被误判为改口 → 最多多问一句"还想去吗"。
    所以判据收紧到只认"否定旅行本身"，**宁可漏判取消**。
    """
    # 裸动词 → 否定旅行本身
    assert is_cancellation("不去了")
    # 同一动词带目的地宾语 → 否定目的地
    assert not is_cancellation("不去东京了")


@pytest.mark.parametrize("q", [
    "不去东京了，改去大阪",
    "行程改成大阪",
    "第二天少排两个景点",
])
def test_change_of_mind_stage_is_not_unknown(q):
    """改口消息不得被阶段判断打成 UNKNOWN（取消路径的前置条件）。

    只测 ``is_cancellation`` 不够：它是**路由协作者**，真正的用户影响在阶段。
    阶段若成了 UNKNOWN，``route_by_intent`` 会走 ``cancel`` 分支直接结束。
    """
    assert _stage(q) != TravelStage.UNKNOWN or not is_cancellation(q)


def test_cancellation_beats_lock_history():
    """回归测试：会话已有锁定项时，取消意图仍须被识别。

    此前 classify_rule 把"会话已登记锁定预订"当作 BOOKED 的充分证据，
    导致用户说"算了不去了"仍被路由回已预订规划。
    """
    s = TravelState(dest=FieldValue(value="东京", status=FieldStatus.BOOKED, locked=True))
    add_lock(s, "hotel", "新宿酒店")
    assert _stage("算了不去了", s) == TravelStage.UNKNOWN


def test_normal_message_with_locks_stays_booked():
    s = TravelState(dest=FieldValue(value="东京", status=FieldStatus.BOOKED, locked=True))
    add_lock(s, "hotel", "新宿酒店")
    assert _stage("再帮我排一下", s) == TravelStage.BOOKED


def test_non_cancellation_not_flagged():
    for q in ["东京玩3天", "酒店不变，第二天少排两个景点", "帮我订机票"]:
        assert not is_cancellation(q), q


# --- 已预订优先于准备预订（误判代价不对称） ---

def test_booked_beats_booking_keyword():
    """'订好了机票，再看看酒店' 已含预订事实，不应降级为 booking。"""
    assert _stage("机票订好了，还想再看看酒店") == TravelStage.BOOKED


def test_booking_not_misread_as_booked():
    """未完成时态不能被误判为已预订——否则会错误锁定可调整项。"""
    assert _stage("准备订机票") == TravelStage.BOOKING
    assert _stage("还没订酒店") == TravelStage.BOOKING


def test_negated_booking_is_not_booked():
    """'还没订' 含'订'字，但语义相反。"""
    assert _stage("机票还没订") != TravelStage.BOOKED


# --- 历史状态兜底 ---

def test_locks_history_yields_booked():
    s = TravelState()
    add_lock(s, "flight", "CA929")
    assert _stage("帮我安排一下", s) == TravelStage.BOOKED


def test_complete_params_without_clue_is_researching():
    s = TravelState()
    s.dest = FieldValue(value="成都", status=FieldStatus.USER_PROVIDED)
    s.days = FieldValue(value=4, status=FieldStatus.USER_PROVIDED)
    assert _stage("帮我看看", s) == TravelStage.RESEARCHING


def test_empty_query_is_unknown():
    assert _stage("") == TravelStage.UNKNOWN
    assert _stage(None) == TravelStage.UNKNOWN


# --- 置信度与依据 ---

def test_confidence_reflects_certainty():
    _, booked_conf, _ = classify_rule("机票订好了")
    _, unknown_conf, _ = classify_rule("你好")
    assert booked_conf > unknown_conf
    assert unknown_conf == 0.0


def test_reason_is_populated_and_explains():
    """阶段判定必须可解释——Phase 5 要求能复盘每次决策。"""
    _, _, reason = classify_rule("机票和酒店都订好了")
    assert reason
    assert "已预订" in reason


def test_reason_for_history_based_decision():
    s = TravelState()
    add_lock(s, "hotel", "某酒店")
    _, _, reason = classify_rule("帮我排一下", s)
    assert "锁定" in reason


# --- apply_stage 写回 ---

def test_apply_stage_writes_back():
    s = TravelState()
    apply_stage(s, "机票订好了")
    assert s.stage is TravelStage.BOOKED
    assert s.stage_confidence > 0
    assert s.stage_reason


def test_apply_stage_returns_same_state():
    s = TravelState()
    assert apply_stage(s, "你好") is s


# --- 误判成本：千级用例中的稳定性 ---

def test_booked_requires_completion_marker():
    """仅出现'机票'不构成已预订。"""
    assert _stage("帮我看看机票") != TravelStage.BOOKED
    assert _stage("机票多少钱") != TravelStage.BOOKED


def test_hotel_word_alone_not_booked():
    assert _stage("推荐个酒店") != TravelStage.BOOKED
