"""Deterministic guide-search plan used for host-side prefetch."""

from __future__ import annotations

from .intent import GuideQuery

_INTENT_KEYWORDS = (
    "介绍", "怎么玩", "怎么逛", "好玩", "玩什么", "攻略", "拍照", "机位",
    "美食", "好吃", "吃什么", "避雷", "踩坑", "路线", "打卡", "必去",
    "值得去", "景点", "逛", "比较", "对比", "区别", "差异", "哪个更",
    "哪个好", "相比", "特色", "二选一", "选哪个", "推荐",
)


def guide_queries(text: str | None) -> list[GuideQuery]:
    """Return one guide query per mentioned city, capped at three."""
    if not text or not any(token in text for token in _INTENT_KEYWORDS):
        return []
    from .resolver import parse_route

    cities = list(dict.fromkeys(parse_route(text).mentioned))[:3]
    if not cities:
        return []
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
    return [GuideQuery(city=city, topic=topic) for city in cities]
