# tests/test_tag_mapping.py
from src.providers.tag_mapping import (
    DEFAULT_OSM_TAGS,
    map_interests_to_tags,
    osm_tag_to_category,
)


def test_empty_interests_uses_default():
    assert map_interests_to_tags(None) == DEFAULT_OSM_TAGS
    assert map_interests_to_tags([]) == DEFAULT_OSM_TAGS


def test_food_interests_map_to_amenity():
    assert map_interests_to_tags(["美食"]) == ["amenity=restaurant", "amenity=cafe", "amenity=bar"]
    assert map_interests_to_tags(["喜欢吃"]) == ["amenity=restaurant", "amenity=cafe", "amenity=bar"]


def test_history_interests_map_to_museum():
    tags = map_interests_to_tags(["喜欢历史"])
    assert "tourism=museum" in tags


def test_multiple_interests_dedupe():
    tags = map_interests_to_tags(["美食", "吃", "历史"])
    assert len(tags) == len(set(tags))


def test_unmatched_interests_fall_back_to_default():
    assert map_interests_to_tags(["慢节奏"]) == DEFAULT_OSM_TAGS


def test_osm_tag_to_category():
    assert osm_tag_to_category("tourism=museum") == "历史"
    assert osm_tag_to_category("tourism=viewpoint") == "观景"
    assert osm_tag_to_category("amenity=restaurant") == "美食"
    assert osm_tag_to_category("tourism=attraction") == "景点"
