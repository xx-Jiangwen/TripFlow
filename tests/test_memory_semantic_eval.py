"""Offline memory semantic evaluation and fixture checks (no network)."""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

import pytest

from evals.run_memory_semantic_evals import (
    DEFAULT_CANONICAL_VECTORS,
    DEFAULT_PAIRS,
    DEFAULT_RETRIEVAL,
    EvalDataError,
    canonicalize_text,
    compute_vectors,
    evaluate_grid,
    evaluate_row6_grid,
    load_pairs,
    load_retrieval,
    main,
    recommend_thresholds,
    recommend_row6_threshold,
    row6_population_scores,
)


def test_fixture_has_required_pair_counts_categories_and_example():
    pairs = load_pairs(DEFAULT_PAIRS)
    assert len(pairs) >= 48
    assert Counter(pair["label"] for pair in pairs) == {
        "same": 11,
        "compatible": 8,
        "conflict": 17,
        "unrelated": 12,
    }
    assert {pair["category"] for pair in pairs} == {
        "diet", "home", "interest", "pace", "companion", "mobility",
    }
    assert any(
        pair["text_a"] == "我不吃海鲜" and pair["text_b"] == "我对虾过敏"
        for pair in pairs
    )
    labels = {pair["id"]: pair["label"] for pair in pairs}
    assert labels["diet-same-01"] == "compatible"
    assert labels["pace-related-02"] == "conflict"
    assert labels["companion-related-01"] == "conflict"
    assert labels["companion-related-02"] == "conflict"
    assert labels["home-related-01"] == "conflict"
    assert labels["home-related-02"] == "conflict"
    cases = load_retrieval(DEFAULT_RETRIEVAL)
    assert len(cases) == 12
    assert all(len(case["distractors"]) == 10 for case in cases)


def test_offline_eval_prints_table_recommendation_retrieval_and_negation_warning(
    capsys,
):
    code = main([])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    output = captured.out
    assert "model=text-embedding-v4 dimensions=1024 text=sentence" in output
    assert "Cosine distribution by label:" in output
    assert "same             11   0.5719   0.7952   0.9049" in output
    assert "compatible        8   0.4149   0.6343   0.6833" in output
    assert "conflict         17   0.5924   0.7584   0.8726" in output
    assert "Threshold grid" in output
    assert "Recommended thresholds: near=0.41, same=0.88" in output
    assert "merge_conflict=0.0%" in output
    assert "false_ask_unrelated=0.0%" in output
    assert "Negation warning:" in output
    assert "Stage 2 must apply polarity rules" in output
    assert "BM25 alone: 2/12 = 16.7%" in output
    assert "Hybrid RRF: 11/12 = 91.7%" in output


def test_offline_eval_on_canonical_vectors_recommends_stage2_thresholds(capsys):
    code = main(["--canonical"])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    output = captured.out
    assert "text=canonical" in output
    assert "same             11   0.8602   1.0000   1.0000" in output
    assert "Recommended thresholds: near=0.40, same=0.90" in output
    assert "merge_same=72.7%" in output
    assert "merge_conflict=0.0%" in output
    assert "false_ask_unrelated=0.0%" in output
    assert "Hybrid RRF: 11/12 = 91.7%" in output
    assert DEFAULT_CANONICAL_VECTORS.exists()
    assert "Row-6 population (multi-valued, same polarity, different canonical key):" in output
    assert "n same=3 compatible=7 conflict=0" in output
    assert "Row-6 threshold grid (ask: score >= same; step 0.01):" in output
    assert "Recommended row-6 threshold: same=0.86" in output
    assert "ask_same=100.0%, ask_compatible=0.0%, ask_conflict=0.0%" in output


def test_canonical_phrase_mapping_for_fixture_examples():
    assert canonicalize_text("我不吃海鲜") == "饮食 不吃 海鲜"
    assert canonicalize_text("我对虾过敏") == "饮食 不吃 虾"
    assert canonicalize_text("我的家在上海") == "常住地 上海"
    assert canonicalize_text("我喜欢慢节奏旅行") == "节奏 慢"
    assert canonicalize_text("我更喜欢山水风景") == "兴趣 喜欢 山水风景"
    assert canonicalize_text("我吃素") == "饮食 不吃 素食"
    assert canonicalize_text("我坚持吃素") == "饮食 不吃 素食"


