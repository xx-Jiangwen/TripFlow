"""行程规划 Agent — 使用 PlanAct 范式生成结构化逐日行程"""

import json
import logging
from src.models import ParsedConstraint, Itinerary
from src.agents.json_utils import extract_json

logger = logging.getLogger("tripflow")

SYSTEM_PROMPT = """你是旅行行程编排器。

使用 PlanAct 范式：先规划每日主题（Plan），再填充具体 POI 和交通（Act）。

输入：用户约束 + 搜索结果 + 攻略知识。
输出严格符合以下 JSON Schema：

{
  "title": "行程标题",
  "total_cost_estimate": 总花费(数字),
  "days": [
    {
      "day_index": 1,
      "theme": "当日主题",
      "cost_estimate": 当日花费,
      "items": [
        {
          "type": "poi|transport|meal|stay",
          "name": "名称",
          "time": "HH:MM",
          "duration_min": 分钟数,
          "cost": 花费,
          "lat": 纬度,
          "lng": 经度,
          "source": "来源标识"
        }
      ]
    }
  ]
}

规则：
- 相邻 POI 按地理就近排布，避免来回折返
- 每天 cost_estimate 之和不得超过总预算
- 每个 item 必填 source 字段（来源：search:xxx / rag:xxx / llm:推理）
- 热门景点安排在非高峰时段（如上午早去或下午晚去）
- 每天要有主题，行程节奏合理
- 仅输出 JSON，不要解释"""


async def plan_agent(llm, parsed: ParsedConstraint, searches: dict,
                     knowledge: list, context: str | None = None,
                     previous_itinerary: Itinerary | None = None) -> Itinerary:
    """生成行程规划（支持多轮对话上下文，含自动重试）"""
    # 精简攻略知识（只保留关键内容，缩短 prompt）
    knowledge_texts = []
    for k in knowledge:
        content = k.content if hasattr(k, 'content') else k.get('content', '')
        src = k.src if hasattr(k, 'src') else k.get('src', '')
        if len(content) > 150:
            content = content[:150] + '...'
        knowledge_texts.append(f"- {content} (来源: {src})")

    flights_text = '; '.join([f"{f['airline']} ¥{f['price_cny']}" for f in searches.get('flights', [])])
    hotels_text = '; '.join([f"{h['name']} ¥{h['price_cny_per_night']}/晚" for h in searches.get('hotels', [])])
    attractions_text = '; '.join([f"{a['name']} ¥{a.get('cost', 0)}" for a in searches.get('attractions', [])])

    context_block = ""
    if context:
        context_block = f"""
对话历史（最近5轮）：
{context}
"""
    prev_itinerary_block = ""
    if previous_itinerary:
        prev_days = []
        for d in previous_itinerary.days:
            items_summary = "; ".join([f"{i.name}" for i in d.items[:3]])
            prev_days.append(f"  第{d.day_index}天({d.theme}): {items_summary}")
        prev_itinerary_block = f"""
上次生成的行程（共{len(previous_itinerary.days)}天，总花费¥{previous_itinerary.total_cost_estimate:.0f}）：
{chr(10).join(prev_days)}
"""

    user_prompt = f"""
用户需求：
- 目的地：{parsed.dest}
- 天数：{parsed.days}天
- 预算：{parsed.budget_cny}元
- 兴趣：{', '.join(parsed.interests)}
- 成员：{', '.join(parsed.members)}
- 其他约束：{'; '.join(parsed.constraints)}
{context_block}
{prev_itinerary_block}
搜索结果：
- 航班：{flights_text}
- 酒店：{hotels_text}
- 景点：{attractions_text}

攻略知识：
{chr(10).join(knowledge_texts)}
"""

    # 最多重试 2 次
    last_error = None
    for attempt in range(3):
        try:
            response = await llm.chat(SYSTEM_PROMPT, user_prompt)
            data = extract_json(response)
            return Itinerary(**data)
        except (json.JSONDecodeError, ValueError, Exception) as e:
            last_error = e
            logger.warning(f"[plan_agent] 第{attempt + 1}次解析失败: {e}")
            # 在重试 prompt 中追加错误提示
            user_prompt += f"\n\n⚠️ 上次输出不符合 JSON 格式，请严格输出合法 JSON。错误: {e}"

    raise ValueError(f"LLM 连续3次返回非 JSON 输出: {last_error}")