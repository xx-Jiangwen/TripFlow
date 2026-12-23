from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from src.agent.route_plan import (
    RouteCandidate,
    RouteDraft,
    RouteLeg,
    RouteQueryResult,
    RouteStay,
    build_candidates,
    check_date_answer,
    next_question,
    parse_answer,
    parse_date_pair,
    parse_days_per_city,
    parse_party_answer,
    propose_splits,
    query_plan,
    rank,
    route_digest,
)

TODAY = date(2026, 9, 30)


def _draft(**overrides) -> RouteDraft:
    values = {
        "origin": "成都",
        "destinations": ["北京", "上海", "广州"],
        "days_total": 10,
        "start_date": date(2026, 10, 1),
        "preferences": "经典景点",
        "days_per_city": [3, 3, 4],
    }
    values.update(overrides)
    return RouteDraft(**values)


def test_draft_normalizes_cities_deduplicates_and_records_origin_removal():
    draft = RouteDraft(
        origin=" 成都市 ",
        destinations=["北京市", "上海", "北京", "成都", " 广州市 "],
    )

    assert draft.origin == "成都"
    assert draft.destinations == ["北京", "上海", "广州"]
    assert "成都" in draft.notes[0]


@pytest.mark.parametrize(
    "days",
    [
        ["3", "3", "4"],
        [3, 0, 4],
        [True, 3, 4],
        [3, 3],
    ],
)
def test_draft_rejects_invalid_days_per_city(days):
    with pytest.raises(ValidationError):
        _draft(days_per_city=days)


def test_three_city_ten_day_route_dates_and_last_stay():
    candidate = build_candidates(_draft(order=["北京", "上海", "广州"]))[0]

    assert [(leg.origin, leg.dest, leg.date) for leg in candidate.legs] == [
        ("成都", "北京", "2026-10-01"),
        ("北京", "上海", "2026-10-04"),
        ("上海", "广州", "2026-10-07"),
        ("广州", "成都", "2026-10-10"),
    ]
    assert sum(stay.nights for stay in candidate.stays) == 9
    assert [(stay.checkin, stay.checkout, stay.nights) for stay in candidate.stays] == [
        ("2026-10-01", "2026-10-04", 3),
        ("2026-10-04", "2026-10-07", 3),
        ("2026-10-07", "2026-10-10", 3),
    ]


def test_candidate_counts_and_non_returning_last_stay():
    assert len(build_candidates(_draft())) == 6
    assert len(build_candidates(_draft(order=["广州", "北京", "上海"]))) == 1
    no_return = build_candidates(_draft(return_to_origin=False))[0]
    assert len(no_return.legs) == 3
    assert no_return.stays[-1].nights == 4
    assert no_return.stays[-1].checkout == "2026-10-11"


@pytest.mark.parametrize(
    "order",
    [
        ["北京"],
        ["北京", "上海", "深圳"],
        ["北京", "上海", "北京"],
    ],
)
def test_invalid_order_is_dropped_with_note_and_all_permutations_survive(order):
    draft = _draft(order=order)

    assert draft.order is None
    assert any("无效的游玩顺序" in note for note in draft.notes)
    candidates = build_candidates(draft)
    assert len(candidates) == 6
    assert all(set(candidate.order) == {"北京", "上海", "广州"} for candidate in candidates)


def test_query_plan_deduplicates_flight_and_required_hotel_keys():
    plan = query_plan(build_candidates(_draft()))

    assert len(plan.flights) == 18
    assert len(plan.flights) == len(set(plan.flights))
    # The 3/3/4 order convention gives 4 Beijing, 4 Shanghai, and 3 Guangzhou
    # date intervals once identical queries are collapsed.
    assert len(plan.hotels) == 11
    assert len(plan.hotels) == len(set(plan.hotels))
    assert not any(key[1] == key[2] for key in plan.hotels)


def test_zero_night_stay_is_not_queried():
    draft = _draft(destinations=["北京", "上海"], days_total=2, days_per_city=[1, 1])
    candidates = build_candidates(draft)
    plan = query_plan(candidates)
    zero = next(
        stay
        for candidate in candidates
        if candidate.order == ["北京", "上海"]
        for stay in candidate.stays
        if stay.nights == 0
    )
    assert zero.checkin == zero.checkout == "2026-10-02"
    assert (zero.city, zero.checkin, zero.checkout) not in plan.hotels


