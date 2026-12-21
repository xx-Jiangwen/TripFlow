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
    parse_answer,
    parse_days_per_city,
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
    missing_total = next_question(
        RouteDraft(origin="成都", destinations=["北京", "上海"]), TODAY,
    )
    assert missing_total.kind == "days_total"
    assert "N−1 晚" in missing_total.question
    too_few = next_question(
        RouteDraft(origin="成都", destinations=["北京", "上海"], days_total=1),
        TODAY,
    )
    assert too_few.kind == "too_few_days"
    assert next_question(
        RouteDraft(
            origin="成都", destinations=["北京", "上海"], days_total=3,
            start_date=date(2026, 9, 29),
        ),
        TODAY,
    ).kind == "start_date"
    split = next_question(
        RouteDraft(
            origin="成都", destinations=["北京", "上海", "广州"],
            days_total=10, start_date=date(2026, 10, 1),
        ),
        TODAY,
    )
    assert split.kind == "days_per_city"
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
    ).kind == "days_total"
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
    assert parse_answer(
        RouteDraft(
            destinations=["北京", "上海", "广州"], pending="days_per_city",
        ),
        "3 3 4",
        TODAY,
    ) == {"days_per_city": [3, 3, 4]}
    mismatch = _draft(days_per_city=[3, 3, 2], pending="days_mismatch")
    assert parse_answer(mismatch, "按 10 天｜请重新分配", TODAY) == {
        "days_per_city": None,
    }
    assert parse_answer(mismatch, "按8天", TODAY) == {"days_total": 8}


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
