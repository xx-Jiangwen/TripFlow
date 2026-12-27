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
    next_question,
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
    assert incomplete.partial_cny == 500
    assert incomplete.missing == ["b"]

    ordered = rank([second, first], {})
    assert all(not route.complete for route in ordered)
    assert [route.index for route in ordered] == [0, 1]

    both = rank([first], first_results)
    assert both[0].complete and both[0].total_cny == 900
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
    assert ordered[-1].partial_cny == 0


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


def test_route_digest_lists_every_route_within_limit_and_has_no_guides():
    routes = build_candidates(_draft(order=["北京", "上海", "广州"]))
    results = {
        (leg.origin, leg.dest, leg.date): RouteQueryResult(price_cny=500)
        for leg in routes[0].legs
    }
    ranked = rank(routes, results)

    digest = route_digest(_draft(), ranked)

    assert len(digest) <= 1800
    assert digest.endswith("卡片已展示明细，不要逐条复述；价格以卡片为准。")
    assert "交通参考价" in digest
    assert "攻略" not in digest
    assert "笔记" not in digest


def test_route_digest_with_no_routes_stays_compact_and_explicit():
    digest = route_digest(_draft(), [])

    assert "没有可用路线" in digest
    assert "攻略" not in digest
    assert len(digest) <= 1800