def test_next_question_order_and_messages():
    assert next_question(RouteDraft(), TODAY).kind == "origin"
    assert next_question(RouteDraft(origin="成都"), TODAY).kind == "destinations"
    too_many = RouteDraft(origin="成都", destinations=["北京", "上海", "广州", "深圳"])
    assert next_question(too_many, TODAY).kind == "too_many"
    missing_dates = next_question(
        RouteDraft(origin="成都", destinations=["北京", "上海"]), TODAY,
    )
    assert missing_dates.kind == "date_range"
    assert missing_dates.question == "哪天出发、哪天返程？"
    assert missing_dates.input_type == "date_range"
    assert missing_dates.min == "2026-09-30"
    assert missing_dates.max == "2027-09-30"
    missing_start = next_question(
        RouteDraft(
            origin="成都", destinations=["北京", "上海"], days_total=5,
        ),
        TODAY,
    )
    assert missing_start.kind == "start_date"
    assert missing_start.question == "哪天出发？"
    assert missing_start.input_type == "date"
    missing_end = next_question(
        RouteDraft(
            origin="成都",
            destinations=["北京", "上海"],
            start_date=date(2026, 10, 1),
        ),
        TODAY,
    )
    assert missing_end.kind == "end_date"
    assert missing_end.question == "哪天返程？"
    assert missing_end.input_type == "date"
    too_few = next_question(
        RouteDraft(
            origin="成都",
            destinations=["北京", "上海"],
            days_total=1,
            start_date=date(2026, 10, 1),
        ),
        TODAY,
    )
    assert too_few.kind == "too_few_days"
    assert too_few.question == "只有 1 天，不够每个城市至少 1 天，要玩几天？"
    assert "N−1 晚" not in too_few.question
    expired_start = next_question(
        RouteDraft(
            origin="成都", destinations=["北京", "上海"], days_total=3,
            start_date=date(2026, 9, 29),
        ),
        TODAY,
    )
    assert expired_start.kind == "start_date"
    assert expired_start.input_type == "date"
    split = next_question(
        RouteDraft(
            origin="成都", destinations=["北京", "上海", "广州"],
            days_total=10, start_date=date(2026, 10, 1),
            preferences="经典景点",
        ),
        TODAY,
    )
    assert split.kind == "days_per_city"
    assert split.question == "每个城市各玩几天？"
    assert "N−1 晚" not in split.question
    assert split.options[0] == "北京 3 天 · 上海 3 天 · 广州 4 天"
    mismatch = next_question(
        _draft(days_per_city=[3, 3, 2]),
        TODAY,
    )
    assert mismatch.kind == "days_mismatch"
    assert mismatch.options == [
        "按 10 天｜请重新分配",
        "按 8 天｜把总天数改成 8 天",
    ]
    assert next_question(_draft(), TODAY) is None


def test_preferences_are_asked_before_split_and_answers_keep_the_option_label():
    draft = RouteDraft(
        origin="成都",
        destinations=["北京", "上海", "广州"],
        days_total=10,
        start_date=date(2026, 10, 1),
    )
    question = next_question(draft, TODAY)

    assert question.kind == "preferences"
    assert question.question == "这次更想怎么玩？"
    assert question.input_type == "text"
    assert question.options == [
        "经典景点｜第一次去，标志性景点都想看",
        "美食优先｜吃和逛并重",
        "轻松慢游｜少赶路，多留白",
        "人文历史｜博物馆、古迹、老街",
        "自然风光｜山水、公园、徒步",
        "拍照出片｜机位、观景、夜景",
    ]
    assert parse_answer(
        draft.model_copy(update={"pending": "preferences"}),
        question.options[1],
        TODAY,
    ) == {"preferences": "美食优先"}
    assert parse_answer(
        draft.model_copy(update={"pending": "preferences"}),
        "  孩子喜欢动物，节奏慢一点  ",
        TODAY,
    ) == {"preferences": "孩子喜欢动物，节奏慢一点"}
    assert parse_answer(
        draft.model_copy(update={"pending": "preferences"}),
        "｜只有说明",
        TODAY,
    ) is None

    with_preference = draft.model_copy(update={"preferences": "美食优先"})
    assert next_question(with_preference, TODAY).kind == "days_per_city"


