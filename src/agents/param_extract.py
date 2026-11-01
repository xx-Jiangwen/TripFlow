"""参数提取 Agent — 用 Function Calling 从 query 中提取旅行参数"""

import json
from src.llm import LLM, LLMResponse
from src.models import ParamResult

TRAVEL_PLAN_TOOL = {
    "type": "function",
    "function": {
        "name": "travel_plan",
        "description": "规划旅行行程。当用户表达旅行意图时调用此工具提取参数",
        "parameters": {
            "type": "object",
            "properties": {
                "dest": {
                    "type": "string",
                    "description": "目的地城市，如东京、大阪、京都、北海道、首尔、曼谷、新加坡、巴黎、纽约、伦敦",
                },
                "days": {
                    "type": "integer",
                    "description": "旅行天数，1-30天",
                },
                "budget_cny": {
                    "type": "integer",
                    "description": "预算金额（人民币元），可选",
                },
                "start_date": {
                    "type": "string",
                    "description": "出发日期，格式 YYYY-MM-DD，可选",
                },
                "members": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["成人", "儿童", "老人"]},
                    "description": "出行人员组成，如['成人']，可选",
                },
                "interests": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "兴趣偏好，如['美食', '购物', '景点']，可选",
                },
            },
            "required": ["dest", "days"],
        },
    },
}

SYSTEM_PROMPT = """你是旅行参数提取助手。工具 travel_plan 用于规划行程。

从用户消息中提取参数，调用 travel_plan 工具。
- 只提取用户消息中明确提到的信息，不要编造
- 如果用户提供了已填参数的新值，以新值覆盖旧值
- 注意对话历史中的上下文，判断用户是否在补充或修改参数"""


async def param_extract(
    llm: LLM,
    rewritten_query: str,
    accumulated_params: dict | None = None,
) -> ParamResult:
    """从 query 中提取旅行参数。

    Args:
        llm: 统一 LLM 接口实例。
        rewritten_query: query_rewrite 输出的自包含查询。
        accumulated_params: 之前轮次累积的参数（可选）。

    Returns:
        ParamResult: 参数提取结果。
    """
    acc = accumulated_params or {}
    acc_str = json.dumps(acc, ensure_ascii=False) if acc else "无"
    system = f"{SYSTEM_PROMPT}\n\n已累积参数：{acc_str}"

    result = await llm.chat_with_tools(system, rewritten_query, tools=[TRAVEL_PLAN_TOOL])

    # 情况 1：LLM 调用了工具
    if result.tool_calls:
        fn_call = result.tool_calls[0]
        try:
            new_params = json.loads(fn_call.arguments)
        except json.JSONDecodeError:
            new_params = {}

        # 合并：新消息优先，覆盖旧参数
        merged = {**acc, **new_params}

        dest = merged.get("dest")
        days = merged.get("days")
        complete = bool(dest and days)

        return ParamResult(
            params=merged,
            complete=complete,
            reply=result.content or "",
        )

    # 情况 2：LLM 没有调用工具（闲聊或异常）
    return ParamResult(
        params=acc,
        complete=False,
        reply=result.content or "",
    )