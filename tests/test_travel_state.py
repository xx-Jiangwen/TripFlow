"""旅行状态模型测试（Phase 1）。

重点验证三件事，它们对应 Phase 1 的三条验收标准：
1. 能区分已预订与待选择；
2. 后续修改不覆盖已锁定字段（除非用户明确要求）；
3. 缺少关键信息能被识别为追问需求。
"""

import pytest

from src.state import (
    FieldStatus,
    FieldValue,
    MissingInfo,
    TravelStage,
    TravelState,
    add_lock,
    apply_updates,
    should_accept,
)
from src.state.travel_state import LockedItem


# --- 字段状态 ---

def test_new_state_fields_are_unset():
    s = TravelState()
    assert not s.dest.is_set()
    assert s.dest.status is FieldStatus.UNKNOWN
    assert s.get("dest") is None
    assert s.get("dest", "默认") == "默认"


def test_booked_status_is_locked_by_default():
    assert FieldStatus.BOOKED.is_locked
    assert not FieldStatus.USER_PROVIDED.is_locked
    assert not FieldStatus.INFERRED.is_locked


def test_certain_statuses():
    assert FieldStatus.BOOKED.is_certain
    assert FieldStatus.USER_CONFIRMED.is_certain
    assert not FieldStatus.INFERRED.is_certain
    assert not FieldStatus.UNKNOWN.is_certain


def test_explicit_lock_overrides_status():
    fv = FieldValue(value="x", status=FieldStatus.INFERRED, locked=True)
    assert fv.is_locked


# --- should_accept 规则 ---

def test_accept_when_empty():
    ok, _ = should_accept(FieldValue(), "东京", FieldStatus.INFERRED)
    assert ok


def test_reject_none_value():
    ok, reason = should_accept(FieldValue(value="东京"), None, FieldStatus.USER_PROVIDED)
    assert not ok
    assert "空" in reason


def test_locked_field_rejects_update():
    cur = FieldValue(value="东京", status=FieldStatus.BOOKED, locked=True)
    ok, reason = should_accept(cur, "大阪", FieldStatus.USER_PROVIDED)
    assert not ok
    assert "锁定" in reason


def test_locked_field_accepts_explicit_change():
    cur = FieldValue(value="东京", status=FieldStatus.BOOKED, locked=True)
    ok, _ = should_accept(cur, "大阪", FieldStatus.USER_PROVIDED, explicit=True)
    assert ok


def test_lower_confidence_does_not_override():
    """推断值不能覆盖用户提供值——这是防止模型猜测污染事实的核心。"""
    cur = FieldValue(value=4, status=FieldStatus.USER_PROVIDED)
    ok, reason = should_accept(cur, 5, FieldStatus.INFERRED)
    assert not ok
    assert "置信度" in reason


def test_higher_confidence_overrides():
    cur = FieldValue(value=4, status=FieldStatus.INFERRED)
    ok, _ = should_accept(cur, 5, FieldStatus.USER_CONFIRMED)
    assert ok


def test_same_confidence_new_value_wins():
    """用户改主意：同置信度下新值胜出。"""
    cur = FieldValue(value=4, status=FieldStatus.USER_PROVIDED)
    ok, _ = should_accept(cur, 6, FieldStatus.USER_PROVIDED)
    assert ok


def test_explicit_change_bypasses_confidence_guard():
    cur = FieldValue(value=4, status=FieldStatus.USER_CONFIRMED)
    ok, _ = should_accept(cur, 5, FieldStatus.INFERRED, explicit=True)
    assert ok


# --- apply_updates ---

def test_apply_updates_writes_values_and_metadata():
    s = TravelState()
    out = apply_updates(s, {"dest": "成都", "days": 4}, source="用户第1轮")
    assert out.applied == {"dest": "成都", "days": "4"}
    assert s.dest.value == "成都"
    assert s.dest.status is FieldStatus.USER_PROVIDED
    assert s.dest.source == "用户第1轮"
    assert s.dest.updated_turn == 1


def test_apply_updates_ignores_unknown_keys():
    s = TravelState()
    out = apply_updates(s, {"dest": "成都", "nonsense": 1})
    assert "nonsense" not in out.applied


def test_apply_updates_increments_turn():
    s = TravelState()
    apply_updates(s, {"dest": "成都"})
    apply_updates(s, {"days": 4})
    assert s.turn == 2
    assert s.days.updated_turn == 2


def test_apply_updates_preserves_unmentioned_fields():
    """多轮补全：未提及的字段必须保留，不能被新一轮清空。"""
    s = TravelState()
    apply_updates(s, {"dest": "成都", "days": 4, "budget_cny": 6000})
    apply_updates(s, {"dest": "成都", "interests": ["美食"]})
    assert s.days.value == 4
    assert s.budget_cny.value == 6000


def test_locked_field_survives_subsequent_turn():
    """Phase 1 核心验收：已锁定字段不被后续轮次覆盖。"""
    s = TravelState()
    apply_updates(s, {"dest": "东京", "days": 3}, source="用户")
    s.dest.status = FieldStatus.BOOKED
    s.dest.locked = True

    out = apply_updates(s, {"dest": "大阪"}, status=FieldStatus.INFERRED, source="llm推断")
    assert "dest" in out.rejected
    assert s.dest.value == "东京"


