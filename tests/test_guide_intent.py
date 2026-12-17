"""Deterministic multi-city guide-query planning."""

import pytest

from src.agent.guide_intent import guide_queries
from src.agent.intent import GuideQuery


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("成都有哪些拍照机位", [("成都", "拍照")]),
        ("介绍一下成都和杭州", [("成都", None), ("杭州", None)]),
        ("成都和东京哪个好玩", [("成都", None), ("东京", None)]),
        ("成都和东京相比各有什么特色", [("成都", None), ("东京", None)]),
        ("成都和杭州二选一选哪个", [("成都", None), ("杭州", None)]),
        ("我没去过成都，介绍一下成都", [("成都", None)]),
        ("成都怎么玩", [("成都", None)]),
        ("东京怎么玩", [("东京", None)]),
        ("成都哪里好吃", [("成都", "美食")]),
        ("帮我做个成都三天攻略", [("成都", None)]),
        ("我没去过西安，介绍一下西安", [("西安", None)]),
        ("我没去过北京，介绍一下北京", [("北京", None)]),
        ("大阪有什么景点", [("大阪", None)]),
        ("成都到重庆怎么走路线", [("成都", "路线"), ("重庆", "路线")]),
        ("成都怎么玩才不会踩坑避雷", [("成都", "避雷")]),
        ("成都和成都哪个好玩", [("成都", None)]),
    ],
)
def test_guide_queries_positives(text, expected):
    assert guide_queries(text) == [
        GuideQuery(city=city, topic=topic) for city, topic in expected
    ]


def test_guide_queries_caps_at_three_in_first_mention_order():
    assert guide_queries("介绍一下东京、成都、杭州、大阪和京都") == [
        GuideQuery(city="东京"),
        GuideQuery(city="成都"),
        GuideQuery(city="杭州"),
    ]


@pytest.mark.parametrize(
    "text",
    [
        "成都到重庆的高铁怎么坐",
        "帮我订成都的酒店",
        "你好",
        "介绍一下这个周末的玩法",
        "介绍一下火星",
        None,
        "",
    ],
)
def test_guide_queries_negatives(text):
    assert guide_queries(text) == []
