"""Narrow dependency boundary and facade for route workflows."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .planner import RoutePlannerMixin
from .queries import RouteQueriesMixin
from .stages import RouteStagesMixin


@dataclass(frozen=True)
class RouteDeps:
    """Only the capabilities route workflows need from their host runner."""

    host: Any
    llm: Any
    subagent_llms: dict[str, Any]
    orchestrator_factory: Any
    call_state: Any
    mount_entries: Callable[..., Any]
    delegate_outcome: Callable[[Any], Any]
    new_planner_orchestrator: Callable[[Any], Any]
    load_config: Callable[[str], Any]


class RouteWorkflow(
    RouteQueriesMixin,
    RoutePlannerMixin,
    RouteStagesMixin,
):
    """Compose isolated route phases without exposing ``AgentRunner``."""

    def __init__(self, deps: RouteDeps):
        self._deps = deps
