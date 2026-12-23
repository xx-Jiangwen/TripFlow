"""Sub-agent protocol and planner adapter (design §7.4)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class NeedInput(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    options: list[str] = Field(default_factory=list)
    field: str | None = None
    input_type: Literal["text", "date", "date_range", "party"] = "text"
    min: str | None = None
    max: str | None = None
    travelers: int | None = Field(default=None, ge=1, le=9)
    room_type: str | None = Field(default=None, max_length=20)
    max_travelers: int | None = Field(default=None, ge=1, le=9)
    room_types: list[str] = Field(default_factory=list)
    option_sources: list[list[dict[str, Any]]] | None = None


class SubAgentReport(BaseModel):
    status: Literal["OK", "PARTIAL", "NEED_INPUT", "ERROR"]
    summary: str = Field(min_length=1, max_length=500)
    artifacts: list[str] = Field(default_factory=list)
    need_input: NeedInput | None = None
    issues: list[str] = Field(default_factory=list)

    @field_validator("summary")
    @classmethod
    def _summary_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("summary 不能为空")
        return value[:500]

    @model_validator(mode="after")
    def _need_input_has_question(self) -> "SubAgentReport":
        if self.status == "NEED_INPUT" and self.need_input is None:
            self.need_input = NeedInput(question=self.summary)
        return self

    def model_content(self) -> str:
        """The only child result the main model sees: summary + references."""
        payload = self.model_dump(exclude_none=True)
        return "[DELEGATE] " + json.dumps(payload, ensure_ascii=False)


@dataclass(frozen=True)
class DelegateSpec:
    name: str
    target: str
    description: str
    arg_name: str
    context_name: str

    def openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description[:1024],
                "parameters": {
                    "type": "object",
                    "properties": {
                        self.arg_name: {
                            "type": "string",
                            "description": "交给子 Agent 的完整、自洽任务描述",
                        },
                        self.context_name: {
                            "type": "object",
                            "description": "已确认的上下文与约束；只放本次任务需要的事实",
                        },
                    },
                    "required": [self.arg_name],
                },
            },
        }


DELEGATE_SPECS = {
    "transport": DelegateSpec("delegate_transport", "transport",
                              "查询航班、火车、酒店、天气等交通出行信息，返回摘要和结果卡片",
                              "task", "context"),
    "research": DelegateSpec("delegate_research", "research",
                             "查目的地攻略、景点 POI、当地玩法，返回摘要和结果卡片",
                             "task", "context"),
    "trip_planner": DelegateSpec(
        "delegate_trip_planner",
        "trip_planner",
        (
            "根据已确认的目的地或路线、天数、偏好生成逐日行程。"
            "多城市路线时只调用一次并一次传入整条路线："
            "constraints 至少传 order（按游玩顺序的城市列表）；"
            "还可传 days_per_city（城市→天数对象）、start_date、end_date、"
            "days_total、preferences、origin、travelers、return_to_origin；"
            "缺的会从已确认的路线草稿补齐并由宿主校验，"
            "宿主会按城市生成并合并成一份多城行程。不要按城市分多次调用。"
            "单城市仍传 city/dest、days、start_date 等。"
        ),
        "request",
        "constraints",
    ),
    "route_planner": DelegateSpec(
        "delegate_route_planner",
        "route_planner",
        (
            "比较不同游玩顺序的交通参考价，返回路线对比卡片。"
            "constraints 可用键：origin、destinations、days_total、start_date、"
            "days_per_city、order、return_to_origin、travelers；"
            "缺的就不要填，宿主会问用户。"
        ),
        "request",
        "constraints",
    ),
    "attraction_planner": DelegateSpec(
        "delegate_attraction_planner",
        "attraction_planner",
        (
            "按已确认的多城路线、每城天数和日期生成景点分配草案（逐日景点），"
            "不查酒店。constraints 需含 order、days_per_city、start_date、end_date、"
            "days_total、travelers、return_to_origin。"
        ),
        "request",
        "constraints",
    ),
    "hotel_planner": DelegateSpec(
        "delegate_hotel_planner",
        "hotel_planner",
        (
            "按已确认的景点分配（各城住宿日期和景点锚点）推荐酒店候选，"
            "返回酒店选择卡片供用户选择；不生成最终行程。"
        ),
        "request",
        "constraints",
    ),
    "final_itinerary": DelegateSpec(
        "delegate_final_itinerary",
        "final_itinerary",
        (
            "根据已确认的机票路线、景点分配和用户选定的酒店，"
            "合成最终逐日行程（含机票、景点和已确认酒店）。"
        ),
        "request",
        "constraints",
    ),
}


@dataclass
class SubAgentExecution:
    report: SubAgentReport
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)


def parse_report(text: str, *, artifacts: list[str], fallback_issues: list[str] | None = None) -> SubAgentReport:
    """Parse the final JSON report; preserve produced artifacts on failure."""
    raw = (text or "").strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", raw, flags=re.S)
    if fenced:
        raw = fenced.group(1).strip()
    try:
        report = SubAgentReport.model_validate_json(raw)
    except (ValueError, TypeError):
        summary = (text or "子 Agent 未返回可解析报告").strip()[:500]
        return SubAgentReport(
            status="PARTIAL",
            summary=summary,
            artifacts=artifacts,
            issues=list(fallback_issues or []) + ["子 Agent 报告不是合法 JSON，已保留已有结果"],
        )
    if artifacts:
        report.artifacts = list(dict.fromkeys([*report.artifacts, *artifacts]))
    return report
