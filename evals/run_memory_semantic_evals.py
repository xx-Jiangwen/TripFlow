#!/usr/bin/env python
"""Offline/live evaluation for memory semantic matching (Stages 1 and 2A).

Default mode reads ``vectors.json`` and makes no network calls. Use
``--live`` to compute vectors through the configured provider and
``--record`` to write them to ``vectors.json`` (``--record`` implies live).
Use ``--canonical`` to evaluate the canonical phrases the code embeds and
``vectors_canonical.json`` (the 2A thresholds come from this run).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import statistics
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.memory.embedding import EmbeddingUnavailable, get_embedding_provider  # noqa: E402
from src.memory.rules import (  # noqa: E402
    MULTI_VALUED_CATEGORIES,
    canonical_key,
    canonical_phrase,
    explicit_memories,
    polarity,
)

FIXTURE_DIR = ROOT / "evals" / "fixtures_memory_semantic"
DEFAULT_PAIRS = FIXTURE_DIR / "pairs.json"
DEFAULT_RETRIEVAL = FIXTURE_DIR / "retrieval.json"
DEFAULT_VECTORS = FIXTURE_DIR / "vectors.json"
DEFAULT_CANONICAL_VECTORS = FIXTURE_DIR / "vectors_canonical.json"

LABELS = ("same", "compatible", "conflict", "unrelated")
MAX_REAL_REQUESTS = 40
MAX_STAGE2_REQUESTS = 10
RRF_K = 60

NEAR_GRID = (0.40, 0.405, 0.41, 0.42, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70, 0.75)
SAME_GRID = (0.65, 0.70, 0.75, 0.78, 0.80, 0.82, 0.83, 0.84, 0.85, 0.88, 0.90, 0.92)
ROW6_GRID = tuple(round(0.50 + index * 0.01, 2) for index in range(50))


class EvalDataError(RuntimeError):
    """Evaluation inputs or recorded vectors are incomplete."""


def cosine(left: list[float], right: list[float]) -> float:
    if len(left) != len(right):
        raise EvalDataError("vector dimensions differ")
    dot = sum(a * b for a, b in zip(left, right))
    norm_left = math.sqrt(sum(value * value for value in left))
    norm_right = math.sqrt(sum(value * value for value in right))
    if norm_left == 0 or norm_right == 0:
        return 0.0
    return dot / (norm_left * norm_right)


def load_pairs(path: Path) -> list[dict[str, Any]]:
    pairs = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(pairs, list):
        raise EvalDataError("pairs fixture must be a JSON list")
    seen: set[str] = set()
    for pair in pairs:
        required = {"id", "label", "category", "text_a", "text_b"}
        if not required <= set(pair):
            raise EvalDataError(f"pair is missing fields: {pair}")
        if pair["label"] not in LABELS:
            raise EvalDataError(f"unknown pair label: {pair['label']}")
        if pair["id"] in seen:
            raise EvalDataError(f"duplicate pair id: {pair['id']}")
        seen.add(pair["id"])
    return pairs


def load_retrieval(path: Path) -> list[dict[str, Any]]:
    cases = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(cases, list):
        raise EvalDataError("retrieval fixture must be a JSON list")
    for case in cases:
        if len(case.get("distractors") or []) != 10:
            raise EvalDataError(
                f"retrieval case {case.get('id')} must have exactly 10 distractors",
            )
    return cases


def unique_texts(
    pairs: list[dict[str, Any]],
    retrieval: list[dict[str, Any]],
) -> list[str]:
    texts: list[str] = []
    seen: set[str] = set()

    def add(text: str) -> None:
        if text not in seen:
            seen.add(text)
            texts.append(text)

    for pair in pairs:
        add(pair["text_a"])
        add(pair["text_b"])
    for case in retrieval:
        add(case["query"])
        add(case["relevant"])
        for text in case["distractors"]:
            add(text)
    return texts


def _fallback_canonical(text: str) -> str:
    """Small offline fallback for fixture sentences the 2A rules do not catch."""
    import re

    match = re.match(r"^我是(.+?)人$", text)
    if match:
        return f"常住地 {match.group(1)}"
    match = re.match(r"^我对(.+?)(?:很)?感兴趣$", text)
    if match:
        return f"兴趣 喜欢 {match.group(1)}"
    match = re.match(r"^我(?:很|最)?喜欢吃(.+)$", text)
    if match:
        return f"饮食 吃 {match.group(1)}"
    return text


def canonicalize_text(text: str) -> str:
    """Canonical embedding phrase for a fixture sentence, or the sentence."""
    memories = explicit_memories(text)
    if memories:
        phrase = canonical_phrase(memories[0].category, memories[0].value)
        if phrase:
            return phrase
    return _fallback_canonical(text)


def canonical_fixtures(
    pairs: list[dict[str, Any]],
    retrieval: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    mapped_pairs = [
        {
            **pair,
            "text_a": canonicalize_text(pair["text_a"]),
            "text_b": canonicalize_text(pair["text_b"]),
            "sentence_a": pair["text_a"],
            "sentence_b": pair["text_b"],
        }
        for pair in pairs
    ]
    mapped_retrieval = [
        {
            **case,
            "relevant": canonicalize_text(case["relevant"]),
            "distractors": [
                canonicalize_text(text) for text in case["distractors"]
            ],
        }
        for case in retrieval
    ]
    return mapped_pairs, mapped_retrieval


async def compute_vectors(
    provider: Any,
    texts: list[str],
    *,
    max_requests: int = MAX_REAL_REQUESTS,
    limit_label: str = "Stage 1",
) -> tuple[dict[str, list[float]], int]:
    batch_size = int(getattr(provider, "max_batch_size", 10))
    if batch_size < 1:
        raise EvalDataError("provider batch size must be positive")
    requests = math.ceil(len(texts) / batch_size)
    if requests > max_requests:
        raise EvalDataError(
            f"evaluation needs {requests} embedding requests, exceeding "
            f"the {limit_label} limit of {max_requests}",
        )
    try:
        vectors = await provider.embed(texts)
    except EmbeddingUnavailable as exc:
        raise EvalDataError(f"embedding provider unavailable: {exc}") from exc
    dimensions = int(provider.dimensions)
    if len(vectors) != len(texts):
        raise EvalDataError("embedding provider returned the wrong vector count")
    if any(len(vector) != dimensions for vector in vectors):
        raise EvalDataError("embedding provider returned the wrong dimension")
    return dict(zip(texts, vectors)), requests


def read_vectors(path: Path, texts: list[str]) -> tuple[dict[str, list[float]], dict[str, Any]]:
    if not path.exists():
        raise EvalDataError(
            f"{path} is missing; run this eval with --live --record first",
        )
    payload = json.loads(path.read_text(encoding="utf-8"))
    vectors = payload.get("vectors")
    if not isinstance(vectors, dict):
        raise EvalDataError(f"{path} has no vectors mapping")
    missing = [text for text in texts if text not in vectors]
    if missing:
        raise EvalDataError(
            f"{path} is missing {len(missing)} fixture texts; rerun with --live --record",
        )
    return {text: list(vectors[text]) for text in texts}, payload


def write_vectors(
    path: Path,
    vector_map: dict[str, list[float]],
    *,
    model: str,
    dimensions: int,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "model": model,
        "dimensions": dimensions,
        "vectors": vector_map,
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )


def distributions(
    pairs: list[dict[str, Any]],
    vectors: dict[str, list[float]],
) -> dict[str, list[float]]:
    result: dict[str, list[float]] = {label: [] for label in LABELS}
    for pair in pairs:
        result[pair["label"]].append(
            cosine(vectors[pair["text_a"]], vectors[pair["text_b"]]),
        )
    return result


def rate(scores: list[float], predicate: Any) -> float:
    return sum(1 for score in scores if predicate(score)) / len(scores) if scores else 0.0


def evaluate_grid(
    score_map: dict[str, list[float]],
    near_grid: tuple[float, ...] = NEAR_GRID,
    same_grid: tuple[float, ...] = SAME_GRID,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for near in near_grid:
        for same in same_grid:
            if near > same:
                continue
            merge_same = rate(score_map["same"], lambda score: score >= same)
            merge_conflict = rate(
                score_map["conflict"], lambda score: score >= same,
            )
            ask_compatible = rate(
                score_map["compatible"], lambda score: near <= score < same,
            )
            ask_conflict = rate(
                score_map["conflict"], lambda score: near <= score < same,
            )
            false_ask_unrelated = rate(
                score_map["unrelated"], lambda score: near <= score < same,
            )
            rows.append({
                "near": near,
                "same": same,
                "merge_same": merge_same,
                "merge_conflict": merge_conflict,
                "ask_compatible": ask_compatible,
                "ask_conflict": ask_conflict,
                "false_ask_unrelated": false_ask_unrelated,
                "valid": (
                    merge_conflict == 0.0
                    and false_ask_unrelated <= 0.10
                ),
            })
    return rows


def recommend_thresholds(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    valid = [
        row for row in rows
        if row["valid"] and row["near"] < row["same"]
    ]
    if not valid:
        return None
    return max(
        valid,
        key=lambda row: (
            row["merge_same"],
            row["ask_compatible"],
            row["ask_conflict"],
            -row["false_ask_unrelated"],
            -row["same"],
            -row["near"],
        ),
    )


def row6_population_scores(
    pairs: list[dict[str, Any]],
    vectors: dict[str, list[float]],
) -> dict[str, list[float]]:
    """Scores for the row-6 population: multi-valued, same polarity, different key."""
    scores: dict[str, list[float]] = {
        "same": [], "compatible": [], "conflict": [],
    }
    for pair in pairs:
        sentence_a = str(pair.get("sentence_a", pair["text_a"]))
        sentence_b = str(pair.get("sentence_b", pair["text_b"]))
        found_a = explicit_memories(sentence_a)
        found_b = explicit_memories(sentence_b)
        if not found_a or not found_b:
            continue
        item_a, item_b = found_a[0], found_b[0]
        if item_a.category != item_b.category:
            continue
        if item_a.category not in MULTI_VALUED_CATEGORIES:
            continue
        key_a = canonical_key(item_a.category, item_a.value)
        key_b = canonical_key(item_b.category, item_b.value)
        if not key_a or not key_b or key_a == key_b:
            continue
        if polarity(item_a.category, item_a.value) != polarity(
            item_b.category, item_b.value,
        ):
            continue
        similarity = cosine(vectors[pair["text_a"]], vectors[pair["text_b"]])
        scores.setdefault(str(pair["label"]), []).append(similarity)
    return scores


def evaluate_row6_grid(
    score_map: dict[str, list[float]],
    grid: tuple[float, ...] = ROW6_GRID,
) -> list[dict[str, Any]]:
    """Grid over thresholds 0.01 apart: row 6 asks when similarity >= threshold."""
    rows: list[dict[str, Any]] = []
    for threshold in grid:
        ask_same = rate(
            score_map.get("same", []), lambda score: score >= threshold,
        )
        ask_compatible = rate(
            score_map.get("compatible", []), lambda score: score >= threshold,
        )
        ask_conflict = rate(
            score_map.get("conflict", []), lambda score: score >= threshold,
        )
        rows.append({
            "same": round(float(threshold), 2),
            "ask_same": ask_same,
            "ask_compatible": ask_compatible,
            "ask_conflict": ask_conflict,
            "valid": ask_compatible == 0.0,
        })
    return rows


def recommend_row6_threshold(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Maximise asks on same with zero compatible asks; ties highest threshold."""
    valid = [row for row in rows if row["valid"]]
    if not valid:
        return None
    return max(valid, key=lambda row: (row["ask_same"], row["same"]))


