"""旅行阶段识别（规则优先）。

路线文档第 7 节把"规则 / LLM / 混合"列为待决策事项，要求"评估错路由成本"。
本模块先实现**纯规则**版本，理由：

- 阶段线索大多有明确词汇标记（"订好了"、"还在看"、"准备订"），规则即可覆盖；
- 规则零成本、可解释、可离线测试——正是评估需要的确定性；
- LLM 版本可以在评估证明规则不足后再加，届时用同一场景集对比错路由率。

若日后加入 LLM 回退，应保留 ``classify_rule`` 作为可对照的基线。
"""

import re

from src.state.travel_state import FieldStatus, TravelStage, TravelState

# 已预订：完成时态 + 预订对象。宁可漏判也不误判——
# 误判成"已预订"会把可调整项错误锁定，比漏判更糟。
_BOOKED_PATTERNS = [
    r"(机票|航班|火车票|高铁票|动车票).{0,6}(订|买|出票)(好|了|完)",
    r"(已经|都|全都)?订好了",
    r"(酒店|民宿|住宿).{0,6}(订|定)(好|了|完)",
    r"(已经|都).{0,4}订(好|了)",
    r"出票(了|成功)",
    r"(确认|预订)号",
    r"付款(完成|成功)",
]

# 准备预订：未完成时态 + 预订意图
_BOOKING_PATTERNS = [
    r"(准备|打算|想要|即将).{0,4}(订|买)(机票|航班|酒店|住宿)",
    r"(比价|看机票|查机票|查酒店|看看酒店)",
    r"(还没订|没订|未订)",
    r"要不要订",
]

# 探索：还没定目的地
_EXPLORING_PATTERNS = [
    r"(去哪|去哪儿|哪里).{0,4}(好|推荐|合适)",
    r"(推荐|建议).{0,6}(目的地|城市|地方)",
    r"(还没决定|没想好|不确定).{0,6}(去哪|目的地|地方)",
    r"(什么时候|哪个季节|什么季节).{0,6}(去|适合)",
    r"有什么.{0,6}(城市|地方|目的地).{0,4}(吗|呢|好)",
]

# 做攻略：已定目的地，在收集信息
_RESEARCHING_PATTERNS = [
    r"(攻略|玩法|景点).{0,4}(推荐|求|看看)",
    r"(怎么玩|玩什么|有什么好玩)",
    r"(美食|好吃的).{0,4}(推荐|有哪些)",
    r"(必去|值得去)",
]

# 取消：终止当前规划。必须优先于历史状态判断——
# 否则"已登记锁定项"会让一次取消被误判为"仍在已预订阶段"。
#
# 判据的核心是**否定对象是什么**，而不是"出现了『不…了』这个句式"：
#
#   不去了 / 不去玩了 / 不玩了   → 否定**旅行本身**（去/玩）  → 取消
#   不去东京了 / 不去日本了       → 否定**某个目的地**        → 改口，不是取消
#
# 两者字面几乎相同，差别只在动词与"了"之间**有没有宾语**。旧模式
# `(不|别)(去|玩|规划).{0,2}了` 把宾语槽写成 `.{0,2}`（"可有可无、任意两字"），
# 于是把最常见的改口句式读成了放弃旅行。
#
# 实测后果（清点 §5.5）：用户说"不去东京了，改去大阪"，`param_extract` 已
# 正确提取 `dest=大阪, days=3`，却被 `is_cancellation` 判为取消 → 直接
# `__end__` → **无行程、无回复、errors 为空**。用户想换城市，系统以为他想放弃。
#
# 所以宾语槽**只能**是裸动词（玩/旅游/旅行/规划），不能是任意两字词——
# 后者会把城市名、日期、景点一并吞进"取消"。
#
# 这次收窄的依据是**误判代价不对称**：把改口误判为取消，用户整轮输入被
# 静默丢弃且无从察觉；把取消误判为改口，最多是多问一句。宁可漏判取消，
# 不可误判取消——因此判据收紧到只认"否定旅行本身"。
_CANCEL_PATTERNS = [
    r"(取消|放弃).{0,4}(这次|这次旅行|行程|计划|旅行|整个)",
    r"行程(不要|不用|取消)了",
    # 裸否定：动词与"了/吧"之间没有宾语 → 否定的是旅行本身。
    # 不加 `$` 锚点是有意的：``不去了，谢谢`` 同样该判取消，而
    # ``不去东京了`` 不会因为放开锚点而误命中——它的"了"前面隔着宾语"东京"。
    r"(不|别)(去|玩)(了|吧)",
    # "不去玩/旅游/旅行/规划了"：动词组，末尾仍无宾语。
    r"(不|别)(去)?(玩|旅游|旅行|规划|出行)(了|吧)",
    r"(不|别)想去了",
    # "算了" 单独出现（常用于句首："算了不去了"）——上面的裸否定已覆盖后半句
    r"(算了|罢了)\s*$",
]


