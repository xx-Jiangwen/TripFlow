"""Offline memory semantic evaluation and fixture checks (no network)."""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

import pytest

from evals.run_memory_semantic_evals import (
    DEFAULT_PAIRS,
    DEFAULT_RETRIEVAL,
    EvalDataError,
    compute_vectors,
    evaluate_grid,
    load_pairs,
    load_retrieval,
    main,
    recommend_thresholds,
)


def test_fixture_has_required_pair_counts_categories_and_example():
    pairs = load_pairs(DEFAULT_PAIRS)
    assert len(pairs) >= 48
    assert Counter(pair["label"] for pair in pairs) == {
        "same": 12,
        "related": 12,
        "contradiction": 12,
        "unrelated": 12,
    }
    assert {pair["category"] for pair in pairs} == {
        "diet", "home", "interest", "pace", "companion", "mobility",
    }
    assert any(
        pair["text_a"] == "我不吃海鲜" and pair["text_b"] == "我对虾过敏"
        for pair in pairs
    )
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
    assert "model=text-embedding-v4 dimensions=1024" in output
    assert "Cosine distribution by label:" in output
    assert "same             12   0.5719   0.7809   0.9049" in output
    assert "contradiction    12   0.5924   0.7022   0.8360" in output
    assert "Threshold grid" in output
    assert "Recommended thresholds: near=0.41, same=0.84" in output
    assert "merge_contradiction=0.0%" in output
    assert "false_ask_unrelated=0.0%" in output
    assert "Negation warning:" in output
    assert "Stage 2 must apply polarity rules" in output
    assert "BM25 alone: 2/12 = 16.7%" in output
    assert "Hybrid RRF: 11/12 = 91.7%" in output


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
        "related": [0.80],
        "contradiction": [0.95],
        "unrelated": [0.80],
    }
    rows = evaluate_grid(scores, near_grid=(0.50, 0.90), same_grid=(0.80, 0.95))
    assert recommend_thresholds(rows) is None


def test_threshold_recommendation_maximises_same_merges_with_safe_constraints():
    scores = {
        "same": [0.90, 0.80],
        "related": [0.75],
        "contradiction": [0.78],
        "unrelated": [0.20],
    }
    rows = evaluate_grid(scores, near_grid=(0.60,), same_grid=(0.75, 0.85))
    best = recommend_thresholds(rows)
    assert best is not None
    assert best["same"] == 0.85
    assert best["merge_same"] == 0.5
    assert best["merge_contradiction"] == 0.0
    assert best["ask_related"] == 1.0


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