def _tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for chunk in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", text.lower()):
        if re.fullmatch(r"[\u3400-\u9fff]+", chunk):
            if len(chunk) == 1:
                tokens.append(chunk)
            else:
                tokens.extend(chunk[index:index + 2] for index in range(len(chunk) - 1))
        else:
            tokens.append(chunk)
    return tokens


def bm25_ranking(query: str, documents: list[str]) -> list[int]:
    """Small deterministic BM25 proxy for the offline retrieval check."""
    query_terms = _tokens(query)
    tokenized = [_tokens(document) for document in documents]
    count = len(documents)
    average_length = sum(len(tokens) for tokens in tokenized) / count
    document_frequency: dict[str, int] = {}
    for tokens in tokenized:
        for term in set(tokens):
            document_frequency[term] = document_frequency.get(term, 0) + 1
    scores: list[tuple[float, int]] = []
    for index, tokens in enumerate(tokenized):
        frequencies: dict[str, int] = {}
        for token in tokens:
            frequencies[token] = frequencies.get(token, 0) + 1
        score = 0.0
        for term in query_terms:
            tf = frequencies.get(term, 0)
            if not tf:
                continue
            df = document_frequency.get(term, 0)
            idf = math.log(1 + (count - df + 0.5) / (df + 0.5))
            denominator = tf + 1.5 * (1 - 0.75 + 0.75 * len(tokens) / average_length)
            score += idf * (tf * 2.5 / denominator)
        scores.append((score, index))
    return [
        index for score, index in sorted(scores, key=lambda item: (-item[0], item[1]))
        if score > 0
    ]


