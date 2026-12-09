"""从用户消息中识别已确认的预订。

存在意义：`param_extract` 用 Function Calling 提取的是**旅行参数**
（目的地/天数/预算），它按设计不抽取"机票已订"这类事实——工具 schema 里
根本没有这些字段。因此已预订信息在现有链路里丢失，planner 只能猜。

本模块独立做这件事，而不是去扩大 param_extract 的 schema：
- 关注点不同：一个是参数抽取，一个是事实/约束识别；
- 可靠性要求不同：锁定项误判会错误约束规划，需要更严格的匹配；
- 可独立评估与演进（规则 → 规则+LLM，用同一场景集对比）。

注意：宁漏勿错。把未预订误判成已预订会错误锁定可调整项；
漏判只是回退到当前行为（多问一句或少个约束）。
"""

import re

from src.state.travel_state import LockedItem, TravelState
from src.state.updates import add_lock

# (kind, 名字提取正则, 说明)
# 正则设计：必须有"动作已完成"的成分（订好/买好/出票/入住确认），
# 与此前 stage_router 里"仅是提到机票"区分开。
_LOCK_RULES: list[tuple[str, str]] = [
    # 航班
    (r"(?:订|买)(?:好|了|完)(?:的)?\s*(?:往返|单程)?(?:机票|航班|飞机票)", "flight"),
    (r"(?:机票|航班)(?:已经|都|也)?\s*(?:订|买)(?:好|了|完)", "flight"),
    # 并列句：'机票和酒店都订好了' —— 动词在末尾，宾语在前且并列
    (r"(?:机票|航班)[^。！？]{0,8}(?:和|、|跟|与)[^。！？]{0,8}(?:酒店|民宿|住宿)[^。！？]{0,6}(?:订|定|买)(?:好|了|完)", "flight"),
    (r"出票(?:成功|了)", "flight"),
    # 酒店（允许动词与名词间有修饰，如"订好了新宿华盛顿酒店"）
    (r"(?:酒店|民宿|住宿|客栈)(?:已经|都|也)?\s*(?:订|定)(?:好|了|完|下)", "hotel"),
    (r"(?:酒店|民宿|住宿|客栈)\s*已\s*(?:订|定)", "hotel"),
    (r"(?:订|定)(?:好|了|完|下)(?:的)?[^。！？]{0,12}?(?:酒店|民宿|住宿|公寓|客栈)", "hotel"),
    # 已订/已定 的短形式
    (r"已\s*(?:订|定)(?:好|了)?[^。！？]{0,12}?(?:酒店|民宿|住宿)", "hotel"),
    (r"已\s*(?:订|买)(?:好|了)?[^。！？]{0,12}?(?:机票|航班)", "flight"),
    # 并列句的酒店侧
    (r"(?:机票|航班)[^。！？]{0,8}(?:和|、|跟|与)[^。！？]{0,8}(?:酒店|民宿|住宿)[^。！？]{0,6}(?:订|定|买)(?:好|了|完)", "hotel"),
    # 火车
    (r"(?:火车票|高铁票|动车票)(?:已经|都|也)?\s*(?:订|买)(?:好|了|完)", "train"),
    (r"(?:已经|都)\s*(?:订|买)(?:好|了)(?:火车票|高铁票|动车票)", "train"),
]

_KIND_LABEL = {"flight": "航班", "hotel": "酒店", "train": "火车票", "date": "日期"}

# 从消息中提取具体名称的辅助模式
_NAME_PATTERNS = {
    "hotel": [
        # 只接受"明确说出名字"的形式；宁可退回类型占位，也不要猜错名字。
        # 猜错的名字会让校验器去匹配一个不存在的对象，产生假失败。
        r"住(?:在|的是|的)\s*([一-龥A-Za-z0-9]{2,12}(?:酒店|民宿|公寓|饭店|客栈))",
        r"(?:订|定)(?:好|了)的\s*([一-龥A-Za-z0-9]{2,12}(?:酒店|民宿|公寓|饭店|客栈))",
    ],
    "flight": [
        r"([一-龥]{2,6}航空|国航|东航|南航|海航|川航|厦航)",
        r"([A-Z]{2}\d{3,4})",  # 航班号 如 CA929
    ],
    "train": [
        r"([GDC]\d{1,4})\s*(?:次)?",  # 车次
    ],
}

# 区域/地名当酒店名时的兜底：用于匹配行程中出现的"新宿"
_AREA_PATTERNS = [
    r"住(?:在|的是)?\s*([一-龥]{2,6}?)(?:区|附近|一带|商圈)",
    r"住(?:在|的是)?\s*([一-龥]{2,6})[，,。\s]",
]


def _extract_name(text: str, kind: str) -> str | None:
    for p in _NAME_PATTERNS.get(kind, []):
        m = re.search(p, text)
        if m:
            return m.group(1) if m.groups() else m.group(0)
    return None


def _extract_area(text: str) -> str | None:
    for p in _AREA_PATTERNS:
        m = re.search(p, text)
        if m and m.group(1):
            return m.group(1)
    return None


def detect_locks(query: str, state: TravelState | None = None) -> list[LockedItem]:
    """从消息中识别已确认的预订项。

    Args:
        query: 用户消息。
        state: 已有状态；用于在未提取到具体名称时沿用既有锁定项的名字。

    Returns:
        识别到的锁定项列表（可能为空）。
    """
    text = query or ""
    found: list[LockedItem] = []
    seen_kinds: set[str] = set()

    for pattern, kind in _LOCK_RULES:
        if kind in seen_kinds:
            continue
        if not re.search(pattern, text):
            continue

        name = _extract_name(text, kind)
        if not name and kind == "hotel":
            area = _extract_area(text)
            if area:
                name = f"{area}住宿"
        if not name:
            # 识别到预订事实但没抽出名称：用类型占位，仍保留锁语义。
            # 校验器据此退化为"按类型存在性"判断（见 checks.check_locked_items），
            # 而不是去匹配一个猜出来的名字。
            name = _KIND_LABEL.get(kind, kind)

        found.append(LockedItem(kind=kind, name=name))
        seen_kinds.add(kind)

    return found


def apply_locks(state: TravelState, query: str) -> list[LockedItem]:
    """识别并把预订写入状态。返回本次新增的锁定项。"""
    locks = detect_locks(query, state)
    added: list[LockedItem] = []
    for li in locks:
        before = len(state.locked_items)
        add_lock(state, li.kind, li.name)
        if len(state.locked_items) > before:
            added.append(li)
    return added
