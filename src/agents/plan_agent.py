"""行程规划 Agent — 使用 PlanAct 范式生成结构化逐日行程"""

import json
from src.models import ParsedConstraint, Itinerary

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


async def plan_agent(llm, parsed: ParsedConstraint, searches: dict, knowledge: list) -> Itinerary:
    """生成行程规划"""
    # 精简攻略知识（只保留关键内容，缩短 prompt）
    knowledge_texts = []
    for k in knowledge:
        content = k.content if hasattr(k, 'content') else k.get('content', '')
        src = k.src if hasattr(k, 'src') else k.get('src', '')
        # 截断过长的内容
        if len(content) > 150:
            content = content[:150] + '...'
        knowledge_texts.append(f"- {content} (来源: {src})")

    # 精简搜索结果
    flights_text = '; '.join([f"{f['airline']} ¥{f['price_cny']}" for f in searches.get('flights', [])])
    hotels_text = '; '.join([f"{h['name']} ¥{h['price_cny_per_night']}/晚" for h in searches.get('hotels', [])])
    attractions_text = '; '.join([f"{a['name']} ¥{a.get('cost', 0)}" for a in searches.get('attractions', [])])

    context = f"""
用户需求：
- 目的地：{parsed.dest}
- 天数：{parsed.days}天
- 预算：{parsed.budget_cny}元
- 兴趣：{', '.join(parsed.interests)}
- 成员：{', '.join(parsed.members)}
- 其他约束：{'; '.join(parsed.constraints)}

搜索结果：
- 航班：{flights_text}
- 酒店：{hotels_text}
- 景点：{attractions_text}

攻略知识：
{chr(10).join(knowledge_texts)}
"""
    response = await llm.chat(SYSTEM_PROMPT, context)
    data = json.loads(response)
    return Itinerary(**data)