def rrf_fuse(rankings: list[list[int]], limit: int) -> list[int]:
    scores: dict[int, float] = {}
    first_seen: dict[int, int] = {}
    order = 0
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (RRF_K + rank)
            if item not in first_seen:
                first_seen[item] = order
                order += 1
    return sorted(scores, key=lambda item: (-scores[item], first_seen[item]))[:limit]


def evaluate_retrieval(
    cases: list[dict[str, Any]],
    vectors: dict[str, list[float]],
) -> list[dict[str, Any]]:
    details: list[dict[str, Any]] = []
    for case in cases:
        documents = [*case["distractors"], case["relevant"]]
        relevant_index = len(documents) - 1
        bm25_rank = bm25_ranking(case["query"], documents)
        query_vector = vectors[case["query"]]
        knn_scores = [
            (cosine(query_vector, vectors[document]), index)
            for index, document in enumerate(documents)
        ]
        knn_rank = [
            index for _, index in sorted(knn_scores, key=lambda item: (-item[0], item[1]))
        ]
        hybrid_rank = rrf_fuse([bm25_rank, knn_rank], len(documents))
        details.append({
            "id": case["id"],
            "bm25_rank": (
                bm25_rank.index(relevant_index) + 1
                if relevant_index in bm25_rank else None
            ),
            "knn_rank": knn_rank.index(relevant_index) + 1,
            "hybrid_rank": hybrid_rank.index(relevant_index) + 1,
        })
    return details


