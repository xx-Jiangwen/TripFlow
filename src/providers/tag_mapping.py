"""interests 自由文本 → OSM 查询条件；OSM tag → 中文 category。"""

DEFAULT_OSM_TAGS = ["tourism=attraction"]

# 中文 interests 子串 → OSM 查询条件。子串匹配（substring match）。
INTEREST_TO_OSM_TAGS: dict[tuple[str, ...], list[str]] = {
    ("美食", "吃", "餐厅", "cafe", "bar"): [
        "amenity=restaurant", "amenity=cafe", "amenity=bar",
    ],
    ("历史", "文化", "博物馆"): ["tourism=museum", "historic=memorial"],
    ("观景", "风景", "view"): ["tourism=viewpoint"],
    ("购物", "shop"): ["shop=*"],
    ("自然", "公园", "休闲"): ["leisure=park", "leisure=garden"],
}


def map_interests_to_tags(interests: list[str] | None) -> list[str]:
    """把自由文本 interests 映射为 OSM 查询条件列表。空/全不命中 → 默认。"""
    if not interests:
        return list(DEFAULT_OSM_TAGS)
    matched: list[str] = []
    for interest in interests:
        lowered = interest.lower()
        for keywords, tags in INTEREST_TO_OSM_TAGS.items():
            if any(kw.lower() in lowered for kw in keywords):
                matched.extend(tags)
    return list(dict.fromkeys(matched)) if matched else list(DEFAULT_OSM_TAGS)


# OSM tag → 中文 category（用于 AttractionResult.category）
TAG_TO_CATEGORY: dict[str, str] = {
    "tourism=museum": "历史",
    "historic=memorial": "历史",
    "tourism=viewpoint": "观景",
    "amenity=restaurant": "美食",
    "amenity=cafe": "美食",
    "amenity=bar": "美食",
    "shop=*": "购物",
    "leisure=park": "自然",
    "leisure=garden": "自然",
    "tourism=attraction": "景点",
}

DEFAULT_RATING = 4.0        # OSM 无真实评分，用缺省值（spec §5，诚实标注"估算"）
DEFAULT_DURATION = 60       # 缺省游览分钟数
CATEGORY_DURATION: dict[str, int] = {
    "历史": 90,
    "观景": 60,
    "美食": 60,
    "购物": 90,
    "自然": 120,
    "景点": 60,
}


def osm_tag_to_category(tag: str) -> str:
    """OSM 查询条件 → 中文 category；未映射则归为"景点"。"""
    return TAG_TO_CATEGORY.get(tag, "景点")
