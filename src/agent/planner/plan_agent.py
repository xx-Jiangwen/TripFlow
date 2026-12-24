"""宿主 planner 的行程生成 Agent — 使用 PlanAct 范式生成结构化逐日行程。"""

import json
import logging
from src.models import ParsedConstraint, Itinerary
from src.json_utils import extract_json
from src.llm import TRANSPORT_ERRORS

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
          "source": "来源标识",
          "description": "1–2 句中文看点/玩法/实用贴士，基于攻略知识与景点信息，不得编造价格/开放时间/预约规则；没有信息时写简短稳妥描述"
        }
      ]
    }
  ]
}

规则：
- 相邻 POI 按地理就近排布，避免来回折返
- 每天 cost_estimate 之和不得超过总预算
- 每个 item 必填 source 字段（来源：search:xxx / rag:xxx / llm:推理）
- 每个 poi 与 meal 条目必须填写 description（1–2 句，具体、有信息量、来源可核实，不得编造价格、开放时间、预约规则等未经证实的信息；没有依据时写简短稳妥的描述）；transport 可省略或写一句话描述
- 不得输出任何图片 URL、图片链接或图片来源字段（配图由宿主确定性地从本地攻略快照附加）
- 热门景点安排在非高峰时段（如上午早去或下午晚去）
- 每天要有主题，行程节奏合理

机酒边界（硬约束）：
- 本系统**不提供机票、酒店、火车票的搜索与预订**。用户没有确认预订的
  机酒，一律不得写进行程——不要生成 `stay` 条目，不要生成航班/高铁等
  长途交通条目。未预订的机酒**保持未知**，不要替用户安排。
- 唯一例外：用户已确认预订的项目（见下方「已确认的预订」）。这些必须
  照录，并用 `source="confirmed:<类型>"` 标注。
- 允许并鼓励编排**市内与近郊交通**（地铁、公交、步行、当日往返周边），
  它们不属于机酒边界，只要来源可核实即可正常写入。
- 未预订住宿时，行程按"当日活动"编排即可；不要为了凑完整而编一家酒店。

仅输出 JSON，不要解释"""


async def plan_agent(llm, parsed: ParsedConstraint, searches: dict,
                     knowledge: list, context: str | None = None,
                     previous_itinerary: Itinerary | None = None,
                     locked_items: list | None = None,
                     issues: list | None = None,
                     draft: Itinerary | None = None) -> Itinerary:
    """生成行程规划（支持多轮对话上下文，含自动重试）。

    Args:
        locked_items: 已确认的预订项（``LockedItem`` 或等价 dict）。这些是硬约束，
            必须出现在行程中且不得被改写——此前该信息在链路中无处传递，
            导致已订航班被 planner 丢弃。
        issues: 校验发现的结构化问题（``ValidationIssue`` 或 dict）。非空时进入
            **定向修订**模式：只把具体问题与受影响范围交给模型，要求最小改动，
            而不是重新生成整份行程。
        draft: 待修订的上一版行程。与 issues 配合使用。
    """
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

    # 机酒搜索结果的呈现必须取决于"用户是否已订"。
    #
    # 此前无条件把机酒结果列进「搜索结果」，与景点并列——那是在**邀请**模型
    # 把它们排进行程。实测后果（清点 §5）：成都场景机酒分支全部 EMPTY，planner
    # 仍按"该有酒店和航班"补齐，编出「春熙路酒店」(search:mcp) 与「返程航班」
    # (llm:推理)。新路线不做机酒搜索，未订的机酒必须**保持未知**，因此：
    # 没有对应锁定项时，不列出候选，改为明确标注"未预订、保持未知"。
    # 只标注不删除是有意的：模型需要知道"酒店没订"这个事实，否则它会自己
    # 假设一个酒店来填空——把空白留给它，比给它一份假候选更安全。
    locked_kinds = set()
    for li in (locked_items or []):
        locked_kinds.add(li.kind if hasattr(li, "kind") else li.get("kind", ""))

    if "flight" in locked_kinds or "train" in locked_kinds:
        flights_line = f"- 航班：{flights_text or '（用户未提供具体航班信息）'}"
    else:
        flights_line = "- 机票：**未预订，保持未知**（不要生成航班/机票条目）"

    if "hotel" in locked_kinds:
        hotels_line = f"- 酒店：{hotels_text or '（用户未提供具体酒店信息）'}"
    else:
        hotels_line = "- 住宿：**未预订，保持未知**（不要生成酒店条目）"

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

    locked_block = ""
    if locked_items:
        lines = []
        for li in locked_items:
            kind = li.kind if hasattr(li, "kind") else li.get("kind", "")
            name = li.name if hasattr(li, "name") else li.get("name", "")
            detail = li.detail if hasattr(li, "detail") else li.get("detail", {})
            extra = f" {detail}" if detail else ""
            lines.append(f"  - {kind}: {name}{extra}")
        locked_block = f"""
