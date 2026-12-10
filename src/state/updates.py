"""字段级状态更新 —— 多轮累积与锁定保护。

这是 Phase 1 验收标准"后续用户修改不会覆盖已锁定字段，除非用户明确要求改动"
的实现处。现有 `accumulated_params` 是 `{**new, **old}` 的浅合并，无任何保护：
新一轮的推断值可以静默盖掉用户上一轮确认的预订。

更新规则（按优先级）：

1. 已锁定字段默认拒绝覆盖，但**用户明确表达修改意图时允许**（``explicit=True``）。
2. 高置信度状态不被低置信度状态覆盖（已确认不会被推断值顶掉）。
3. 同置信度下新值胜出（用户改主意）。
4. 每次更新都记录来源与轮次，供诊断"这个值怎么来的"。
"""

from dataclasses import dataclass, field

from src.state.travel_state import FieldValue, FieldStatus, TravelState

# 置信度排序：数值越大越可信
_ORDER: dict[FieldStatus, int] = {
    FieldStatus.UNKNOWN: 0,
    FieldStatus.INFERRED: 1,
    FieldStatus.USER_PROVIDED: 2,
    FieldStatus.TOOL_CANDIDATE: 3,
    FieldStatus.USER_CONFIRMED: 4,
    FieldStatus.BOOKED: 5,
}

TRACKED_FIELDS = (
    "dest", "origin", "days", "budget_cny", "start_date", "members", "interests",
)


@dataclass
class UpdateOutcome:
    """一次更新的结果，用于解释与测试。"""

    applied: dict[str, str] = field(default_factory=dict)     # 字段 → 新值摘要
    rejected: dict[str, str] = field(default_factory=dict)    # 字段 → 拒绝原因

    @property
    def changed(self) -> bool:
        return bool(self.applied)


def _confidence(status: FieldStatus) -> int:
    return _ORDER.get(status, 0)


def should_accept(
    current: FieldValue,
    incoming_value,
    incoming_status: FieldStatus,
    *,
    explicit: bool = False,
) -> tuple[bool, str]:
    """判断是否接受一次字段更新。

    Args:
        current: 当前字段状态。
        incoming_value: 新值。
        incoming_status: 新值的置信度。
        explicit: 用户是否明确要求修改该字段（如"把预算改成8000"）。

    Returns:
        (是否接受, 原因)
    """
    if incoming_value is None:
        return False, "新值为空，不覆盖已有值"

    if not current.is_set():
        return True, "原字段为空，直接写入"

    # 锁定保护：除非用户明确要求，否则不覆盖
    if current.is_locked and not explicit:
        return False, f"字段已锁定（{current.status.value}），未收到明确修改意图"

    # 置信度保护：低置信度不覆盖高置信度
    if _confidence(incoming_status) < _confidence(current.status) and not explicit:
        return False, (
            f"新值置信度较低（{incoming_status.value} < {current.status.value}），"
            f"需明确确认才能覆盖"
        )

    return True, "接受更新"

def apply_updates(
    state: TravelState,
    params: dict,
    *,
    status: FieldStatus = FieldStatus.USER_PROVIDED,
    source: str = "",
    turn: int | None = None,
    explicit_fields: set[str] | None = None,
) -> UpdateOutcome:
    """把一批参数合并进状态，带锁定与置信度保护。

    Args:
        state: 待更新的旅行状态（原地修改）。
        params: 形如 ``{"dest": "成都", "days": 4}`` 的参数包。
        status: 这批值的置信度。
        source: 值来源描述，写入每个受影响字段。
        turn: 轮次；缺省时自增。
        explicit_fields: 用户明确要求修改的字段集合。

    Returns:
        UpdateOutcome: 记录哪些被接受、哪些被拒绝及原因。
    """
    outcome = UpdateOutcome()
    explicit = explicit_fields or set()
    t = state.turn + 1 if turn is None else turn

    for name in TRACKED_FIELDS:
        if name not in params:
            continue
        value = params[name]
        current = getattr(state, name)

        accept, reason = should_accept(
            current, value, status, explicit=(name in explicit)
        )
        if not accept:
            outcome.rejected[name] = reason
            continue

        setattr(state, name, FieldValue(
            value=value,
            status=status,
            source=source,
            updated_turn=t,
            locked=current.locked,
        ))
        outcome.applied[name] = f"{value}"

    state.turn = t
    return outcome


def add_lock(
    state: TravelState,
    kind: str,
    name: str,
    *,
    detail: dict | None = None,
    flexible: bool = False,
    source: str = "",
) -> None:
    """登记一项已确认的预订，并把它对应的字段标记为 BOOKED。

    重复登记同一项不产生重复条目（按 kind+name 去重）。
    """
    from src.state.travel_state import LockedItem

    for existing in state.locked_items:
        if existing.kind == kind and existing.name == name:
            if detail:
                existing.detail.update(detail)
            return

    state.locked_items.append(LockedItem(
        kind=kind, name=name, detail=detail or {}, flexible=flexible
    ))

    # 机酒预订意味着对应日期/地点已锁定；booking 类预订不直接锁定核心字段，
    # 因为"已订酒店"约束的是路线，不是目的地或天数。
    if kind == "date" and state.get("start_date"):
        state.start_date.status = FieldStatus.BOOKED
        state.start_date.locked = True