def _percent(value: float) -> str:
    return f"{value * 100:5.1f}%"


def render_report(
    score_map: dict[str, list[float]],
    rows: list[dict[str, Any]],
    recommendation: dict[str, Any] | None,
    retrieval_rows: list[dict[str, Any]],
    *,
    model: str,
    dimensions: int,
    canonical: bool = False,
    row6_scores: dict[str, list[float]] | None = None,
    row6_rows: list[dict[str, Any]] | None = None,
    row6_recommendation: dict[str, Any] | None = None,
) -> str:
    lines = [
        f"Memory semantic eval - model={model} dimensions={dimensions} "
        f"text={'canonical' if canonical else 'sentence'}",
        "",
        "Cosine distribution by label:",
        f"  {'label':<15} {'n':>3} {'min':>8} {'median':>8} {'max':>8}",
    ]
    for label in LABELS:
        values = score_map[label]
        lines.append(
            f"  {label:<15} {len(values):>3} "
            f"{min(values):>8.4f} {statistics.median(values):>8.4f} {max(values):>8.4f}"
        )
    same_median = statistics.median(score_map["same"])
    conflict_median = statistics.median(score_map["conflict"])
    lines.extend([
        "",
        "Negation warning: embeddings are weak at negation. "
        f"conflict median={conflict_median:.4f}, "
        f"same median={same_median:.4f}. "
        "Stage 2 must apply polarity rules and must never merge on similarity alone.",
        "",
        "Threshold grid (merge: score >= same; ask: near <= score < same):",
        "  near  same  merge_same  merge_conflict  ask_compatible  ask_conflict  false_ask_unrel  valid",
    ])
    for row in rows:
        lines.append(
            f"  {row['near']:>4.2f}  {row['same']:>4.2f}  "
            f"{_percent(row['merge_same'])}      "
            f"{_percent(row['merge_conflict'])}         "
            f"{_percent(row['ask_compatible'])}          "
            f"{_percent(row['ask_conflict'])}      "
            f"{_percent(row['false_ask_unrelated'])}        "
            f"{str(row['valid']).lower()}"
        )
    if recommendation is None:
        lines.extend([
            "",
            "No threshold pair satisfies zero conflict merges and "
            "unrelated false-ask <= 10%.",
        ])
    else:
        lines.extend([
            "",
            "Recommended thresholds: "
            f"near={recommendation['near']:.2f}, same={recommendation['same']:.2f}",
            f"  merge_same={recommendation['merge_same']:.1%}, "
            f"merge_conflict={recommendation['merge_conflict']:.1%}, "
            f"ask_compatible={recommendation['ask_compatible']:.1%}, "
            f"ask_conflict={recommendation['ask_conflict']:.1%}, "
            f"false_ask_unrelated={recommendation['false_ask_unrelated']:.1%}",
        ])
    if row6_rows is not None and row6_scores is not None:
        lines.extend([
            "",
            "Row-6 population (multi-valued, same polarity, different canonical key):",
            f"  n same={len(row6_scores.get('same', []))} "
            f"compatible={len(row6_scores.get('compatible', []))} "
            f"conflict={len(row6_scores.get('conflict', []))}",
            "",
            "Row-6 threshold grid (ask: score >= same; step 0.01):",
            "  same  ask_same  ask_compatible  ask_conflict  valid",
        ])
        for row in row6_rows:
            lines.append(
                f"  {row['same']:>4.2f}  "
                f"{_percent(row['ask_same'])}      "
                f"{_percent(row['ask_compatible'])}         "
                f"{_percent(row['ask_conflict'])}      "
                f"{str(row['valid']).lower()}"
            )
        if row6_recommendation is None:
            lines.append("No row-6 threshold achieves zero compatible asks.")
        else:
            lines.extend([
                "",
                f"Recommended row-6 threshold: same={row6_recommendation['same']:.2f}",
                f"  ask_same={row6_recommendation['ask_same']:.1%}, "
                f"ask_compatible={row6_recommendation['ask_compatible']:.1%}, "
                f"ask_conflict={row6_recommendation['ask_conflict']:.1%}",
            ])
    bm25_hits = sum(
        1 for row in retrieval_rows
        if row["bm25_rank"] is not None and row["bm25_rank"] <= 3
    )
    hybrid_hits = sum(1 for row in retrieval_rows if row["hybrid_rank"] <= 3)
    total = len(retrieval_rows)
    lines.extend([
        "",
        "Retrieval recall@3 (one relevant memory among 10 distractors):",
        f"  BM25 alone: {bm25_hits}/{total} = {bm25_hits / total:.1%}",
        f"  Hybrid RRF: {hybrid_hits}/{total} = {hybrid_hits / total:.1%}",
        "  id    bm25_rank  knn_rank  hybrid_rank",
    ])
    for row in retrieval_rows:
        bm25_rank = "-" if row["bm25_rank"] is None else str(row["bm25_rank"])
        lines.append(
            f"  {row['id']:<5} {bm25_rank:>9} {row['knn_rank']:>9} "
            f"{row['hybrid_rank']:>12}"
        )
    return "\n".join(lines)


