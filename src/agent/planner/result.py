"""宿主 planner 对调用方的稳定结果契约。"""

from __future__ import annotations

from pydantic import BaseModel, Field

from src.models import Itinerary, ParamResult, ParsedConstraint, TaskReport
from src.state import TravelState


class PlannerResult(BaseModel):
    """一次行程规划的结构化结果。

    该模型只承载宿主会消费的结果，不暴露旧 LangGraph 的共享图状态。
    ``param_result.complete is False`` 是宿主进入 NEED_INPUT 的唯一信号。
    """

    request_id: str
    raw_query: str
    param_result: ParamResult | None = None
    itinerary: Itinerary | None = None
    errors: list[str] = Field(default_factory=list)
    travel_state: TravelState | None = None
    parsed: ParsedConstraint | None = None
    validation_history: list[dict] = Field(default_factory=list)
    retrieval_reports: list[TaskReport] = Field(default_factory=list)

