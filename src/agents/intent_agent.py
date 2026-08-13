"""意图分类 Agent — 判断用户意图是旅游还是闲聊"""

import json
from src.llm import LLM
from src.models import IntentResult, IntentType

SYSTEM_PROMPT = """你是旅游助手。判断用户是否想去旅游。

规则：
- 如果用户表达旅行意愿（如想去哪、玩几天、预算等）→ 输出 {"intent": "travel", "reply": "好的！"}
- 如果用户取消意图（"不去了"、"算了"）→ 输出 {"intent": "chitchat", "reply": "好的，随时找我！"}
- 其他情况（问候、闲聊、感谢等）→ 输出 {"intent": "chitchat", "reply": "自然回复"}

只输出 JSON，不要多余文字。"""


async def intent_agent(llm: LLM, rewritten_query: str) -> IntentResult:
    """判断用户意图。

    Args:
        llm: 统一 LLM 接口实例。
        rewritten_query: query_rewrite 输出的自包含查询。

    Returns:
        IntentResult: 意图分类结果。
    """
    response = await llm.chat(SYSTEM_PROMPT, rewritten_query)

    try:
        data = json.loads(response)
        intent = IntentType(data.get("intent", "chitchat"))
        return IntentResult(
            intent=intent,
            reply=data.get("reply", ""),
        )
    except (json.JSONDecodeError, ValueError):
        # 降级：视为闲聊
        return IntentResult(intent=IntentType.CHITCHAT, reply="")