def test_preferences_free_text_date_change_updates_dates_and_recalculates_days():
    today = date(2026, 12, 23)
    draft = RouteDraft(
        origin="成都",
        destinations=["北京", "上海", "广州"],
        days_total=10,
        start_date=date(2027, 12, 21),
        pending="preferences",
    )
    answer = parse_answer(draft, "等等我要改成29号回来", today)

    assert answer is not None
    assert answer["start_date"] == date(2027, 12, 21)
    assert answer["end_date"] == date(2027, 12, 29)
    assert answer["days_total"] == 9
    assert answer["answer_feedback"] == "已把返程日期改为 2027年12月29日，行程共 9 天"
    assert "preferences" not in answer
    merged = RouteDraft.model_validate({
        **draft.model_dump(mode="json"),
        "pending": None,
        "start_date": answer["start_date"],
        "end_date": answer["end_date"],
        "days_total": answer["days_total"],
    })
    assert merged.end_date == date(2027, 12, 29)
    assert merged.days_total == 9
    question = next_question(merged, today)
    assert question is not None
    assert question.kind == "preferences"

    start_change = parse_answer(draft, "改成25号出发", today)
    assert start_change is not None
    assert start_change["start_date"] == date(2027, 12, 25)
    assert start_change["end_date"] == date(2027, 12, 30)
    assert start_change["days_total"] == 6
    assert start_change["answer_feedback"] == "已把出发日期改为 2027年12月25日，行程共 6 天"

    cross_year = parse_answer(draft, "改成1月2号回来", today)
    assert cross_year is not None
    assert cross_year["end_date"] == date(2028, 1, 2)
    assert cross_year["days_total"] == 13

    both = parse_answer(draft, "改成25号出发，29号回来", today)
    assert both is not None
    assert both["start_date"] == date(2027, 12, 25)
    assert both["end_date"] == date(2027, 12, 29)
    assert both["days_total"] == 5


@pytest.mark.parametrize(
    ("text", "feedback"),
    [
        ("改成2月30号回来", "「2月30号」不是有效日期，请重新输入"),
        ("改成20号回来", "返程日期不能早于出发日期"),
        (
            "改成2月20号回来",
            "从 2027-12-21 到 2028-02-20 是 62 天，超过了 30 天，请缩短",
        ),
        (
            "改成29号",
            "没认出要改出发日期还是返程日期，请重新输入，"
            "例如「改成29号回来」或「改成25号出发」",
        ),
    ],
)
def test_invalid_date_change_from_preferences_is_not_saved_as_preference(text, feedback):
    draft = RouteDraft(
        origin="成都",
        destinations=["北京", "上海", "广州"],
        days_total=10,
        start_date=date(2027, 12, 21),
        pending="preferences",
    )

    assert parse_answer(draft, text, date(2026, 12, 23)) is None
    checked = check_date_answer(draft, text, date(2026, 12, 23))
    assert checked is not None
    assert checked.answer is None
    assert checked.feedback == feedback


def test_preferences_without_date_change_intent_still_keep_free_text():
    draft = RouteDraft(
        origin="成都",
        destinations=["北京", "上海", "广州"],
        days_total=10,
        start_date=date(2027, 12, 21),
        pending="preferences",
    )

    assert parse_answer(draft, "11号公路拍照", date(2026, 12, 23)) == {
        "preferences": "11号公路拍照",
    }
    assert parse_answer(draft, "孩子喜欢动物，节奏慢一点", date(2026, 12, 23)) == {
        "preferences": "孩子喜欢动物，节奏慢一点",
    }


def test_days_and_travelers_boundaries_are_validated():
    assert next_question(
        _draft(days_total=31, days_per_city=None),
        TODAY,
    ).kind == "end_date"
    thirty_days = _draft(days_total=30, days_per_city=[10, 10, 10])
    assert next_question(thirty_days, TODAY) is None
    assert RouteDraft(travelers=1).travelers == 1
    assert RouteDraft(travelers=9).travelers == 9
    for travelers in (0, 10):
        with pytest.raises(ValidationError):
            RouteDraft(travelers=travelers)


def test_propose_splits_is_bounded_distinct_and_single_city_safe():
    assert propose_splits(["北京"], 10) == [[10]]
    assert propose_splits(["北京", "上海", "广州"], 10) == [[3, 3, 4], [4, 3, 3]]
    assert propose_splits(["北京", "上海", "广州"], 11) == [
        [3, 3, 5], [5, 3, 3], [4, 4, 3],
    ]
    assert propose_splits(["北京", "上海"], 1) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("北京3天 上海三天 广州4天", [3, 3, 4]),
        ("北京：3天 · 上海市 3天 · 广州 4天", [3, 3, 4]),
        ("3 3 4", [3, 3, 4]),
        ("3/3/4", [3, 3, 4]),
        ("3、3、4", [3, 3, 4]),
        ("北京 3 天 · 上海 3 天 · 广州 4 天", [3, 3, 4]),
        ("北京玩3天上海住2天广州停留5天", [3, 2, 5]),
        ("北京待3天上海游2天广州逛5天", [3, 2, 5]),
        ("北京留3天上海计划2天广州去5天", [3, 2, 5]),
    ],
)
def test_parse_days_per_city_supported_forms(text, expected):
    assert parse_days_per_city(text, ["北京", "上海", "广州"]) == expected


@pytest.mark.parametrize("text", ["", "北京3天上海3天", "3 3", "北京0天上海3天广州7天"])
def test_parse_days_per_city_rejects_incomplete_or_invalid(text):
    assert parse_days_per_city(text, ["北京", "上海", "广州"]) is None


