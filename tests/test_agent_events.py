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
