"""Deterministic guide-intent classification for host prefetch."""

import pytest

from src.agent.guide_intent import guide_intent


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("我没去过成都，介绍一下成都", ("成都", None)),
        ("成都怎么玩", ("成都", None)),
        ("东京怎么玩", ("东京", None)),
        ("成都有哪些拍照机位", ("成都", "拍照")),
        ("成都哪里好吃", ("成都", "美食")),
        ("帮我做个成都三天攻略", ("成都", None)),
        ("我没去过西安，介绍一下西安", ("西安", None)),
        ("我没去过北京，介绍一下北京", ("北京", None)),
        ("大阪有什么景点", ("大阪", None)),
        ("成都到重庆怎么走路线", ("重庆", "路线")),
        ("成都怎么玩才不会踩坑避雷", ("成都", "避雷")),
    ],
)
def test_guide_intent_positives(text, expected):
    assert guide_intent(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "成都到重庆的高铁怎么坐",
        "帮我订成都的酒店",
        "你好",
        "介绍一下这个周末的玩法",
        None,
        "",
    ],
)
def test_guide_intent_negatives(text):
    assert guide_intent(text) is None