def test_parse_answer_covers_city_day_date_and_mismatch_choices():
    assert parse_answer(
        RouteDraft(pending="origin"), "从成都出发", TODAY,
    ) == {"origin": "成都"}
    assert parse_answer(
        RouteDraft(pending="destinations"), "北京、上海、广州", TODAY,
    ) == {"destinations": ["北京", "上海", "广州"]}
    assert parse_answer(
        RouteDraft(pending="days_total"), "一共10天", TODAY,
    ) == {"days_total": 10}
    assert parse_answer(
        RouteDraft(pending="days_total"), "5", TODAY,
    ) == {"days_total": 5}
    assert parse_answer(
        RouteDraft(pending="too_few_days"), "五", TODAY,
    ) == {"days_total": 5}
    assert parse_answer(
        RouteDraft(pending="start_date"), "10月1日", TODAY,
    ) == {"start_date": date(2026, 10, 1)}
    assert parse_answer(
        RouteDraft(pending="start_date"), "昨天", TODAY,
    ) is None
    assert "出发日期不能早于今天" in (
        check_date_answer(
            RouteDraft(pending="start_date"), "2026-09-29", TODAY,
        ).feedback or ""
    )
    assert parse_answer(
        RouteDraft(
            destinations=["北京", "上海", "广州"], pending="days_per_city",
        ),
        "3 3 4",
        TODAY,
    ) == {"days_per_city": [3, 3, 4]}
    long_evidence = "；".join([
        "北京：故宫和长城集中，建议慢游并多留一天",
        "上海：交通方便，适合短暂停留",
        "广州：街巷和美食丰富，最后一天返程",
    ] * 4)
    assert len(long_evidence) > 160
    assert parse_answer(
        RouteDraft(
            destinations=["北京", "上海", "广州"], pending="days_per_city",
        ),
        f"北京 3 天 · 上海 3 天 · 广州 4 天｜{long_evidence}",
        TODAY,
    ) == {"days_per_city": [3, 3, 4]}
    mismatch = _draft(days_per_city=[3, 3, 2], pending="days_mismatch")
    assert parse_answer(mismatch, "按 10 天｜请重新分配", TODAY) == {
        "days_per_city": None,
    }
    assert parse_answer(mismatch, "按8天", TODAY) == {"days_total": 8}


def test_parse_end_date_and_date_range_write_end_and_total():
    end_draft = RouteDraft(
        origin="成都",
        destinations=["北京", "上海", "广州"],
        start_date=date(2026, 10, 1),
        pending="end_date",
    )
    assert parse_answer(end_draft, "10月10日", TODAY) == {
        "end_date": date(2026, 10, 10),
        "days_total": 10,
    }

    range_draft = RouteDraft(
        origin="成都",
        destinations=["北京", "上海", "广州"],
        pending="date_range",
    )
    assert parse_answer(range_draft, "2026-10-01 到 2026-10-10", TODAY) == {
        "start_date": date(2026, 10, 1),
        "end_date": date(2026, 10, 10),
        "days_total": 10,
    }
    assert parse_answer(range_draft, "10月1日出发，10月10日返程", TODAY) == {
        "start_date": date(2026, 10, 1),
        "end_date": date(2026, 10, 10),
        "days_total": 10,
    }


@pytest.mark.parametrize(
    ("text", "start", "end", "total"),
    [
        ("明天到后天", date(2026, 10, 1), date(2026, 10, 2), 2),
        ("1月15日到1月24日", date(2027, 1, 15), date(2027, 1, 24), 10),
        (
            "2027-01-15 至 2027-01-24",
            date(2027, 1, 15),
            date(2027, 1, 24),
            10,
        ),
    ],
)
def test_date_range_answer_parses_each_side_with_relative_dates(
    text, start, end, total,
):
    draft = RouteDraft(
        origin="成都",
        destinations=["北京", "上海"],
        pending="date_range",
    )

    assert parse_answer(draft, text, TODAY) == {
        "start_date": start,
        "end_date": end,
        "days_total": total,
    }