def test_row6_grid_recommendation_uses_001_steps_and_tie_highest_threshold():
    scores = {
        "same": [0.8602, 0.889, 0.897],
        "compatible": [0.678, 0.752, 0.8448],
        "conflict": [],
    }
    rows = evaluate_row6_grid(scores)
    assert len(rows) == 50
    assert rows[0]["same"] == 0.50 and rows[-1]["same"] == 0.99
    # 0.85 and 0.86 both ask all same paraphrases and none compatible;
    # ties go to the highest threshold.
    best = recommend_row6_threshold(rows)
    assert best is not None
    assert best["same"] == 0.86
    assert best["ask_same"] == 1.0
    assert best["ask_compatible"] == 0.0
    assert best["ask_conflict"] == 0.0

    # A high same score still wins over the tie rule.
    higher = evaluate_row6_grid(
        {"same": [0.94], "compatible": [0.60], "conflict": []},
        grid=(0.80, 0.85, 0.90, 0.94, 0.95),
    )
    assert recommend_row6_threshold(higher)["same"] == 0.94

    # No threshold works when compatible is above every same score.
    impossible = evaluate_row6_grid(
        {"same": [0.70], "compatible": [0.90], "conflict": []},
        grid=(0.80, 0.85, 0.86, 0.90),
    )
    assert recommend_row6_threshold(impossible) is None


def test_row6_population_scores_selects_only_multi_valued_same_polarity_pairs():
    pairs = [
        {
            "id": "p1", "label": "same", "category": "diet",
            "text_a": "饮食 不吃 辣", "text_b": "饮食 不吃 辛辣",
            "sentence_a": "我不吃辣", "sentence_b": "我不能吃辛辣食物",
        },
        {
            "id": "p2", "label": "compatible", "category": "home",
            "text_a": "常住地 上海", "text_b": "常住地 杭州",
            "sentence_a": "我住在上海", "sentence_b": "我住在杭州",
        },
        {
            "id": "p3", "label": "conflict", "category": "diet",
            "text_a": "饮食 不吃 海鲜", "text_b": "饮食 吃 海鲜",
            "sentence_a": "我不吃海鲜", "sentence_b": "我能吃海鲜",
        },
    ]
    vectors = {
        "饮食 不吃 辣": [1.0, 0.0],
        "饮食 不吃 辛辣": [0.9, 0.1],
        "常住地 上海": [1.0, 0.0],
        "常住地 杭州": [0.9, 0.1],
        "饮食 不吃 海鲜": [1.0, 0.0],
        "饮食 吃 海鲜": [0.8, 0.2],
    }
    scores = row6_population_scores(pairs, vectors)
    assert len(scores["same"]) == 1
    assert scores["compatible"] == []  # single-valued home is row 5, not row 6
    assert scores["conflict"] == []  # opposite polarity is not row 6


def test_offline_eval_missing_recorded_vectors_exits_with_clear_message(
    tmp_path, capsys,
):
    missing = tmp_path / "missing-vectors.json"
    code = main(["--vectors", str(missing)])
    captured = capsys.readouterr()
    assert code == 2
    assert "is missing" in captured.err
    assert "--live --record" in captured.err


def test_live_mode_with_disabled_provider_exits_without_network(capsys):
    code = main(["--live"])
    captured = capsys.readouterr()
    assert code == 2
    assert "embedding provider unavailable" in captured.err


def test_threshold_recommendation_is_none_when_constraints_cannot_be_met():
    scores = {
        "same": [0.90],
        "compatible": [0.80],
        "conflict": [0.95],
        "unrelated": [0.80],
    }
    rows = evaluate_grid(scores, near_grid=(0.50, 0.90), same_grid=(0.80, 0.95))
    assert recommend_thresholds(rows) is None


def test_threshold_recommendation_maximises_same_merges_with_safe_constraints():
    scores = {
        "same": [0.90, 0.80],
        "compatible": [0.75],
        "conflict": [0.78],
        "unrelated": [0.20],
    }
    rows = evaluate_grid(scores, near_grid=(0.60,), same_grid=(0.75, 0.85))
    best = recommend_thresholds(rows)
    assert best is not None
    assert best["same"] == 0.85
    assert best["merge_same"] == 0.5
    assert best["merge_conflict"] == 0.0
    assert best["ask_compatible"] == 1.0


class _FakeProvider:
    model = "fake"
    dimensions = 2

    def __init__(self, batch_size: int = 10):
        self.max_batch_size = batch_size
        self.calls = 0

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        return [[1.0, float(index)] for index, _ in enumerate(texts)]


@pytest.mark.asyncio
async def test_compute_vectors_respects_stage1_request_budget():
    provider = _FakeProvider(batch_size=10)
    vectors, requests = await compute_vectors(provider, ["a", "b", "c"])
    assert requests == 1
    assert vectors["a"] == [1.0, 0.0]
    assert vectors["c"] == [1.0, 2.0]

    single = _FakeProvider(batch_size=1)
    with pytest.raises(EvalDataError, match="exceeding"):
        await compute_vectors(single, [str(index) for index in range(41)])
    assert single.calls == 0


@pytest.mark.asyncio
async def test_compute_vectors_respects_stage2_canonical_request_budget():
    provider = _FakeProvider(batch_size=10)
    with pytest.raises(EvalDataError, match="Stage 2A"):
        await compute_vectors(
            provider, [str(index) for index in range(101)],
            max_requests=10, limit_label="Stage 2A",
        )
    assert provider.calls == 0
