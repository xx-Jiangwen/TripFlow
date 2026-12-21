from __future__ import annotations

from datetime import date

import pytest

from src.agent.route_intent import parse_request

TODAY = date(2026, 12, 21)


def test_multi_city_request_is_parsed_with_origin_and_total_days():
    parsed = parse_request(
        "10天假期想去北京上海广州，成都出发",
        TODAY,
    )

    assert parsed["destinations"] == ["北京", "上海", "广州"]
    assert parsed["days_total"] == 10
    assert parsed["origin"] == "成都"


def test_city_allocations_are_not_mistaken_for_a_total():
    assert parse_request("北京3天上海2天", TODAY) is None
    assert parse_request("北京 3天 上海 2天 广州 4天", TODAY) is None


def test_route_comparison_requires_two_destinations_and_total_days():
    assert parse_request("北京和上海哪个好玩", TODAY) is None
    assert parse_request("想去北京和上海玩", TODAY) is None
    assert parse_request("10天假期想去北京", TODAY) is None
    assert parse_request("", TODAY) is None


def test_request_can_include_date_and_city_day_splits():
    parsed = parse_request(
        "2027年10月1日出发，共10天，成都出发，北京3天上海3天广州4天",
        TODAY,
    )

    assert parsed["start_date"] == date(2027, 10, 1)
    assert parsed["days_total"] == 10
    assert parsed["days_per_city"] == [3, 3, 4]


def test_city_order_follows_text_not_supported_city_set_order():
    parsed = parse_request("10天时间，广州、北京、上海，从成都出发", TODAY)

    assert parsed["destinations"] == ["广州", "北京", "上海"]
    assert parsed["origin"] == "成都"


@pytest.mark.parametrize(
    "text",
    [
        "北京和上海，3天时间够吗",
        "北京和上海玩3天，哪个更值得",
    ],
)
def test_request_without_origin_is_still_parsed_for_explicit_model_calls(text):
    parsed = parse_request(text, TODAY)

    assert parsed["destinations"] == ["北京", "上海"]
    assert parsed["days_total"] == 3
    assert "origin" not in parsed
