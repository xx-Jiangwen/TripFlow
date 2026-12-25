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


def test_reported_route_request_keeps_beijing_as_origin_and_play_order_cities():
    parsed = parse_request(
        "1月10日从北京出发，去成都和重庆玩 5 天，先帮我比较怎么走方便",
        TODAY,
    )

    assert parsed["origin"] == "北京"
    assert parsed["destinations"] == ["成都", "重庆"]
    assert parsed["days_total"] == 5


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


def test_two_dates_in_first_request_set_start_end_and_total_days():
    parsed = parse_request(
        "从成都出发，想去杭州、南京、上海玩，2027-10-01出发，2027-10-10返程",
        TODAY,
    )

    assert parsed["origin"] == "成都"
    assert parsed["destinations"] == ["杭州", "南京", "上海"]
    assert parsed["start_date"] == date(2027, 10, 1)
    assert parsed["end_date"] == date(2027, 10, 10)
    assert parsed["days_total"] == 10


def test_chinese_date_pair_and_origin_only_request_are_recognized():
    pair = parse_request(
        "从成都出发，想去杭州、南京，10月1日到10月5日玩一下",
        TODAY,
    )
    assert pair["start_date"] == date(2027, 10, 1)
    assert pair["end_date"] == date(2027, 10, 5)
    assert pair["days_total"] == 5

    no_duration = parse_request(
        "从成都出发，想去杭州、南京、上海玩一下",
        TODAY,
    )
    assert no_duration == {
        "origin": "成都",
        "destinations": ["杭州", "南京", "上海"],
    }


def test_single_date_in_first_request_is_still_the_start_date():
    parsed = parse_request(
        "从成都出发，想去杭州、南京、上海玩一下，2027-10-01出发",
        TODAY,
    )

    assert parsed["start_date"] == date(2027, 10, 1)
    assert "end_date" not in parsed
    assert "days_total" not in parsed


def test_yearless_pair_keeps_departure_and_return_in_the_same_year():
    parsed = parse_request(
        "帮我规划一趟旅行，成都出发，想去北京 上海 广州，12月21号出发，12月30号回来",
        date(2026, 12, 23),
    )

    assert parsed["start_date"] == date(2027, 12, 21)
    assert parsed["end_date"] == date(2027, 12, 30)
    assert parsed["days_total"] == 10
    assert "date_error" not in parsed


@pytest.mark.parametrize(
    "keyword",
    [
        "轻松", "慢游", "慢一点", "不赶", "特种兵", "美食", "吃", "拍照",
        "出片", "人文", "历史", "博物馆", "自然", "山水", "亲子", "带娃",
        "父母", "老人",
    ],
)
def test_first_request_preference_keywords_are_kept_as_user_words(keyword):
    text = f"     想去北京和上海玩10天，{keyword}一点，     "

    parsed = parse_request(text, TODAY)

    assert parsed["preferences"] == text.strip()[:200]


def test_first_request_preferences_are_bounded_to_two_hundred_characters():
    parsed = parse_request(
        "想去北京和上海玩10天，带孩子体验博物馆" + "慢一点" * 100,
        TODAY,
    )

    assert len(parsed["preferences"]) == 200
    assert parsed["preferences"].startswith("想去北京和上海玩10天")


def test_explicit_chinese_year_single_date_keeps_its_year():
    parsed = parse_request(
        "从成都出发，想去杭州、南京、上海玩，2027年12月30日出发，共5天",
        TODAY,
    )

    assert parsed["start_date"] == date(2027, 12, 30)
    assert parsed["days_total"] == 5
    assert "date_error" not in parsed


def test_only_start_date_request_keeps_start_and_asks_for_return():
    from src.agent.route_plan import RouteDraft, next_question

    parsed = parse_request(
        "从成都出发，想去杭州、南京、上海玩，2027-01-10出发",
        TODAY,
    )
    question = next_question(RouteDraft.model_validate(parsed), TODAY)

    assert question is not None
    assert question.kind == "end_date"
    assert question.input_type == "date"
    assert question.question == "哪天返程？"

def test_only_return_date_is_not_treated_as_departure():
    parsed = parse_request(
        "从成都出发，想去杭州、南京、上海玩，2027-01-15返程",
        TODAY,
    )

    assert "start_date" not in parsed
    assert parsed["end_date"] == date(2027, 1, 15)
    assert parsed["date_error"] == "只认出了返程日期 1月15日，还缺出发日期"