@pytest.mark.parametrize(
    ("text", "start", "end", "total"),
    [
        (
            "下周五出发，下周日回",
            date(2027, 1, 1),
            date(2027, 1, 3),
            3,
        ),
        (
            "明天去，后天回",
            date(2026, 12, 23),
            date(2026, 12, 24),
            2,
        ),
        (
            "下周五出发，1月15日回",
            date(2027, 1, 1),
            date(2027, 1, 15),
            15,
        ),
    ],
)
def test_date_range_answer_recognizes_segmented_relative_dates(
    text, start, end, total,
):
    draft = RouteDraft(
        origin="成都",
        destinations=["北京", "上海"],
        pending="date_range",
    )

    assert parse_answer(draft, text, date(2026, 12, 22)) == {
        "start_date": start,
        "end_date": end,
        "days_total": total,
    }


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("2026-10-02 至 2026-10-01", "返程日期不能早于出发日期"),
        ("2026-10-01 至 2026-11-01", "从 2026-10-01 到 2026-11-01 是 32 天，超过了 30 天，请缩短"),
        ("2026-10-01 至 2026-10-02", "不够每城 1 天"),
        ("2026-09-01 至 2026-09-05", "出发日期不能早于今天"),
        ("2026-09-29 至 2026-10-05", "出发日期不能早于今天"),
    ],
)
def test_bad_date_range_is_rejected_with_actionable_feedback(text, reason):
    draft = RouteDraft(
        origin="成都",
        destinations=["北京", "上海", "广州"],
        pending="date_range",
    )

    assert parse_answer(draft, text, TODAY) is None
    checked = check_date_answer(draft, text, TODAY)
    assert checked is not None
    assert reason in (checked.feedback or "")


def test_bad_end_date_and_incomplete_range_are_rejected():
    end_draft = RouteDraft(
        origin="成都",
        destinations=["北京", "上海"],
        start_date=date(2026, 10, 1),
        pending="end_date",
    )
    assert parse_answer(end_draft, "2026-09-30", TODAY) is None
    assert "返程日期不能早于出发日期" in (
        check_date_answer(end_draft, "2026-09-30", TODAY).feedback or ""
    )
    assert parse_answer(end_draft, "2026-10-31", TODAY) is None
    assert "超过了 30 天，请缩短" in (
        check_date_answer(end_draft, "2026-10-31", TODAY).feedback or ""
    )
    range_draft = RouteDraft(
        origin="成都",
        destinations=["北京", "上海"],
        pending="date_range",
    )
    assert parse_answer(range_draft, "2026-10-01", TODAY) is None
    assert check_date_answer(range_draft, "2026-10-01", TODAY).feedback == (
        "只认出了出发日期 10月1日，还缺返程日期"
    )
    assert parse_answer(range_draft, "明天到再看时间", TODAY) is None
    assert check_date_answer(range_draft, "明天到再看时间", TODAY).feedback == (
        "只认出了出发日期 10月1日，还缺返程日期"
    )


@pytest.mark.parametrize(
    ("pending", "text", "expected"),
    [
        (
            "date_range",
            "12月22号出发 32号回来",
            "「32号」不是有效日期，请重新输入",
        ),
        ("date_range", "2月30日出发 3月2日回来", "「2月30日」不是有效日期，请重新输入"),
        ("start_date", "32号", "「32号」不是有效日期，请重新输入"),
        ("end_date", "2026-02-30", "「2026-02-30」不是有效日期，请重新输入"),
    ],
)
def test_invalid_date_tokens_are_named_in_feedback(pending, text, expected):
    draft = RouteDraft(
        origin="成都",
        destinations=["北京", "上海"],
        start_date=date(2026, 10, 5) if pending == "end_date" else None,
        pending=pending,
    )

    assert parse_answer(draft, text, TODAY) is None
    assert check_date_answer(draft, text, TODAY).feedback == expected


def test_single_return_date_identifies_the_missing_departure_date():
    draft = RouteDraft(
        origin="成都",
        destinations=["北京", "上海"],
        pending="date_range",
    )

    assert check_date_answer(
        draft,
        "还没想好出发，明天回",
        TODAY,
    ).feedback == "只认出了返程日期 10月1日，还缺出发日期"


@pytest.mark.parametrize(
    ("draft", "kind", "feedback"),
    [
        (
            RouteDraft(answer_error="没认出出发城市，请直接输入城市名"),
            "origin",
            "没认出出发城市，请直接输入城市名",
        ),
        (
            RouteDraft(
                origin="成都",
                answer_error="没认出目的地城市，请直接输入城市名",
            ),
            "destinations",
            "没认出目的地城市，请直接输入城市名",
        ),
        (
            RouteDraft(
                origin="成都",
                destinations=["北京"],
                days_total=5,
                start_date=date(2026, 10, 1),
                preferences="经典景点",
                answer_error="没认出每个城市各玩几天，请点上面的选项",
            ),
            "days_per_city",
            "没认出每个城市各玩几天，请点上面的选项",
        ),
        (
            RouteDraft(
                origin="成都",
                destinations=["北京"],
                days_total=5,
                start_date=date(2026, 10, 1),
                preferences="经典景点",
                days_per_city=[3],
                answer_error="没认出要按几天分配，请点上面的选项",
            ),
            "days_mismatch",
            "没认出要按几天分配，请点上面的选项",
        ),
    ],
)
def test_answer_error_is_shown_on_the_same_non_date_question(draft, kind, feedback):
    question = next_question(draft, TODAY)

    assert question is not None
    assert question.kind == kind
    assert question.question.endswith(feedback + "。")
    assert "请重新选择" not in question.question


