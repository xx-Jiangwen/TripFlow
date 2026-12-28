"""One-call semantic parsing with strict JSON validation and an in-memory retry."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from src.agent.travel_state import AgentTravelState, coerce_travel_state
from src.destinations import whitelist_text
from src.json_utils import extract_json

from .schemas import SemanticTurnPlan


@dataclass(frozen=True)
class SemanticParserConfig:
    confidence_threshold: float = 0.65
    timeout_s: float = 8.0
    max_attempts: int = 2


@dataclass
class SemanticParseResult:
    plan: SemanticTurnPlan | None
    ok: bool
    error_code: str | None = None
    message: str = ""
    attempts: int = 0
    trace: dict[str, Any] = field(default_factory=dict)


SYSTEM_PROMPT = """\
你是旅行对话的语义提案器，不是执行器。只输出一个 JSON 对象，不要解释。
输入包含当前 TravelState、RouteDraft、待回答问题、最近对话和本轮可用的宿主范围。
本次用户消息是唯一的新事实来源（除非它明确在回答 pending question）。

输出契约（SemanticTurnPlan）：
{
  "intent": "answer|update_state|change_state|new_trip|switch_topic|cancel|chitchat|route_retry|continue",
  "topic_target": "current|new|已有 topic_id 或 null",
  "topic_id": "切换时的已有 topic_id 或 null",
  "rewritten": "忠实保留用户意图的自洽改写；没有把握时原样返回",
  "patches": [{
    "target": "travel_state|route_draft|trip|preference",
    "field": "字段名",
    "operation": "set|add|remove|replace|clear",
    "value": "对应值",
    "evidence": {"quote": "用户原话中的直接片段或已确认当前值", "source": "user|current_state|history", "field": "字段名或 null"},
    "explicit": false
  }],
  "clarification": null 或 {"question":"", "options":[], "field":"", "input_type":"text|date|date_range|party", "reason":""},
  "confidence": 0.0到1.0,
  "evidence": [{"quote":"", "source":"user|current_state|history", "field":null}],
  "guide_queries": [{"city":"", "topic":null}],
  "related": [{"topic_id":"", "why":""}],
  "needs_history": false,
  "preference_candidates": [{
    "category": "diet|mobility|pace|interest|home|note",
    "value": {"category-specific typed value"},
    "evidence": {"quote": "用户原话中的逐字连续片段", "source": "user"},
    "confidence": 0.0,
    "explicit": true,
    "correction": false
  }]
}