def test_only_return_date_with_total_keeps_total_and_waits_for_start():
    parsed = parse_request(
        "从成都出发，想去杭州、南京、上海玩，2027-01-15返程，共5天",
        TODAY,
    )

    assert "start_date" not in parsed
    assert parsed["end_date"] == date(2027, 1, 15)
    assert parsed["days_total"] == 5
    assert parsed["date_error"] == "只认出了返程日期 1月15日，还缺出发日期"


def test_first_request_with_past_dates_reports_actionable_feedback():
    past_start = parse_request(
        "从成都出发，想去杭州、南京、上海玩，2026-12-01出发，共5天",
        TODAY,
    )
    past_pair = parse_request(
        "从成都出发，想去杭州、南京、上海玩，2026-12-01出发，2026-12-05返程",
        TODAY,
    )

    assert past_start["start_date"] == date(2026, 12, 1)
    assert past_start["date_error"] == "出发日期不能早于今天"
    assert past_pair["start_date"] == date(2026, 12, 1)
    assert past_pair["days_total"] == 5
    assert past_pair["date_error"] == "出发日期不能早于今天"


def test_reversed_date_pair_is_rejected_without_negative_total():
    parsed = parse_request(
        "从成都出发，想去杭州、南京、上海玩，2027-01-15出发，2027-01-10返程",
        TODAY,
    )

    assert parsed["start_date"] == date(2027, 1, 15)
    assert "end_date" not in parsed
    assert "days_total" not in parsed
    assert parsed["date_error"] == "返程日期不能早于出发日期"


def test_over_30_day_pair_is_rejected_with_feedback():
    parsed = parse_request(
        "从成都出发，想去杭州、南京、上海玩，2027-01-01出发，2027-02-15返程",
        TODAY,
    )

    assert parsed["days_total"] == 46
    assert "超过了 30 天，请缩短" in parsed["date_error"]


@pytest.mark.parametrize(
    ("text", "expected_error", "expected_date_key", "expected_date"),
    [
        (
            "从成都出发，想去杭州、南京、上海玩，2027-02-30出发，共5天",
            "「2027-02-30」不是有效日期，请重新输入",
            "start_date",
            None,
        ),
        (
            "从成都出发，想去杭州、南京、上海玩，2027-01-10出发，2027-02-30返程，共5天",
            "「2027-02-30」不是有效日期，请重新输入",
            "start_date",
            date(2027, 1, 10),
        ),
        (
            "从成都出发，想去杭州、南京、上海玩，2027-02-30出发，2027-03-02返程",
            "「2027-02-30」不是有效日期，请重新输入",
            "end_date",
            date(2027, 3, 2),
        ),
    ],
)
def test_first_request_with_one_invalid_date_reports_the_bad_token(
    text, expected_error, expected_date_key, expected_date,
):
    parsed = parse_request(text, TODAY)

    assert parsed["date_error"] == expected_error
    if expected_date is None:
        assert expected_date_key not in parsed
    else:
        assert parsed[expected_date_key] == expected_date


def test_first_request_with_valid_start_and_invalid_return_keeps_start_only():
    parsed = parse_request(
        "从成都出发，想去杭州、南京、上海玩，2027-01-10出发，2027-02-30返程，共5天",
        TODAY,
    )

    assert parsed["start_date"] == date(2027, 1, 10)
    assert "days_total" not in parsed
    assert parsed["date_error"] == "「2027-02-30」不是有效日期，请重新输入"


def test_conflicting_province_destination_is_reported_not_silently_accepted():
    parsed = parse_request(
        "从北京出发，想去浙江省上海市和成都玩5天",
        TODAY,
    )

    assert parsed["origin"] == "北京"
    assert parsed["destinations"] == ["成都"]
    assert "上海" not in parsed["destinations"]
    assert parsed["destination_error"] == (
        "暂不支持「浙江省上海市」作为目的地，请换一个城市"
    )
    assert "days_per_city" not in parsed


def test_invalid_province_city_query_is_not_dropped_as_unrelated():
    parsed = parse_request("想去浙江省上海市和成都", TODAY)

    assert parsed["destinations"] == ["成都"]
    assert parsed["destination_error"] == (
        "暂不支持「浙江省上海市」作为目的地，请换一个城市"
    )