@pytest.mark.parametrize(
    ("pending", "feedback", "expected_prefix"),
    [
        (
            "date_range",
            "没认出出发和返程日期，请按「1月10日出发，1月15日返程」输入或用日历选择",
            "哪天出发、哪天返程？",
        ),
        (
            "start_date",
            "没认出出发日期，请按「1月10日」输入或用日历选择",
            "哪天出发？",
        ),
        (
            "end_date",
            "没认出返程日期，请按「1月15日」输入或用日历选择",
            "哪天返程？",
        ),
        (
            "date_range",
            "日期格式不对，请重新输入",
            "哪天出发、哪天返程？",
        ),
    ],
)
def test_actionable_date_feedback_is_not_followed_by_a_duplicate_retry_prompt(
    pending, feedback, expected_prefix,
):
    draft = RouteDraft(
        origin="成都",
        destinations=["北京"],
        days_total=2 if pending == "start_date" else None,
        start_date=date(2026, 10, 1) if pending == "end_date" else None,
        pending=pending,
        date_error=feedback,
    )

    question = next_question(draft, TODAY)

    assert question is not None
    assert question.kind == pending
    assert question.question == f"{expected_prefix}{feedback}。"
    assert "请重新选择" not in question.question


def test_existing_date_feedback_keeps_the_standard_retry_suffix():
    missing_side = next_question(
        RouteDraft(
            origin="成都",
            destinations=["北京"],
            pending="date_range",
            date_error="请同时提供出发和返程日期",
        ),
        TODAY,
    )
    backwards = next_question(
        RouteDraft(
            origin="成都",
            destinations=["北京"],
            start_date=date(2026, 10, 1),
            pending="end_date",
            date_error="返程日期不能早于出发日期",
        ),
        TODAY,
    )

    assert missing_side is not None
    assert missing_side.question == (
        "哪天出发、哪天返程？请同时提供出发和返程日期，请重新选择。"
    )
    assert backwards is not None
    assert backwards.question == (
        "哪天返程？返程日期不能早于出发日期，请重新选择。"
    )


def test_a_range_shorter_than_the_city_count_moves_to_too_few_days():
    draft = RouteDraft(
        origin="成都",
        destinations=["北京", "上海", "广州"],
        pending="date_range",
    )
    checked = check_date_answer(draft, "2026-10-01 至 2026-10-02", TODAY)

    assert checked is not None and checked.partial is not None
    retry = draft.model_copy(update=checked.partial)
    question = next_question(retry, TODAY)

    assert question.kind == "too_few_days"
    assert "不够每城 1 天" in question.question


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2026-10-01 至 2026-10-08", (date(2026, 10, 1), date(2026, 10, 8))),
        ("10月1日去，10月8日回", (date(2026, 10, 1), date(2026, 10, 8))),
        ("12月28日到1月3日", (date(2026, 12, 28), date(2027, 1, 3))),
    ],
)
def test_parse_date_pair_preserves_text_order_and_rolls_year_forward(text, expected):
    assert parse_date_pair(text, TODAY) == expected


def test_parse_date_pair_requires_two_dates():
    assert parse_date_pair("2026-10-01 出发", TODAY) is None


def test_parse_date_pair_rolls_both_yearless_dates_forward_together():
    late_today = date(2026, 12, 23)
    assert parse_date_pair(
        "12月21号出发，12月30号回来", late_today,
    ) == (date(2027, 12, 21), date(2027, 12, 30))
    draft = RouteDraft(
        origin="成都",
        destinations=["北京", "上海", "广州"],
        days_total=10,
        start_date=date(2027, 12, 21),
        end_date=date(2027, 12, 30),
    )
    assert next_question(draft, late_today).kind == "preferences"