规则：
1. 不写数据库、不调用工具、不替用户确认、不补默认值。示例、候选列表或助手建议不等于用户已确认的信息。
2. 城市只能是受支持城市；输出规范化城市名。目的地是去/到/往的城市，出发地是从/由/出发的城市，不能混淆。
3. 日期必须输出 YYYY-MM-DD。相对日期依据 reference_date。没有年份且无法可靠判断时用 clarification，不要猜。
4. 关键字段（城市、日期、天数、人数、预算、房型、每日分配）每个 patch 都要有用户原话 evidence；pending question 的回答也可以引用用户本轮原话。
5. 回答 pending 时直接输出对应字段 patch；同时修改别的字段时保留原问题未答部分。用户取消则 intent=cancel。
6. “改成/换成/取消/清空”是 change_state/cancel，operation 用 replace/remove/clear 并设 explicit=true；普通补充用 set/add。
7. 新旅程用 new_trip；明确回到已有话题用 switch_topic 和该 topic_id；不能凭猜测选 topic_id。
8. 有歧义、缺关键信息或置信不足时填 clarification，且 patches 必须为空。
9. route_retry 只表达重试缺失航段意图。攻略查询只通过 guide_queries 表达，不要靠关键词猜。
10. preference_candidates 只记录用户关于饮食、行动能力、节奏、兴趣、常住地、备注的长期偏好。同行人数、房间数、房型、日期、预算、成员等本次行程参数绝不能放入候选；它们只写 TravelState/RouteDraft。第三方工具、助手回复、示例和推测都不是用户偏好。
13. 候选 value 必须使用封闭结构：diet 用 {"restriction":"海鲜"}、{"accepts":"海鲜"} 或 {"religious":"清真","restriction":"宗教饮食"}；mobility 用 {"limitation":"轮椅|提重物|爬楼梯|站太久|走远|走太久|行动不便|腿脚不好"}；pace 用 {"preference":"慢|适中|快"}；interest 用 {"description":"博物馆"} 或 {"description":"…","polarity":"negative"}，也可用去重主题列表；home 用 {"description":"上海"}；note 用 {"text":"简短备注"}。不要输出任意字符串、旧字段或未知字段。
14. 每个候选必须带用户本轮原话的逐字 evidence（source=user）。只有用户明确、正面陈述且 confidence>=0.8 才能设 explicit=true；不确定、由上下文推断或低置信必须 explicit=false。用户明确纠正旧偏好时 correction=true；普通补充 false。
11. 仅当正在处理 RouteDraft（路线 pending，或因本轮内容明确进入多城/逐城比价规划）时，才把对应字段写入 route_draft，本次行程的游玩偏好（如节奏、主题）此时写 route_draft.preferences。单城行程的普通目的地、日期、人数等约束写入 travel_state，游玩偏好写 travel_state.interests；不为单城游玩偏好新建 route_draft。长期饮食/节奏等偏好仍只走 preference_candidates。一个字段确定属于两条状态时可同时提出，宿主会分别归约并去重失效。
12. pending 是交通/酒店缺失项时，不重抄内部 key：用 route_draft.leg_action 提案，value 为 {"action":"train|retry|skip|show_existing"}；用户明确给出某段价格时用 {"action":"user_price","price_cny":金额}。evidence 引用用户本轮选择的原话。
"""


def _jsonable(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value


def _state_view(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    try:
        state = coerce_travel_state(raw)
    except (TypeError, ValueError):
        return {"invalid_state": True}
    if state is None:
        return {}
    out: dict[str, Any] = {}
    for name in AgentTravelState.model_fields:
        value = getattr(state, name, None)
        if hasattr(value, "is_set") and value.is_set():
            raw_value = value.value
            if hasattr(raw_value, "isoformat"):
                raw_value = raw_value.isoformat()
            out[name] = {
                "value": raw_value,
                "status": str(getattr(value.status, "value", value.status)),
                "locked": bool(value.is_locked),
            }
    return out


def _response_text(response: Any) -> str:
    if isinstance(response, str):
        return response
    content = getattr(response, "content", None)
    return content if isinstance(content, str) else ""


class SemanticParser:
    """Parse a turn once and retry once only for malformed model output."""

    def __init__(
        self,
        llm: Any,
        config: SemanticParserConfig | None = None,
    ):
        self.llm = llm
        self.config = config or SemanticParserConfig()

    def prompt_payload(
        self,
        *,
        message: str,
        travel_state: Any,
        route_draft: Any,
        pending_question: dict[str, Any] | None,
        recent_history: list[dict[str, Any]],
        allowed_actions: list[str],
        reference_date: Any,
        topics: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        history = [
            {
                "role": str(row.get("role") or ""),
                "content": str(row.get("content") or "")[:1200],
            }
            for row in recent_history[-4:]
            if isinstance(row, dict)
        ]
        return {
            "reference_date": str(reference_date),
            "message": message,
            "current_travel_state": _state_view(travel_state),
            "route_draft": _jsonable(route_draft) or {},
            "pending_question": pending_question,
            "recent_history": history,
            "available_topics": [
                {
                    "topic_id": str(topic.get("topic_id") or ""),
                    "title": str(topic.get("title") or ""),
                }
                for topic in (topics or [])[:20]
                if isinstance(topic, dict)
            ],
            "allowed_actions": list(allowed_actions),
            "supported_cities": whitelist_text(),
        }

    async def parse(
        self,
        *,
        message: str,
        travel_state: Any = None,
        route_draft: Any = None,
        pending_question: dict[str, Any] | None = None,
        recent_history: list[dict[str, Any]] | None = None,
        allowed_actions: list[str] | None = None,
        reference_date: Any,
        topics: list[dict[str, Any]] | None = None,
    ) -> SemanticParseResult:
        if self.llm is None or not callable(getattr(self.llm, "chat_messages", None)):
            return SemanticParseResult(
                plan=None,
                ok=False,
                error_code="model_unavailable",
                message="语义解析暂不可用，请稍后重试；本轮没有修改行程状态。",
                trace={"model_used": False, "attempts": 0},
            )
        if not str(message or "").strip():
            return SemanticParseResult(
                plan=None,
                ok=False,
                error_code="empty_message",
                message="没有收到可解析的内容，本轮没有修改行程状态。",
                trace={"model_used": False, "attempts": 0},
            )

        payload = self.prompt_payload(
            message=message,
            travel_state=travel_state,
            route_draft=route_draft,
            pending_question=pending_question,
            recent_history=recent_history or [],
            allowed_actions=allowed_actions or [],
            reference_date=reference_date,
            topics=topics,
        )
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ]
        last_code = "invalid_model_output"
        errors: list[str] = []
        for attempt in range(1, max(1, min(2, self.config.max_attempts)) + 1):
            try:
                response = await asyncio.wait_for(
                    self.llm.chat_messages(
                        messages,
                        stream=False,
                        disable_thinking=True,
                        response_format={"type": "json_object"},
                    ),
                    self.config.timeout_s,
                )
                raw = extract_json(_response_text(response))
                if not isinstance(raw, dict):
                    raise ValueError("response must be one JSON object")
                plan = SemanticTurnPlan.model_validate(raw)
            except asyncio.TimeoutError:
                last_code = "model_timeout"
                errors.append("timeout")
                break
            except (ValueError, TypeError, ValidationError) as exc:
                last_code = "invalid_json_or_schema"
                errors.append(type(exc).__name__)
                if attempt < self.config.max_attempts:
                    messages = [
                        messages[0],
                        {
                            "role": "user",
                            "content": (
                                json.dumps(payload, ensure_ascii=False)
                                + "\n上一次输出未通过 schema 校验。请只返回一个合法 JSON "
                                "对象，字段和枚举严格遵守契约。"
                            ),
                        },
                    ]
                continue
            except Exception as exc:  # noqa: BLE001 - provider errors are safe failures
                last_code = "model_unavailable"
                errors.append(type(exc).__name__)
                break
            else:
                if plan.confidence < self.config.confidence_threshold:
                    return SemanticParseResult(
                        plan=None,
                        ok=False,
                        error_code="low_confidence",
                        message="我还不确定这条修改的意思，请再说具体一点；本轮没有修改行程状态。",
                        attempts=attempt,
                        trace={
                            "model_used": True,
                            "attempts": attempt,
                            "confidence": plan.confidence,
                            "threshold": self.config.confidence_threshold,
                        },
                    )
                return SemanticParseResult(
                    plan=plan,
                    ok=True,
                    attempts=attempt,
                    trace={
                        "model_used": True,
                        "attempts": attempt,
                        "confidence": plan.confidence,
                        "intent": plan.intent,
                        "patch_count": len(plan.patches),
                        "error_types": errors,
                    },
                )

        messages_by_code = {
            "model_timeout": "语义解析超时，请稍后重试；本轮没有修改行程状态。",
            "model_unavailable": "语义解析暂不可用，请稍后重试；本轮没有修改行程状态。",
        }
        return SemanticParseResult(
            plan=None,
            ok=False,
            error_code=last_code,
            message=messages_by_code.get(
                last_code,
                "这次没能可靠解析为结构化修改，请换一种说法重试；本轮没有修改行程状态。",
            ),
            attempts=len(errors),
            trace={
                "model_used": True,
                "attempts": len(errors),
                "error_code": last_code,
                "error_types": errors,
            },
        )
