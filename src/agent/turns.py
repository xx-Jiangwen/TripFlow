"""Process-local ownership for active agent turns.

The database fence remains the cross-process correctness boundary.  This
registry is the control plane for cancellation within the serving process.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Literal

from src.trips.errors import TripError

TurnCancelReason = Literal["superseded", "stopped", "paused", "disconnected"]


class TurnInProgress(TripError):
    code = "turn_in_progress"
    http_status = 409


class TaskAlreadySuspended(TripError):
    code = "task_already_suspended"
    http_status = 409


class TaskConflict(TripError):
    code = "task_conflict"
    http_status = 409


@dataclass
class ActiveTurn:
    key: str | None = None
    turn_index: int | None = None
    reason: TurnCancelReason | None = None
    task: asyncio.Task | None = None
    closed: asyncio.Event = field(default_factory=asyncio.Event)
    finished: bool = False
    origin_text: str | None = None
    resume_task_id: str | None = None
    resume_task_count: int = 0
    resume_task_max: int = 3
    planner_checkpoint: dict = field(default_factory=dict)

    def attach(self, task: asyncio.Task) -> None:
        """Attach the task that owns this turn's current phase."""
        self.task = task
        if self.reason is not None:
            task.cancel()

    def cancel(self, reason: TurnCancelReason) -> bool:
        """Record cancellation and synchronously signal the attached task."""
        if self.reason is None:
            self.reason = reason
        if self.task is not None and not self.task.done():
            self.task.cancel()
            return True
        return False


class TurnRegistry:
    """A process-local one-active-turn map keyed by conversation id."""

    def __init__(self) -> None:
        self._turns: dict[str, ActiveTurn] = {}

    def get(self, key: str) -> ActiveTurn | None:
        turn = self._turns.get(key)
        if turn is not None and turn.closed.is_set():
            self._turns.pop(key, None)
            return None
        return turn

    def open(self, key: str | None = None, *, replace: bool = False) -> ActiveTurn:
        if key is not None:
            existing = self.get(key)
            if existing is not None and not replace:
                raise TurnInProgress("该对话已有一轮正在执行")
        turn = ActiveTurn(key=key)
        if key is not None:
            self._turns[key] = turn
        return turn

    def rekey(self, turn: ActiveTurn, key: str) -> None:
        existing = self.get(key)
        if existing is not None and existing is not turn:
            raise TurnInProgress("该对话已有一轮正在执行")
        if turn.key is not None and self._turns.get(turn.key) is turn:
            self._turns.pop(turn.key, None)
        turn.key = key
        self._turns[key] = turn

    def attach(self, turn: ActiveTurn, task: asyncio.Task) -> None:
        turn.attach(task)

    def cancel(self, turn: ActiveTurn, reason: TurnCancelReason) -> bool:
        return turn.cancel(reason)

    def close(self, turn: ActiveTurn) -> None:
        turn.finished = True
        if turn.key is not None and self._turns.get(turn.key) is turn:
            self._turns.pop(turn.key, None)
        turn.closed.set()

    def clear(self) -> None:
        """Test helper: abandon all process-local handles."""
        self._turns.clear()


TURN_REGISTRY = TurnRegistry()
