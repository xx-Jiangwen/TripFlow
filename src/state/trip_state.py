"""LangGraph shared state, kept above models to avoid package cycles."""

from __future__ import annotations

import operator
from typing import Annotated, Optional

from pydantic import BaseModel

from src.models import IntentResult, Itinerary, ParamResult, ParsedConstraint, TaskReport
from src.state.travel_state import TravelState
from src.validation.issues import ValidationReport


class TripState(BaseModel):
    """LangGraph 共享状态"""

    request_id: str
    raw_query: str
    parsed: Optional[ParsedConstraint] = None
    searches: Optional[dict] = None
    knowledge: Optional[list] = None
    itinerary: Optional[Itinerary] = None
    errors: Annotated[list[str], operator.add] = []
    context: Optional[str] = None
    previous_itinerary: Optional[Itinerary] = None
    user_id: str = "anonymous"
    session_id: str = "anonymous"
    rewritten_query: str = ""
    intent_result: Optional[IntentResult] = None
    param_result: Optional[ParamResult] = None
    accumulated_params: dict = {}
    travel_state: Optional[TravelState] = None
    validation: Optional[ValidationReport] = None
    revision_round: int = 0
    recovery_action: str = ""
    validation_history: Annotated[list[dict], operator.add] = []
    retrieval_reports: Annotated[list[TaskReport], operator.add] = []
    t_start: float | None = None
    flights: Optional[list] = None
    hotels: Optional[list] = None
    attractions: Optional[list] = None
    skip_transport: bool = False
    disable_thinking: bool = False

    def retrieval(self, name: str) -> TaskReport | None:
        """取指定检索任务的报告；同名多次执行时取最后一次。"""
        for report in reversed(self.retrieval_reports):
            if report.name == name:
                return report
        return None

    @property
    def degraded_retrievals(self) -> list[TaskReport]:
        """失败或超时的检索分支——用于如实标注“部分结果”。"""
        return [report for report in self.retrieval_reports if report.is_degraded]
