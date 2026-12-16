"""Deterministic guide-search intent used for host-side prefetch."""

from __future__ import annotations

from .resolver import find_mentioned_city

_INTENTS = (
    "介绍", "怎么玩", "怎么逛", "好玩", "玩什么", "攻略", "拍照", "机位",
    "美食", "好吃", "吃什么", "避雷", "踩坑", "路线", "打卡", "必去",
    "值得去", "景点", "逛",
)


def guide_intent(text: str | None) -> tuple[str, str | None] | None:
    """Return ``(city, topic)`` when a guide lookup is warranted."""
    if not text or not any(token in text for token in _INTENTS):
        return None
    city = find_mentioned_city(text)
    if city is None:
        return None
    if any(token in text for token in ("拍照", "机位")):
        topic = "拍照"
    elif any(token in text for token in ("美食", "好吃", "吃什么")):
        topic = "美食"
    elif any(token in text for token in ("避雷", "踩坑")):
        topic = "避雷"
    elif "路线" in text:
        topic = "路线"
    else:
        topic = None
    return city, topic
