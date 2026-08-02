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
    # 将 KnowledgeChunk 对象转为 dict（JSON 序列化需要）
    knowledge_dicts = []
    for k in knowledge:
        knowledge_dicts.append(k.model_dump() if hasattr(k, 'model_dump') else k)

    context = f"""
用户需求：
- 目的地：{parsed.dest}
- 天数：{parsed.days}天
- 预算：{parsed.budget_cny}元
- 兴趣：{', '.join(parsed.interests)}
- 成员：{', '.join(parsed.members)}
- 其他约束：{'; '.join(parsed.constraints)}

搜索结果：
- 航班：{json.dumps(searches.get('flights', []), ensure_ascii=False)}
- 酒店：{json.dumps(searches.get('hotels', []), ensure_ascii=False)}
- 景点：{json.dumps(searches.get('attractions', []), ensure_ascii=False)}

攻略知识：
{json.dumps(knowledge_dicts, ensure_ascii=False, indent=2)}
"""
    response = await llm.chat(SYSTEM_PROMPT, context)
    data = json.loads(response)
    return Itinerary(**data)