⚠️ 已确认的预订（硬约束，必须保留，不得更改或替换）：
{chr(10).join(lines)}
这些项目用户已经付款或确认，请直接采用，并在 items 中用 source="confirmed:<类型>" 标注。
不要为它们重新搜索替代选项，也不要省略。
"""

    # 定向修订块：只列具体问题，要求最小改动，避免模型顺手改坏已正确的部分
    revision_block = ""
    if issues and draft is not None:
        lines = []
        for i in issues:
            code = i.code if hasattr(i, "code") else i.get("code", "")
            scope = i.scope if hasattr(i, "scope") else i.get("scope", "")
            msg = i.message if hasattr(i, "message") else i.get("message", "")
            lines.append(f"  - [{code}] ({scope}) {msg}")
        draft_json = draft.model_dump_json(indent=1)
        revision_block = f"""
⚠️ 上一版行程未通过硬约束校验，请**定向修订**，而不是重新生成。

校验发现的全部问题：
{chr(10).join(lines)}

上一版行程：
{draft_json}

修订要求：
1. 只修改与上述问题相关的部分，其余内容保持不变；
2. **不得删除或更改**已确认的预订项（见下方硬约束）；
3. 修订后再次自检：金额加总是否一致、天数是否正确、时间是否递增；
4. 输出与原来相同结构的完整 JSON。
"""

    user_prompt = f"""
用户需求：
- 目的地：{parsed.dest}
- 出发地：{parsed.origin or "未指定"}
- 天数：{parsed.days}天
- 预算：{parsed.budget_cny}元
- 兴趣：{', '.join(parsed.interests)}
- 成员：{', '.join(parsed.members)}
- 其他约束：{'; '.join(parsed.constraints)}
{locked_block}{revision_block}{context_block}
{prev_itinerary_block}
搜索结果：
{flights_line}
{hotels_line}
- 景点：{attractions_text}

攻略知识：
{chr(10).join(knowledge_texts)}
"""

    # 最多重试 2 次
    last_error = None
    for attempt in range(3):
        try:
            # 优先用 chat_json（内部走流式）：非流式在**长生成**上会被中途掐断
            # ——同 prompt、max_tokens=8192、max_retries=0 实测非流式 2/6 成功、
            # 流式 3/3 成功，且两者失败/成功耗时几乎相同（约 180s），说明不是
            # 超时而是"长时间无数据流动的连接被丢弃"。planner 是全流程唯一的长
            # 文本生成点，所以必须走流式。
            #
            # 用 getattr 而不是直接调用：`llm` 是个协议而不是具体类，评估框架的
            # 计时包装与测试替身只实现 `chat`。**接口新增能力时不能把未实现的
            # 实现方一并打挂**——所以优先用更好的路径，缺失时明确退回到原有
            # 路径，而不是抛 AttributeError 把整条流水线带崩。
            _chat_json = getattr(llm, "chat_json", None)
            if _chat_json is not None:
                response = await _chat_json(SYSTEM_PROMPT, user_prompt)
            else:
                logger.debug(
                    "[plan_agent] LLM 实现未提供 chat_json，回退非流式 chat"
                    "（长生成可能被中途掐断）"
                )
                response = await llm.chat(SYSTEM_PROMPT, user_prompt)
        except TRANSPORT_ERRORS:
            # 传输层失败（超时/连不上/限流/5xx）**立即上抛**，不参与下面的 JSON 重试。
            #
            # 原来这里被 ``except (... Exception)`` 一并吞掉，于是"请求超时"被当成
            # "模型 JSON 写错了"去重试：重试的是同一个注定超时的请求（每轮最坏
            # 10 分钟），还会把超时文案当格式提示塞进 prompt。最坏 3 轮 = 30 分钟，
            # 日志却一直说"解析失败"，排查方向整个被带偏——这是本次实测挂 21 分钟
            # 的直接原因。让可重试的传输错误在 SDK 层（max_retries）处理，业务层
            # 只负责如实报错。
            raise
        try:
            data = extract_json(response)
            return Itinerary(**data)
        except (json.JSONDecodeError, ValueError, TypeError) as e:
            last_error = e
            logger.warning(f"[plan_agent] 第{attempt + 1}次解析失败: {e}")
            # 在重试 prompt 中追加错误提示
            user_prompt += f"\n\n⚠️ 上次输出不符合 JSON 格式，请严格输出合法 JSON。错误: {e}"

    raise ValueError(f"LLM 连续3次返回非 JSON 输出: {last_error}")
