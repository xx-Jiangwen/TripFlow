import pytest

from src.models import ParsedConstraint, PlanItem, DayPlan, Itinerary
from src.state.trip_state import TripState


def test_parsed_constraint_defaults():
    p = ParsedConstraint(dest="东京", days=5)
    assert p.dest == "东京"
    assert p.days == 5
    assert p.members == ["成人"]
    assert p.interests == []


def test_plan_item_requires_source():
    item = PlanItem(type="poi", name="浅草寺", source="rag:东京攻略.md")
    assert item.cost == 0
    assert item.type == "poi"


def test_itinerary_status_default():
    it = Itinerary(title="东京之旅")
    assert it.status == "ok"
    assert it.days == []


def test_trip_state_errors_default():
    state = TripState(request_id="r1", raw_query="test")
    assert state.errors == []

# ---------------------------------------------------------------------------
# 约束的代码级归一化
#
# 这三条（days 1–30 / members 枚举 / start_date 格式）此前**只写在提示词里**：
# `param_extract` 的 TRAVEL_PLAN_TOOL 描述、`parse_agent` 的 Schema 说明。
# 实测 `ParsedConstraint(dest="东京", days=99999, members=["外星人"])` 可以
# 毫无阻碍地构造出来——提示词是建议，模型可以不遵守。
#
# 归一化放在**模型自身**而不是各个构造点，是因为构造点有三个
# （parse_agent / param_extract_node / TravelState.to_parsed_constraint），
# 任何一处漏做就回到原状态。这与目的地判定那次"三条路走同一个约束"同源。
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "raw,expected",
    [
        (3, 3), (1, 1), (30, 30),
        (0, 1), (-5, 1),            # 下界
        (31, 30), (99999, 30),      # 上界：天数是 planner 的循环上界，不能放任
        ("5", 5),                    # 模型常把数字写成字符串
        (None, 1), ("abc", 1),       # 非数字退回 1，而不是当成"没说要紧"
    ],
)
def test_days_is_clamped_in_code(raw, expected):
    """**夹而不拒**：说"玩 60 天"时给一份上限内的行程，比整个失败合理。"""
    assert ParsedConstraint(dest="东京", days=raw).days == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        (["成人"], ["成人"]),
        (["老人", "儿童"], ["老人", "儿童"]),
        (["成人", "外星人", "儿童"], ["成人", "儿童"]),  # 脏值丢弃，好值保留
        (["外星人"], ["成人"]),   # 全被过滤时退回默认，否则下游 join 出空串
        ([], ["成人"]),
        (None, ["成人"]),
        ("成人", ["成人"]),       # 非列表
    ],
)
def test_members_are_filtered_to_enum(raw, expected):
    """成员构成会影响行程节奏，但一个脏值不该让整次规划失败。"""
    assert ParsedConstraint(dest="东京", days=3, members=raw).members == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("2026-11-05", "2026-11-05"),
        ("  2026-11-05  ", "2026-11-05"),   # 前后空白不算错
        ("2026/11/05", None),               # 常见但不合法
        ("2026-13-45", None),               # 形状对、日期不存在
        ("20261105", None),
        ("", None),
        (None, None),
        (20261105, None),                   # 非字符串
    ],
)
def test_start_date_must_be_iso_or_none(raw, expected):
    """格式错的日期必须置 `None`，不能留着。

    此前它会被**静默忽略**：`search_flights` 收了 `date` 参数却不用（mock
    数据按城市取），所以既查不到东西也不报错。而校验器只检查
    `itinerary.days[].date`，**不查 `parsed.start_date`**——这里是唯一把关点。
    置 `None` 让语义诚实："没有出发日期"是明确的，"有一个 2026/11/05 格式的
    日期"是假的。
    """
    assert ParsedConstraint(dest="东京", days=3, start_date=raw).start_date == expected


def test_normalization_applies_through_nested_construction():
    """归一化必须对**所有**构造路径生效，不能只对直接构造。

    `TravelState.to_parsed()` 是第二个构造点（多轮对话走这条）。校验器放在
    模型上而不是某个函数里，就是为了让它无法被绕过。
    """
    from src.state.travel_state import FieldStatus, FieldValue, TravelState

    state = TravelState(
        days=FieldValue(value=99999, status=FieldStatus.USER_PROVIDED),
        start_date=FieldValue(value="2026/11/05", status=FieldStatus.USER_PROVIDED),
        members=FieldValue(value=["成人", "外星人"], status=FieldStatus.USER_PROVIDED),
    )

    parsed = state.to_parsed()
    assert parsed.days == 30, "多轮路径绕过了 days 夹取"
    assert parsed.start_date is None, "多轮路径保留了非法日期"
    assert parsed.members == ["成人"], "多轮路径保留了非法成员"