def _matches(patterns: list[str], text: str) -> str | None:
    for p in patterns:
        m = re.search(p, text)
        if m:
            return m.group(0)
    return None


def is_cancellation(query: str) -> bool:
    """用户是否在表达取消/终止当前规划。

    单独暴露给调用方，让"取消旅行"能走独立路由而不是被阶段判断吞掉。
    """
    return _matches(_CANCEL_PATTERNS, query or "") is not None


def classify_rule(query: str, state: TravelState | None = None) -> tuple[TravelStage, float, str]:
    """用规则判断旅行阶段。

    优先级：取消 > 本轮已预订表达 > 历史锁定项 > 准备预订 > 探索 > 做攻略 > 未知。
    "已预订"优先度高，因为它会改变下游的锁定行为，误判代价最大；
    但"取消"必须凌驾于历史状态之上，否则无法退出已预订阶段。

    Args:
        query: 用户当前消息（或已重写的自包含 query）。
        state: 可选的历史状态；已有锁定项时提示已预订阶段。

    Returns:
        (阶段, 置信度, 判定依据)
    """
    from src.state.travel_state import TravelStage as _TS

    text = query or ""

    hit = _matches(_CANCEL_PATTERNS, text)
    if hit:
        return _TS.UNKNOWN, 0.9, f"用户表达取消：{hit!r}"

    hit = _matches(_BOOKED_PATTERNS, text)
    if hit:
        return TravelStage.BOOKED, 0.9, f"匹配已预订表达：{hit!r}"

    # 历史状态里已有锁定项，且本轮未表达取消，视为仍在已预订阶段
    if state is not None and state.locked_items:
        return TravelStage.BOOKED, 0.7, f"会话已登记 {len(state.locked_items)} 项锁定预订"

    hit = _matches(_BOOKING_PATTERNS, text)
    if hit:
        return TravelStage.BOOKING, 0.8, f"匹配准备预订表达：{hit!r}"

    hit = _matches(_EXPLORING_PATTERNS, text)
    if hit:
        return TravelStage.EXPLORING, 0.7, f"匹配探索表达：{hit!r}"

    hit = _matches(_RESEARCHING_PATTERNS, text)
    if hit:
        return TravelStage.RESEARCHING, 0.7, f"匹配做攻略表达：{hit!r}"

    # 有目的地和天数但无线索：最可能是做攻略/准备出行
    if state is not None and state.get("dest") and state.get("days"):
        return TravelStage.RESEARCHING, 0.4, "已具备目的地和天数，按做攻略处理"

    return TravelStage.UNKNOWN, 0.0, "无明确阶段线索"


def apply_stage(state: TravelState, query: str) -> TravelState:
    """识别阶段并写回状态。"""
    stage, confidence, reason = classify_rule(query, state)
    state.stage = stage
    state.stage_confidence = confidence
    state.stage_reason = reason
    return state
