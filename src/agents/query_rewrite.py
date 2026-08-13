"""Query 重写 Agent — 判断语义相关性，合并近 3 轮历史为自包含 query"""

import json
from src.llm import LLM
from src.models import RewriteResult

SYSTEM_PROMPT = """你是对话重写器。判断当前用户消息与历史对话是否语义相关。

规则：
- 如果相关：把近 3 轮历史 + 当前消息合并成一条完整的、自包含的查询，补全省略的上下文
- 如果不相关：原样返回当前消息
- 如果用户表达的是"不去了"、"算了"等取消意图，也视为不相关

只输出 JSON 格式：
{"is_related": bool, "query": "重写后的查询"}"""


async def query_rewrite(llm: LLM, current_query: str, history: str | None = None) -> RewriteResult:
    """判断语义相关性并重写查询。

    Args:
        llm: 统一 LLM 接口实例。
        current_query: 当前用户消息。
        history: 最近 3 轮对话历史（纯文本格式），或 None。

    Returns:
        RewriteResult: 重写结果。
    """
    if not history:
        return RewriteResult(is_related=False, query=current_query, origin="original")

    user_input = f"历史对话：\n{history}\n\n当前用户消息：{current_query}"
    response = await llm.chat(SYSTEM_PROMPT, user_input)

    try:
        data = json.loads(response)
        return RewriteResult(
            is_related=data.get("is_related", False),
            query=data.get("query", current_query),
            origin="rewrite" if data.get("is_related") else "original",
        )
    except (json.JSONDecodeError, ValueError):
        # 降级：LLM 输出非 JSON 时原样返回
        return RewriteResult(is_related=False, query=current_query, origin="original")