def test_rank_puts_complete_routes_first_and_never_prices_missing_as_zero():
    first = RouteCandidate(
        index=0,
        order=["北京", "上海"],
        legs=[
            RouteLeg(key="a", origin="成都", dest="北京", date="2026-10-01"),
            RouteLeg(key="b", origin="北京", dest="上海", date="2026-10-03"),
        ],
        stays=[RouteStay(
            city="北京", checkin="2026-10-01", checkout="2026-10-03", nights=2,
        )],
    )
    second = first.model_copy(deep=True)
    second.index = 1
    first_results = {
        ("成都", "北京", "2026-10-01"): RouteQueryResult(price_cny=500),
        ("北京", "上海", "2026-10-03"): RouteQueryResult(price_cny=400),
        ("北京", "2026-10-01", "2026-10-03"): RouteQueryResult(price_cny=300),
    }
    second_results = {
        **first_results,
        ("北京", "上海", "2026-10-03"): RouteQueryResult(
            status="error", message="查询失败",
        ),
    }

    incomplete = rank([second], second_results)[0]
    assert incomplete.complete is False
    assert incomplete.total_cny is None
    assert incomplete.partial_cny == 500 + 300 * 2
    assert incomplete.missing == ["b"]

    ordered = rank([second, first], {})
    assert all(not route.complete for route in ordered)
    assert [route.index for route in ordered] == [0, 1]

    both = rank([first], first_results)
    assert both[0].complete and both[0].total_cny == 1500
    incomplete_other = first.model_copy(deep=True)
    incomplete_other.index = 2
    incomplete_other.legs[1] = RouteLeg(
        key="c", origin="北京", dest="广州", date="2026-10-03",
    )
    mixed = rank([incomplete_other, first.model_copy(deep=True)], first_results)
    assert [item.complete for item in mixed] == [True, False]


def test_rank_complete_price_ordering_missing_last_and_ties_use_index():
    base = RouteCandidate(
        index=0,
        order=["北京"],
        legs=[RouteLeg(key="a", origin="成都", dest="北京", date="2026-10-01")],
        stays=[RouteStay(
            city="北京", checkin="2026-10-01", checkout="2026-10-02", nights=1,
        )],
    )
    cheap = base.model_copy(deep=True)
    cheap.index = 1
    expensive = base.model_copy(deep=True)
    expensive.index = 2
    expensive.legs[0].date = "2026-10-02"
    expensive.stays[0].checkin = "2026-10-02"
    expensive.stays[0].checkout = "2026-10-03"
    missing = base.model_copy(deep=True)
    missing.index = 3
    results = {
        ("成都", "北京", "2026-10-01"): RouteQueryResult(price_cny=500),
        ("成都", "北京", "2026-10-02"): RouteQueryResult(price_cny=900),
        ("北京", "2026-10-01", "2026-10-02"): RouteQueryResult(price_cny=300),
        ("北京", "2026-10-02", "2026-10-03"): RouteQueryResult(price_cny=300),
    }
    assert [route.index for route in rank([expensive, cheap], results)] == [1, 2]

    results_missing = dict(results)
    results_missing[("成都", "北京", "2026-10-01")] = RouteQueryResult(
        status="empty", message="未查到航班",
    )
    ordered = rank([missing, expensive], results_missing)
    assert ordered[0].index == 2 and ordered[0].complete
    assert ordered[-1].index == 3
    assert ordered[-1].total_cny is None
    assert ordered[-1].partial_cny == 300


def test_rank_keeps_index_order_and_withholds_labels_while_queries_are_pending():
    cheap = RouteCandidate(
        index=2,
        order=["北京"],
        legs=[RouteLeg(key="a", origin="成都", dest="北京", date="2026-10-01")],
    )
    expensive = RouteCandidate(
        index=1,
        order=["北京"],
        legs=[RouteLeg(key="b", origin="成都", dest="北京", date="2026-10-02")],
    )
    results = {
        ("成都", "北京", "2026-10-01"): RouteQueryResult(price_cny=500),
        ("成都", "北京", "2026-10-02"): RouteQueryResult(price_cny=900),
    }

    final = rank([cheap, expensive], results)
    assert [route.index for route in final] == [2, 1]
    assert [route.rank for route in final] == [1, 2]

    pending = rank(
        [cheap, expensive],
        results,
        pending={("flight", "成都", "北京", "2026-10-02")},
    )
    assert [route.index for route in pending] == [1, 2]
    assert [route.rank for route in pending] == [None, None]


def test_route_digest_lists_every_route_and_guide_within_limit():
    routes = build_candidates(_draft(order=["北京", "上海", "广州"]))
    results = {
        (leg.origin, leg.dest, leg.date): RouteQueryResult(price_cny=500)
        for leg in routes[0].legs
    }
    results.update({
        (stay.city, stay.checkin, stay.checkout): RouteQueryResult(price_cny=300)
        for stay in routes[0].stays
    })
    ranked = rank(routes, results)
    guides = [
        {
            "city": "北京",
            "status": "ok",
            "notes": [{"title": "笔记" * 500, "author": "作者"}],
        },
        {"city": "上海", "status": "empty", "notes": []},
        {"city": "广州", "status": "empty", "notes": []},
    ]

    digest = route_digest(_draft(), ranked, guides)

    assert len(digest) <= 1800
    assert digest.endswith("卡片已展示明细，不要逐条复述；攻略只能引用返回的笔记。")
    assert "暂无采集攻略" in digest or "上海" in digest


def test_route_digest_keeps_one_empty_guide_line_per_destination():
    digest = route_digest(_draft(), [], [])

    assert "北京：暂无采集攻略" in digest
    assert "上海：暂无采集攻略" in digest
    assert "广州：暂无采集攻略" in digest

