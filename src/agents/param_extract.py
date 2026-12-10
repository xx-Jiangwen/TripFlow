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
                "origin": {
                    "type": "string",
                    "description": "出发城市，例如“从杭州出发”中的杭州；不要把出发地写成 dest",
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
- 从X、由X、X出发表示 origin；去Y、到Y、飞往Y才表示 dest
- 如果用户提供了已填参数的新值，以新值覆盖旧值
- 注意对话历史中的上下文，判断用户是否在补充或修改参数"""


def _parse_tool_arguments(raw: str) -> dict | None:
    """把工具调用的 arguments 字符串解析成参数字典。

    返回 ``None`` 表示解析失败——调用方必须按 fail-closed 处理，不得把
    失败当成"没有新参数"而静默沿用旧值。

    这里刻意严格：``arguments`` 来自模型，不是可信输入。历史上
    ``arguments="null"`` 会让 ``json.loads`` 返回 ``None``，随后的
    ``{**acc, **None}`` 抛未捕获 ``TypeError`` 直接打断请求；而
    ``arguments=""`` 或非法 JSON 又会被降级成空 dict，把提取失败
    伪装成"提取成功但没有新参数"。
    """
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    # 只有 JSON 对象才能作为参数字典；null / 数组 / 标量都不合法。
    if not isinstance(parsed, dict):
        return None
    return parsed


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

    失败策略（fail-closed）：模型未调用工具、`arguments` 为空、非法 JSON
    或非对象（`null`/数组/标量）时，一律返回 ``complete=False`` 并带上
    ``extract_error`` 说明原因。此时 ``params`` 保留累积参数以便下游上下文，
    但编排器会走 incomplete 分支追问，不会把失败当成"参数已完整"静默放行。
    """
    acc = accumulated_params or {}
    acc_str = json.dumps(acc, ensure_ascii=False) if acc else "无"
    system = f"{SYSTEM_PROMPT}\n\n已累积参数：{acc_str}"

    result = await llm.chat_with_tools(system, rewritten_query, tools=[TRAVEL_PLAN_TOOL])

    # 情况 1：LLM 没有调用工具（闲聊或异常）——保持原有降级路径
    if not result.tool_calls:
        return ParamResult(
            params=acc,
            complete=False,
            reply=result.content or "",
            extract_error="no_tool_call",
        )

    fn_call = result.tool_calls[0]
    new_params = _parse_tool_arguments(fn_call.arguments)

    # 情况 2：arguments 无法解析——fail-closed，不得静默沿用旧值
    if new_params is None:
        return ParamResult(
            params=acc,
            complete=False,
            reply=result.content or "",
            extract_error="unparsable_arguments",
        )

    # 情况 3：解析成功——合并，新消息优先
    merged = {**acc, **new_params}

    dest = merged.get("dest")
    days = merged.get("days")
    complete = bool(dest and days)

    return ParamResult(
        params=merged,
        complete=complete,
        reply=result.content or "",
        extract_error=None if complete else "missing_required_fields",
    )
