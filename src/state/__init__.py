"""旅行状态管理（Phase 1）。

把"扁平参数包"升级为"带阶段、置信度与锁定语义的状态"，
使系统能区分已预订与待选择，并在多轮修改中保护已锁定事项。
"""

from src.state.stage_router import apply_stage, classify_rule, is_cancellation
from src.state.travel_state import (
    FieldStatus,
    FieldValue,
    LockedItem,
    MissingInfo,
    TravelStage,
    TravelState,
)
from src.state.updates import UpdateOutcome, add_lock, apply_updates, should_accept

__all__ = [
    "FieldStatus",
    "FieldValue",
    "LockedItem",
    "MissingInfo",
    "TravelStage",
    "TravelState",
    "UpdateOutcome",
    "add_lock",
    "apply_stage",
    "apply_updates",
    "classify_rule",
    "is_cancellation",
    "should_accept",
]