def test_parse_party_answer_reads_modal_summary_and_free_text():
    assert parse_party_answer("同行 3 人 · 2 间双床房") == {
        "party_confirmed": True,
        "travelers": 3,
        "room_type": "双床房",
    }
    assert parse_party_answer("4位成人，2间大床房") == {
        "party_confirmed": True,
        "travelers": 4,
        "room_type": "大床房",
    }
    assert parse_party_answer("三 位 成人") == {
        "party_confirmed": True,
        "travelers": 3,
    }
    assert parse_party_answer("双床房") == {
        "party_confirmed": True,
        "room_type": "双床房",
    }
    assert parse_party_answer("同行 2 人 · 1 间亲子房") == {
        "party_confirmed": True,
        "travelers": 2,
        "room_type": "亲子房",
    }
    assert parse_party_answer("2人，榻榻米房") == {
        "party_confirmed": True,
        "travelers": 2,
        "room_type": "榻榻米房",
    }
    assert parse_party_answer("2") == {
        "party_confirmed": True,
        "travelers": 2,
    }
    assert parse_party_answer("10 人") is None
    assert parse_party_answer("不知道") is None
    draft = RouteDraft(pending="party")
    assert parse_answer(draft, "同行 2 人 · 1 间大床房", TODAY) == {
        "party_confirmed": True,
        "travelers": 2,
        "room_type": "大床房",
    }
    assert parse_answer(draft, "不想选", TODAY) is None


def test_explicit_chinese_year_is_honored_for_single_date_answers():
    start_draft = RouteDraft(
        origin="成都",
        destinations=["北京", "上海"],
        days_total=5,
        pending="start_date",
    )
    end_draft = RouteDraft(
        origin="成都",
        destinations=["北京", "上海"],
        start_date=date(2027, 12, 20),
        pending="end_date",
    )

    assert parse_answer(start_draft, "2027年12月30日", TODAY) == {
        "start_date": date(2027, 12, 30),
    }
    assert parse_answer(start_draft, "2028年1月1日", TODAY) == {
        "start_date": date(2028, 1, 1),
    }
    assert parse_answer(end_draft, "2028年1月1日", TODAY) == {
        "end_date": date(2028, 1, 1),
        "days_total": 13,
    }


def test_invalid_explicit_chinese_year_is_named_in_date_feedback():
    draft = RouteDraft(
        origin="成都",
        destinations=["北京", "上海"],
        pending="date_range",
    )

    assert parse_answer(draft, "2027年2月30日出发，2027年3月2日回来", TODAY) is None
    assert check_date_answer(
        draft,
        "2027年2月30日出发，2027年3月2日回来",
        TODAY,
    ).feedback == "「2027年2月30日」不是有效日期，请重新输入"


def test_destination_error_reasks_destinations_with_feedback():
    feedback = "暂不支持「浙江省上海市」作为目的地，请换一个城市"
    draft = RouteDraft(
        origin="成都",
        destinations=["杭州"],
        destination_error=feedback,
    )

    question = next_question(draft, TODAY)

    assert question is not None
    assert question.kind == "destinations"
    assert question.input_type == "text"
    assert question.question == f"想去哪些城市？{feedback}。"

    no_origin = RouteDraft(
        destinations=["杭州"],
        destination_error=feedback,
    )
    origin_question = next_question(no_origin, TODAY)
    assert origin_question.kind == "origin"
    assert origin_question.question == "从哪里出发？"


def test_invalid_destination_answers_are_rejected():
    destinations_draft = RouteDraft(
        origin="成都",
        destinations=[],
        pending="destinations",
    )
    origin_draft = RouteDraft(pending="origin")

    assert parse_answer(destinations_draft, "浙江省上海市", TODAY) is None
    assert parse_answer(destinations_draft, "浙江省上海市和成都", TODAY) is None
    assert parse_answer(destinations_draft, "广东省广州市、北京", TODAY) == {
        "destinations": ["广州", "北京"],
    }
    assert parse_answer(origin_draft, "从浙江省上海市出发", TODAY) is None
    assert parse_answer(origin_draft, "从广东省广州市出发", TODAY) == {
        "origin": "广州",
    }


def test_single_side_date_feedback_is_not_followed_by_duplicate_retry_suffix():
    draft = RouteDraft(
        origin="成都",
        destinations=["北京"],
        pending="date_range",
        date_error="只认出了返程日期 10月1日，还缺出发日期",
    )

    question = next_question(draft, TODAY)

    assert question is not None
    assert question.kind == "date_range"
    assert question.question == (
        "哪天出发、哪天返程？只认出了返程日期 10月1日，还缺出发日期。"
    )