def test_explicit_user_change_overrides_lock():
    s = TravelState()
    apply_updates(s, {"dest": "东京"})
    s.dest.status = FieldStatus.BOOKED
    s.dest.locked = True

    out = apply_updates(s, {"dest": "大阪"}, explicit_fields={"dest"})
    assert out.applied["dest"] == "大阪"
    assert s.dest.value == "大阪"


def test_rejection_records_reason():
    s = TravelState()
    apply_updates(s, {"dest": "东京"})
    s.dest.status = FieldStatus.BOOKED
    out = apply_updates(s, {"dest": "大阪"})
    assert "锁定" in out.rejected["dest"]


def test_outcome_changed_flag():
    s = TravelState()
    assert apply_updates(s, {"dest": "成都"}).changed
    s.dest.status = FieldStatus.BOOKED
    assert not apply_updates(s, {"dest": "大阪"}).changed


# --- 锁定项 ---

def test_add_lock_records_item():
    s = TravelState()
    add_lock(s, "hotel", "新宿酒店", detail={"nights": 3})
    assert len(s.locked_items) == 1
    assert s.locked_items[0].kind == "hotel"
    assert s.locked_items[0].detail["nights"] == 3


def test_add_lock_deduplicates():
    s = TravelState()
    add_lock(s, "hotel", "新宿酒店")
    add_lock(s, "hotel", "新宿酒店")
    assert len(s.locked_items) == 1


def test_add_lock_merges_detail_on_duplicate():
    s = TravelState()
    add_lock(s, "hotel", "新宿酒店", detail={"nights": 2})
    add_lock(s, "hotel", "新宿酒店", detail={"room": "双床"})
    assert s.locked_items[0].detail == {"nights": 2, "room": "双床"}


def test_locks_for_filters_by_kind():
    s = TravelState()
    add_lock(s, "hotel", "A")
    add_lock(s, "flight", "B")
    add_lock(s, "hotel", "C")
    assert [li.name for li in s.locks_for("hotel")] == ["A", "C"]


def test_date_lock_marks_start_date_booked():
    s = TravelState()
    apply_updates(s, {"start_date": "2026-11-03"})
    add_lock(s, "date", "2026-11-03")
    assert s.start_date.status is FieldStatus.BOOKED
    assert s.start_date.is_locked


def test_distinguishes_booked_from_candidate():
    """能区分已预订和待选择——Phase 1 第一条验收标准。"""
    s = TravelState()
    apply_updates(s, {"dest": "东京"}, status=FieldStatus.TOOL_CANDIDATE)
    assert not s.dest.is_locked
    add_lock(s, "hotel", "新宿酒店")
    assert len(s.locks_for("hotel")) == 1
    assert s.locks_for("flight") == []


# --- 缺失信息与追问 ---

def test_has_blocking_missing():
    s = TravelState(missing=[MissingInfo(field="days", question="玩几天？", blocking=True)])
    assert s.has_blocking_missing


def test_non_blocking_missing_does_not_block():
    s = TravelState(missing=[MissingInfo(field="interests", question="偏好？", blocking=False)])
    assert not s.has_blocking_missing


def test_no_missing_is_not_blocking():
    assert not TravelState().has_blocking_missing


# --- 与旧模型兼容 ---

def test_to_parsed_maps_fields():
    s = TravelState()
    apply_updates(s, {"dest": "成都", "days": 4, "budget_cny": 6000, "interests": ["美食"]})
    p = s.to_parsed()
    assert p.dest == "成都"
    assert p.days == 4
    assert p.budget_cny == 6000
    assert p.interests == ["美食"]


def test_to_parsed_uses_safe_defaults_for_missing():
    """未设置的字段必须回落到旧模型默认值，否则 days=None 会让下游崩掉。"""
    p = TravelState().to_parsed()
    assert p.days == 1
    assert p.members == ["成人"]
    assert p.dest == ""


def test_to_parsed_includes_locked_items_as_constraints():
    s = TravelState()
    apply_updates(s, {"dest": "东京", "days": 3})
    add_lock(s, "hotel", "新宿酒店")
    p = s.to_parsed()
    assert "新宿酒店" in p.constraints


def test_to_parsed_never_emits_none_days():
    """days 是必填 int，任何情况下都不能变成 None。"""
    s = TravelState(days=FieldValue(value=None, status=FieldStatus.UNKNOWN))
    assert isinstance(s.to_parsed().days, int)


# --- 序列化 ---

def test_state_round_trips_through_json():
    s = TravelState()
    apply_updates(s, {"dest": "成都", "origin": "杭州", "days": 4})
    add_lock(s, "hotel", "某酒店")
    restored = TravelState.model_validate_json(s.model_dump_json())
    assert restored.dest.value == "成都"
    assert restored.origin.value == "杭州"
    assert restored.locked_items[0].name == "某酒店"


def test_legacy_state_without_origin_still_loads():
    restored = TravelState.model_validate({
        "dest": {"value": "成都", "status": "user_provided"},
        "days": {"value": 4, "status": "user_provided"},
    })
    assert restored.dest.value == "成都"
    assert not restored.origin.is_set()


def test_to_parsed_preserves_origin_for_transport():
    s = TravelState()
    apply_updates(s, {"dest": "成都", "origin": "杭州", "days": 4})
    assert s.to_parsed().origin == "杭州"


def test_field_accessor_rejects_non_tracked():
    with pytest.raises(KeyError):
        TravelState().field("locked_items")
