"""意图解析 Agent — 使用 ReAct 范式将自然语言转成结构化约束"""

import json
from src.llm import LLM
from src.models import ParsedConstraint
from src.agents.json_utils import extract_json

SYSTEM_PROMPT = """你是将用户自然语言转为结构化旅行约束的解析器。

使用 ReAct 范式：先思考（Thought），再行动（Action），最后输出 JSON。

仅输出符合 Schema 的 JSON，不要解释。

Schema:
{
  "dest": "城市名(必须在支持白名单)",
  "days": int(1-30),
  "budget_cny": int|null,
  "start_date": "YYYY-MM-DD|null",
  "members": ["成人"|"儿童"|"老人"],
  "interests": [string],
  "constraints": [string]
}

支持城市白名单：["东京", "大阪", "京都", "北海道", "首尔", "曼谷", "新加坡", "巴黎", "纽约", "伦敦"]

规则：
- 如果是多轮对话，输入会包含"对话历史"和"当前用户消息"。从对话历史中推断未提及的字段（如目的地、天数）
- dest 不在白名单时，输出 {"ok": false, "ask": "请确认目的地，支持：东京/大阪/..."}
- 推断值需在 constraints 中注明"推测"
- 严格输出 JSON，无多余文字"""


async def parse_agent(llm: LLM, raw_query: str, context: str | None = None) -> ParsedConstraint:
    """调用 LLM 将自然语言查询解析为结构化约束 (ParsedConstraint)。

    Args:
        llm: 统一 LLM 接口实例。
        raw_query: 用户原始自然语言查询，如"东京玩5天预算4000"。
        context: 可选对话历史上下文，用于多轮对话填充缺失信息。

    Returns:
        解析后的结构化约束。

    Raises:
        ValueError: 目的地不在白名单中，或 LLM 返回无法解析的 JSON。
        json.JSONDecodeError: LLM 输出非合法 JSON 字符串。
    """
    input_text = raw_query
    if context:
        input_text = f"对话历史（最近5轮）：\n{context}\n\n当前用户消息：{raw_query}"
    response = await llm.chat(SYSTEM_PROMPT, input_text)
    try:
        data = extract_json(response)
    except ValueError as e:
        raise ValueError(f"解析失败: {e}") from e

    if data.get("ok") is False:
        raise ValueError(data.get("ask", "无法解析目的地"))

    # 移除仅用于 LLM 通信的辅助字段，避免 Pydantic 拒绝额外字段
    data.pop("ok", None)
    data.pop("ask", None)

    return ParsedConstraint(**data)
