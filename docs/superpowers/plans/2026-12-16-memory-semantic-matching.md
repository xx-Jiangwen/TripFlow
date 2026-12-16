# Memory semantic matching with DashScope text-embedding-v4

> For: Codex. Author: Claude (plan). Date: 2026-12-16.
> Stage 1 is dispatched. Stage 2 is written down so the design is complete; do not start it. A second dispatch follows after the Stage 1 numbers are reviewed.

## Goal

Memory items can be matched by meaning, not only by exact text. "我对虾过敏" and "我不吃海鲜" are about the same thing; today they are stored as two unrelated rows because matching is exact JSON equality.

The rule stays: only host rules make a memory `active`; the model can only propose. Embeddings decide "these two are about the same thing"; rules and the user decide "same, different, or opposite".

## Stage 1: foundation, recall and measurement

### 1. Embedding provider (`src/memory/embedding.py`)

- `EmbeddingUnavailable` exception.
- `embedding_config()` reads `config/config.yaml` → `memory.embedding` with environment overrides (`TRIPFLOW_EMBEDDING_PROVIDER`, `TRIPFLOW_EMBEDDING_MODEL`, `TRIPFLOW_EMBEDDING_DIMENSIONS`, `TRIPFLOW_EMBEDDING_BASE_URL`):

  ```yaml
  memory:
    embedding:
      provider: dashscope        # none | dashscope
      model: text-embedding-v4
      dimensions: 1024
      timeout_s: 5
      base_url: https://dashscope.aliyuncs.com/compatible-mode/v1
      api_key_env: DASHSCOPE_API_KEY
  ```

- `EmbeddingProvider` protocol: `model`, `dimensions`, `async embed(texts: list[str]) -> list[list[float]]`.
- DashScope implementation over the OpenAI-compatible `/embeddings` endpoint, batches of at most 10 texts. Any failure (missing key, HTTP error, timeout, wrong vector count or dimension) raises `EmbeddingUnavailable`. The key is read from the environment only and never logged.
- `get_embedding_provider()` returns `None` when `provider: none` or the key is missing, with one warning.

### 2. Index

- `memory_items` mapping gains `embedding`: `dense_vector` with `dims` from the config, `index: true`, `similarity: cosine`.
- `ensure_indices` adds the field to an existing index with `put_mapping`. If the field exists with different dimensions, raise a clear error that says to reindex. Never delete or recreate an index.
- Do not touch the development index on port 9200 by hand; use the test index prefix. The development index is updated when the backend next starts with this code.

### 3. Indexing

- The outbox worker computes the vector for a `memory_items` document before `upsert`. If the provider is `None` or unavailable, index the document without the vector and log one warning per outage; BM25 keeps working and the next reindex backfills vectors. An embedding failure is neither "index unavailable" nor "document rejected" for the retry classifier.
- `scripts/reindex_from_mysql.py` computes vectors for memory items the same way.

### 4. Hybrid recall

- `relevant_memory_ids` embeds the query and combines kNN on `embedding` with the existing `match` on `content`, fused with RRF, filtered by `user_id` and `status: active` in both. Items without a vector are still reachable through BM25.
- Use the Elasticsearch `rrf` retriever if the running 8.19.23 cluster accepts it; otherwise fuse the two result lists client-side with `1 / (60 + rank)`. Verify against the test index and say which path is used.
- If the provider is unavailable, fall back to the current BM25-only query.

### 5. Trace

- Embedding calls inside a turn (recall now, write-time checks in Stage 2) are recorded as spans of kind `embedding` with model, duration and status. They are not counted as model calls or tool calls.

### 6. Evaluation (`evals/run_memory_semantic_evals.py`)

- Fixture `evals/fixtures_memory_semantic/pairs.json`: at least 48 pairs, 12 per label `same`, `related`, `contradiction`, `unrelated`, across diet, home, interest, pace, companion and mobility. Include the shrimp and seafood example. `same` means a paraphrase with the same polarity; `related` means the same topic with a different value; `contradiction` means opposite polarity or an incompatible value.
- `--live` computes vectors through the provider; `--record` writes them to `evals/fixtures_memory_semantic/vectors.json`. The default run is offline and reads the recorded vectors; if they are missing it exits with a clear message.
- Output: cosine distribution per label (min, median, max); for a grid of `(near, same)` thresholds the merge rate on `same`, the merge rate on `contradiction`, the ask rate on `related` and `contradiction`, and the false-ask rate on `unrelated`. Then a retrieval check: 12 queries, one relevant memory among 10 distractors, recall@3 for BM25 alone and for hybrid.
- Recommend thresholds that maximise merges on `same` subject to zero merges on `contradiction` and a false-ask rate of at most 10%. Exit non-zero when no threshold pair satisfies that.
- Expect `contradiction` pairs to score as high as `same` pairs. Embeddings are weak at negation. Report it; it is why Stage 2 needs polarity rules and must never merge on similarity alone.

### 7. Tests (fakes, no network)

- Provider errors become `EmbeddingUnavailable`; wrong vector shape is rejected.
- Mapping: the field is added to an existing index; a dimension mismatch raises.
- Worker: indexes with a vector, and without one when the provider is down.
- Recall: hybrid when available, BM25-only when the provider is down.
- With `provider: none` every existing memory test still passes unchanged.

## Stage 2: write-time matching (do not start)

After the Stage 1 thresholds are reviewed:

- `MemoryStore.find_similar(user_id, category, text, k=3)`: kNN over the user's active items in the same category.
- **Proposals**: a proposal that is a near-duplicate of an active item with the same polarity is dropped, not queued.
- **Explicit statements**, after the exact-match check:
  - score ≥ `same` and same polarity → same fact: no new item, the new evidence is attached to the existing one, the reply still says 「已记住」;
  - score ≥ `near` otherwise, or a polarity clash → host question through the existing `need_input` card: 「你之前记的是『…』，这次说的是『…』。要改成新的，还是两条都留？」 with options 改成新的 / 两条都留; any other reply keeps both;
  - below `near` → create, as today.
- Polarity comes from the existing rules in `src/memory/rules.py`; categories without a polarity rule never merge silently.
- Promotion candidates group by similarity instead of exact value.

## Constraints

- Real embedding requests: at most 40 in Stage 1. No chat model calls. No Tianyi or Ctrip calls.
- Do not stop or restart the shared Elasticsearch on 9200, the backend on 8000 or the frontend on 5173.
- Never read, print or modify `.env`; never put key material in code, logs or the report. `config/models.yaml` is the user's file: leave it alone.
- Tests use the test database and the test index prefix only.
- Do not commit, stage or push.

## Acceptance for Stage 1 (report evidence for each)

1. Probe results: the model name is accepted, the returned dimension, the batch limit, the latency, and the cosine of 「我不吃海鲜」 against 「我对虾过敏」 compared with an unrelated pair. If the model name is rejected, stop and report; do not substitute another model.
2. The eval table and the recommended thresholds, or a clear statement that the constraints cannot be met.
3. Tests pass; give the full backend suite counts with the live-model tests skipped.
4. The fallback paths are covered by tests.
5. Files changed, config keys added, and what Stage 2 needs from Stage 1.

## Deliverable

Code in place, uncommitted. Report in your `worker_done`.