async def run(
    *,
    live: bool,
    record: bool,
    pairs_path: Path,
    retrieval_path: Path,
    vectors_path: Path,
    canonical: bool = False,
) -> int:
    try:
        pairs = load_pairs(pairs_path)
        retrieval_cases = load_retrieval(retrieval_path)
        if canonical:
            pairs, retrieval_cases = canonical_fixtures(pairs, retrieval_cases)
        texts = unique_texts(pairs, retrieval_cases)
        if live or record:
            provider = get_embedding_provider()
            if provider is None:
                print(
                    "[error] embedding provider unavailable; set DASHSCOPE_API_KEY "
                    "and provider=dashscope",
                    file=sys.stderr,
                )
                return 2
            vector_map, requests = await compute_vectors(
                provider, texts,
                max_requests=MAX_STAGE2_REQUESTS if canonical else MAX_REAL_REQUESTS,
                limit_label="Stage 2A" if canonical else "Stage 1",
            )
            print(
                f"Live embedding: model={provider.model} dimensions={provider.dimensions} "
                f"texts={len(texts)} requests={requests}",
            )
            if record:
                write_vectors(
                    vectors_path,
                    vector_map,
                    model=provider.model,
                    dimensions=provider.dimensions,
                )
        else:
            vector_map, payload = read_vectors(vectors_path, texts)
            provider = None
            model = str(payload.get("model") or "recorded")
            dimensions = int(payload.get("dimensions") or len(next(iter(vector_map.values()))))
        if provider is not None:
            model = str(provider.model)
            dimensions = int(provider.dimensions)
        score_map = distributions(pairs, vector_map)
        rows = evaluate_grid(score_map)
        recommendation = recommend_thresholds(rows)
        row6_scores = row6_rows = row6_recommendation = None
        if canonical:
            row6_scores = row6_population_scores(pairs, vector_map)
            row6_rows = evaluate_row6_grid(row6_scores)
            row6_recommendation = recommend_row6_threshold(row6_rows)
        retrieval_rows = evaluate_retrieval(retrieval_cases, vector_map)
    except EvalDataError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    print(
        render_report(
            score_map,
            rows,
            recommendation,
            retrieval_rows,
            model=model,
            dimensions=dimensions,
            canonical=canonical,
            row6_scores=row6_scores,
            row6_rows=row6_rows,
            row6_recommendation=row6_recommendation,
        )
    )
    return 0 if recommendation is not None else 1


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Compute vectors live")
    parser.add_argument(
        "--record",
        action="store_true",
        help="Compute live vectors and write vectors.json",
    )
    parser.add_argument(
        "--canonical",
        action="store_true",
        help="Evaluate canonical phrases and use vectors_canonical.json",
    )
    parser.add_argument("--pairs", type=Path, default=DEFAULT_PAIRS)
    parser.add_argument("--retrieval", type=Path, default=DEFAULT_RETRIEVAL)
    parser.add_argument("--vectors", type=Path, default=DEFAULT_VECTORS)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    vectors_path = args.vectors
    if args.canonical and vectors_path == DEFAULT_VECTORS:
        vectors_path = DEFAULT_CANONICAL_VECTORS
    return asyncio.run(run(
        live=args.live,
        record=args.record,
        pairs_path=args.pairs,
        retrieval_path=args.retrieval,
        vectors_path=vectors_path,
        canonical=args.canonical,
    ))


if __name__ == "__main__":
    raise SystemExit(main())
