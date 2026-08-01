"""意图解析 Agent — 使用 ReAct 范式将自然语言转成结构化约束"""

import json
from src.models import ParsedConstraint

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
- dest 不在白名单时，输出 {"ok": false, "ask": "请确认目的地，支持：东京/大阪/..."}
- 推断值需在 constraints 中注明"推测"
- 严格输出 JSON，无多余文字"""


async def parse_agent(llm, raw_query: str) -> ParsedConstraint:
    """调用 LLM 解析用户意图"""
    response = await llm.chat(SYSTEM_PROMPT, raw_query)
    data = json.loads(response)

    # 处理目的地不在白名单的情况
    if not data.get("ok", True) is True:
        raise ValueError(data.get("ask", "无法解析目的地"))

    return ParsedConstraint(**data)