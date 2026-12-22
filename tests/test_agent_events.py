from __future__ import annotations

import pytest

from src.agent.events import normalize_need_input


def test_need_input_defaults_to_text_and_drops_non_text_bounds():
    assert normalize_need_input({
        "question": "想怎么玩？",
        "options": ["经典景点"],
        "field": "route_preferences",
    }) == {
        "question": "想怎么玩？",
        "options": ["经典景点"],
        "field": "route_preferences",
        "input_type": "text",
    }


@pytest.mark.parametrize("input_type", ["date", "date_range"])
def test_dated_need_input_keeps_iso_bounds(input_type):
    payload = {
        "question": "哪天出发？",
        "options": [],
        "field": "route_start_date",
        "input_type": input_type,
        "min": "2026-12-21",
        "max": "2027-12-21",
    }

    assert normalize_need_input(payload) == payload


@pytest.mark.parametrize(
    ("input_type", "bounds"),
    [
        ("date", {}),
        ("date", {"min": "2026-12-21"}),
        ("date_range", {"min": "2026-02-30", "max": "2027-12-21"}),
        ("date_range", {"min": "2027-12-22", "max": "2027-12-21"}),
    ],
)
def test_dated_need_input_rejects_missing_invalid_or_reversed_bounds(input_type, bounds):
    with pytest.raises(ValueError):
        normalize_need_input({
            "question": "哪天出发？",
            "options": [],
            "input_type": input_type,
            **bounds,
        })


def test_unknown_need_input_type_falls_back_to_text():
    assert normalize_need_input({
        "question": "补充信息",
        "input_type": "unsupported",
    })["input_type"] == "text"


def test_party_need_input_normalizes_travelers_and_room_type():
    normalized = normalize_need_input({
        "question": "确认同行人数和房型",
        "options": [],
        "field": "route_party",
        "input_type": "party",
        "travelers": 12,
        "room_type": "套房",
        "min": "2026-01-01",
        "max": "2026-02-01",
    })
    assert normalized == {
        "question": "确认同行人数和房型",
        "options": [],
        "field": "route_party",
        "input_type": "party",
        "travelers": 9,
        "room_type": "套房",
        "max_travelers": 9,
        "room_types": ["大床房", "双床房", "家庭房", "三人间", "套房"],
    }
    defaults = normalize_need_input({
        "question": "确认同行人数和房型",
        "input_type": "party",
        "travelers": "bad",
        "room_type": "亲子房",
    })
    assert defaults["travelers"] == 1
    assert defaults["room_type"] == "亲子房"
    blank = normalize_need_input({
        "question": "确认同行人数和房型",
        "input_type": "party",
        "travelers": 2,
        "room_type": "  ",
    })
    assert blank["room_type"] == "大床房"
    assert normalize_need_input({
        "question": "想怎么玩？",
        "input_type": "text",
        "travelers": 2,
        "room_type": "大床房",
        "max_travelers": 9,
        "room_types": ["大床房"],
    }) == {
        "question": "想怎么玩？",
        "input_type": "text",
    }


def test_text_need_input_keeps_sanitized_option_sources():
    normalized = normalize_need_input({
        "question": "每个城市各玩几天？",
        "options": ["北京 5 天｜慢逛"],
        "field": "route_days_per_city",
        "input_type": "text",
        "travelers": 2,
        "option_sources": [[
            {
                "city": "北京",
                "reason": "慢逛五天",
                "snapshot_date": "2026-12-01",
                "notes": [
                    {
                        "title": "北京笔记",
                        "author": "作者甲",
                        "url": "javascript:alert(1)",
                        "likes": 12,
                        "excerpt": "摘要",
                    },
                    {
                        "title": "无链接笔记",
                        "author": "",
                        "url": "https://example.test/bj",
                        "likes": True,
                        "excerpt": "",
                    },
                ],
            },
            {"city": "上海", "reason": "", "notes": []},
        ], []],
    })
    assert normalized == {
        "question": "每个城市各玩几天？",
        "options": ["北京 5 天｜慢逛"],
        "field": "route_days_per_city",
        "input_type": "text",
        "option_sources": [[
            {
                "city": "北京",
                "reason": "慢逛五天",
                "snapshot_date": "2026-12-01",
                "notes": [
                    {
                        "title": "北京笔记",
                        "author": "作者甲",
                        "url": "",
                        "likes": 12,
                        "excerpt": "摘要",
                    },
                    {
                        "title": "无链接笔记",
                        "author": "",
                        "url": "https://example.test/bj",
                        "likes": 0,
                        "excerpt": "",
                    },
                ],
            },
        ], []],
    }
    party = normalize_need_input({
        "question": "确认同行人数和房型",
        "input_type": "party",
        "option_sources": [[{"city": "北京", "notes": [{"title": "x"}]}]],
    })
    assert "option_sources" not in party
