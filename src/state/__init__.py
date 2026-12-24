"""旅行状态模型与字段级更新、锁定能力。"""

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
    "apply_updates",
    "should_accept",
]
