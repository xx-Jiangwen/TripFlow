"""意图解析 Agent — 使用 ReAct 范式将自然语言转成结构化约束"""

import json
from src.destinations import SUPPORTED_CITIES, is_supported_dest, resolve_dest
from src.llm import LLM
from src.models import ParsedConstraint
from src.agents.json_utils import extract_json

# 提示词里的白名单**从同一份数据生成**，不再手抄。
#
# 手抄的那份是 10 个境外城市，而代码判定用的是 32 城国内 + 2 城境外的数据。
# 两者一旦分叉就出现错位：实测 `parse_agent("北京玩3天")` 报
# "请确认目的地，支持：东京/大阪/京都/北海道/首尔/曼谷/新加坡/巴黎/纽约/伦敦"
# ——北京有 4 条攻略资料，`param_extract` 那条路能正常规划，可只要触发降级
# 解析就会被自己的提示词说成"不支持"。**同源是这类缺陷的根治办法**：
# 数据更新时提示词跟着变，不会有第二处需要记得改。
_WHITELIST = "、".join(sorted(SUPPORTED_CITIES))
# 追问文案里只列境内外的常见几个，全量 34 个塞进一句话会让用户没法读。
_ASK_HINT = "东京/大阪/北京/上海/成都/昆明/广州/杭州/西安/重庆 等"

SYSTEM_PROMPT = f"""你是将用户自然语言转为结构化旅行约束的解析器。

使用 ReAct 范式：先思考（Thought），再行动（Action），最后输出 JSON。

仅输出符合 Schema 的 JSON，不要解释。

Schema:
{{
  "dest": "城市名(必须在支持白名单)",
  "origin": "出发城市|null",
  "days": int(1-30),
  "budget_cny": int|null,
  "start_date": "YYYY-MM-DD|null",
  "members": ["成人"|"儿童"|"老人"],
  "interests": [string],
  "constraints": [string]
}}

支持城市白名单：{_WHITELIST}

规则：
- 如果是多轮对话，输入会包含"对话历史"和"当前用户消息"。从对话历史中推断未提及的字段（如目的地、天数）
- dest 不在白名单时，输出 {{"ok": false, "ask": "请确认目的地，支持：{_ASK_HINT}"}}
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

    # **目的地白名单在代码里再判一次**，不只依赖提示词。
    #
    # 提示词只是建议：模型可能漏掉 `ok:false` 直接给出一个白名单外的 dest。
    # 此前这里直接 `ParsedConstraint(**data)` 返回，没有任何校验——于是
    # "约束只写在提示词里"就成了时对时错的来源。同时把 dest 归一化成可检索的
    # 城市名（`北京市` → `北京`），理由见 `param_extract_node` 的注释：
    # 检索层按城市名精确过滤，多一个字就是 0 条资料。
    dest_raw = data.get("dest")
    resolved = resolve_dest(dest_raw)
    if resolved is None:
        raise ValueError(
            f"目的地不在支持范围内: {dest_raw!r}。支持的城市见系统提示。"
        )
    data["dest"] = resolved

    return ParsedConstraint(**data)
