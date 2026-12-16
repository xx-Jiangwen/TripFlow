# Memory semantic matching with DashScope text-embedding-v4

> For: Codex. Author: Claude (plan). Date: 2026-12-16.
> Stage 1 is done and committed (`c8c2ece`). Stage 2 is dispatched in two parts: **2A** (deterministic write-time matching) now, **2B** (model-assisted parsing and relation classification) after 2A is reviewed. Do not start 2B on your own.

## Goal

Memory items can be matched by meaning, not only by exact text. 「我对虾过敏」 and 「我不吃海鲜」 are about the same topic; today they are stored as two unrelated rows because matching is exact JSON equality. They are **not** the same fact: one is broader, the other narrower (crab is still fine). Matching must tell four relations apart:

| Class | Machine label | Meaning | Action |
|---|---|---|---|
| 同一件事 | `same` | the same fact in other words | ask 「同一个意思 / 两条都留」, then merge |
| 兼容 | `compatible` | both can be true | keep both, do not ask |
| 冲突 | `conflict` | cannot both be true, or a single-valued attribute with a different value | ask 「改成新的 / 两条都留」 |
| 无关 | `unrelated` | different topic | create |

Embeddings find "related". They cannot tell the three on-topic classes apart (Stage 1 medians on the old labels: same 0.78, contradiction 0.70, related 0.68). The relation is decided by host rules, by the model in one narrow band (2B), and by the user for anything destructive.

The rule stays: only host rules make a memory `active`, and only from the user's own words. In 2B the model may **parse** a statement the rules do not recognise, but activation stays rule-gated: the evidence must be a verbatim quote from the user's message.

## Stage 1: foundation, recall and measurement

> Status: done, committed as `c8c2ece` (822 passed, 23 skipped). Thresholds on the old labels: near 0.41, same 0.84.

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

## Stage 2: write-time matching

### 2A. Deterministic write-time matching

#### 2A.1 Relabel the pair fixture

`evals/fixtures_memory_semantic/pairs.json` moves to the four machine labels `same`, `compatible`, `conflict`, `unrelated` (`related` → `compatible`, `contradiction` → `conflict`; update `evals/run_memory_semantic_evals.py`; `vectors.json` is keyed by pair id and stays).

Six labels change:

| Pair | Text | From | To | Why |
|---|---|---|---|---|
| diet-same-01 | 我不吃海鲜 ↔ 我对虾过敏 | same | compatible | one is broader, the other narrower; crab is still fine |
| pace-related-02 | 我希望每天只去一两个景点 ↔ 我希望每天安排三四个景点 | compatible | conflict | both cannot be satisfied |
| companion-related-01 | 这次带老人一起出行 ↔ 这次带孩子一起出行 | compatible | conflict | single-valued attribute, different value |
| companion-related-02 | 我和伴侣一起旅行 ↔ 我和朋友一起旅行 | compatible | conflict | same |
| home-related-01 | 我住在上海 ↔ 我住在杭州 | compatible | conflict | same |
| home-related-02 | 我来自成都 ↔ 我来自西安 | compatible | conflict | same |

Result: 11 `same`, 8 `compatible`, 17 `conflict`, 12 `unrelated` (48 in total; the shrimp pair moves from `same` to `compatible`).

"Conflict" is the host policy, not a logical contradiction: a single-valued attribute (home, companion, pace) with a different value is a conflict, so the host asks. The user can always answer 「两条都留」.

Rerun the offline eval with the new labels and report the distributions and the threshold grid again.

#### 2A.2 Rules: coverage, one category per clause, canonical values

Gaps verified in `src/memory/rules.py`:

- 「我对虾过敏」, 「我的家在上海」, 「我更喜欢山水风景」, 「我腿脚不太好」 are not recognised.
- 「我喜欢慢节奏旅行」 matches both pace and interest and is stored twice.
- Values for home, pace, companion, interest and mobility are whole phrases, so "same value" can only be detected for diet.
- The first-person subject is optional in the diet patterns, so 「我朋友不吃辣」 is stored as the user's own restriction.
- Every positive diet statement is treated as a correction: `correction=bool(_CORRECTION.search(source) or _POSITIVE_DIET.search(source))` is always true inside that branch.

Required:

1. **Patterns**, each with positive and negative tests:
   - 「对 X 过敏」 / 「吃 X 会过敏」 → diet, negative, X.
   - 「我的家在 X」 → home, X.
   - 「我更喜欢 X」 → the same categories as 「我喜欢 X」.
   - 「我腿脚不太好」 / 「腿脚不好」 / 「腿脚不便」 → mobility.
   - 「我讨厌 X」 / 「我不喜欢 X」 → interest, negative, X.
   - The first-person subject must be adjacent to the verb (allowing 其实 / 现在 / 一直 / 以后). 「我朋友不吃辣」, 「我爸妈不能吃辣」, 「我老公不吃海鲜」 produce nothing.
   - A negation of a negation (「我不是不吃辣」) produces no negative diet fact.
2. **One category per clause.** Split the turn text on punctuation (，。！？；; , . ! ? and newlines). Within a clause, if several category patterns match, keep one by priority: 饮食 > 行动能力 > 节奏 > 同行 > 常住地 > 兴趣. A clause yields at most one memory; a turn with two clauses may yield two. The evidence is the clause text.
3. **Canonical values.** Keep the stored JSON shapes readable; add `canonical_key(category, value)` and use it for every equality check.

   | Category | Stored value | Canonical key | Values | Scope |
   |---|---|---|---|---|
   | diet | `{"restriction": X}` / `{"accepts": X}` / `{"religious": X, "restriction": "宗教饮食"}` | polarity + X (trimmed; strip a trailing 食物 / 的东西; no other synonym merging) | multi | global |
   | mobility | `{"limitation": L}` | L mapped to a small set where possible (走太久, 走远, 提重物, 轮椅, 行动不便, 腿脚不好, 爬楼梯, 站太久); otherwise the trimmed phrase | multi | global |
   | interest | `{"description": T}` (+ `"polarity": "negative"` for 讨厌 / 不喜欢) | polarity + T | multi | trip |
   | home | `{"description": C}` | city C (strip 我住在 / 我的家在 / 我来自) | single | global |
   | companion | `{"description": P}` | P ∈ 老人, 孩子, 伴侣, 朋友, 家人, 独自 (长辈 → 老人; 小孩 / 儿童 / 婴儿 → 孩子) | single | trip |
   | pace | `{"preference": R}` | R ∈ 慢, 适中, 快 (慢节奏 / 轻松一点 / 别太赶 / 不想太累 → 慢; 节奏适中 → 适中; 赶很多景点 / 特种兵 → 快) | single | trip |

   Polarity is `negative` for restriction / limitation / religious and for 讨厌 / 不喜欢, `positive` otherwise. `canonical_key` must derive a key from rows written by the old rules (whole phrases) where possible; when it cannot, it returns `None` and the item counts as "value unknown".
   `confirm_candidates` dedupes by canonical key instead of exact JSON.
4. **Embedded text.** Build the text sent to the embedding provider from the canonical key, not from the raw sentence: `饮食 不吃 海鲜`, `饮食 吃 牛肉`, `常住地 上海`, `节奏 慢`, `同行 老人`, `兴趣 喜欢 博物馆`, `行动能力 不能 走太久`. Record vectors for the canonical phrases of all 48 pairs (`vectors_canonical.json`) and report the threshold grid on them; thresholds used by the code are the ones measured on canonical phrases. Rerun the retrieval check with canonical phrases as the indexed text and report recall@3 for BM25 and hybrid; if hybrid recall@3 is below the Stage 1 number (91.7%), say so.

#### 2A.3 Correction

- A statement is a correction only when a correction cue is present (其实…了, 不再…了, 记错了, 纠正一下, 改成 / 改为), not for every positive diet statement.
- A correction archives only the active items in the same category whose canonical key matches the corrected target with the opposite polarity. 「我其实能吃牛肉了」 archives 「不吃牛肉」 and nothing else. If no item matches, it creates the new item and archives nothing.
- If the cue is present but no target can be derived, archive nothing and treat the statement as a conflict (2A.4).

#### 2A.4 Write-time decision table (explicit statements)

`MemoryStore.find_similar(user_id, category, text, k=3)` returns the active items of that category nearest to the statement's canonical phrase, with similarity; it returns `None` when vectors are unavailable. Existing items are the active ones in the same category and scope (global: all; trip: this trip).

| # | Condition | Relation | Action |
|---|---|---|---|
| 1 | no existing item | — | create |
| 2 | canonical key equal | same | no new item; append the new quote to the existing item's evidence (keep at most 5); the reply still says 已记住 |
| 3 | same canonical value, opposite polarity, no correction cue | conflict | create the new item now; ask 「改成新的 / 两条都留」 |
| 4 | correction cue, target matches an existing item | — | archive the matching item(s), create the new one; no question |
| 5 | single-valued category, different canonical value | conflict | create the new item now; ask 「改成新的 / 两条都留」 |
| 6 | multi-valued category, same polarity, different value, similarity ≥ `same` | same? | create the new item now; ask 「同一个意思 / 两条都留」 |
| 7 | multi-valued category, different value, otherwise | compatible | create, no question |
| 8 | an existing item's canonical key is unknown (old row) | — | treat it as a different value and apply rows 5–7 by category; never merge silently |

Rules:

- **The new item is always created before the question is asked.** The default state is "both kept". 「改成新的」 archives the old item. 「同一个意思」 archives the new item and appends its quote to the old item's evidence. 「两条都留」, any other reply, or no reply keeps both. Nothing is deleted without one of these two explicit user answers; case 4 is the user's own instruction.
- **Question text** is generated by the host and shown through the existing `need_input` card:
  - conflict: 「你之前记的是『A』，这次说的是『B』。要改成新的，还是两条都留？」 options 改成新的 / 两条都留.
  - same?: 「你之前记的是『A』，这次说的是『B』。是同一个意思吗？」 options 同一个意思 / 两条都留.
- **The question does not pause the turn.** The reply is generated as usual, with both items in context, and the card is emitted in addition.
- **Answering is host work, no model call**: apply the choice, emit a short confirmation, end the turn.
- **One pending question at a time.** The conversation has a single `pending_need_input` slot, used by the resolver. A memory question must not overwrite a resolver question or be overwritten by one. If a resolver question is pending, do not ask this turn; keep both and record it in the trace. State in the report how you made the two coexist.
- **Ask once.** If the next message is not an answer, keep both and close the question.
- Thresholds live in `config/config.yaml` under `memory.semantic` (`near`, `same`) with environment overrides; values come from the 2A measurement on canonical phrases.

#### 2A.5 One undo card per remembered item

- The turn's SSE stream carries the ids of the memories applied this turn: a new `memory_applied` event with `[{id, category, value}]`, emitted when the 已记住 note is appended.
- The frontend renders one undo card per id. Remove the heuristic in `frontend/src/App.vue` (`refreshSidebarAndRemembered`, around lines 421–448) that picks the latest active item when the reply contains 「已记住」. Undo still calls `DELETE /api/memory/{id}` and removes only that card.

#### 2A.6 Statement fixture and rule coverage report

`evals/fixtures_memory_semantic/statements.json`: at least 48 single-clause statements, each `{id, text, expected: {category, value, polarity} | null}`, plus an adversarial group `d` of sentences that must produce nothing:

- 16 the rules must catch or reject correctly (new patterns; third person; negation of a negation → `null`),
- 20 paraphrases the rules are expected to miss (expected non-null; 2B measures the parser on these),
- 12 sentences that are not personal facts (expected `null`).

`evals/run_memory_statement_evals.py` (offline, no model) runs `explicit_memories` over them and prints correct hits, wrong hits (a hit where `null` is expected, or a different category / value / polarity), misses and correct rejections. It exits non-zero when there is any wrong hit. Fix the rules until wrong hits are zero, or report each remaining one with a reason.

#### 2A.7 Tests (fakes, no network)

- Rules: every new pattern with a positive and a negative case; priority; clause splitting; canonical keys; old-row key derivation.
- Correction: active 「不吃海鲜」 and 「不吃牛肉」, message 「我其实能吃牛肉了」 → only the beef item is archived; 「我能吃牛肉」 without a cue archives nothing.
- Decision table: one test per row, similarity injected through a fake search.
- Ask flow: 改成新的 / 同一个意思 / 两条都留 / unrelated reply / no reply; the answer triggers no model call; a pending resolver question is not clobbered.
- Undo: N applied items → N ids in the event; frontend test for N cards and for undoing one.
- With `memory.embedding.provider: none` and no search index, every existing memory test still passes.

#### 2A.8 Docs

- `README.md`: memory section (the four classes, the decision table in short, undo, where thresholds live).
- `docs/superpowers/specs/2026-12-08-chat-plugin-agent-design.md` §8.6–8.10 and its decision lines: write-time matching. The "only rules activate" line does not change in 2A.
- `docs/AGENT_CONTRACTS.md`: any memory contract text that describes matching.

### 2B. Model-assisted parsing and relation (dispatch after 2A is reviewed)

#### 2B.1 LLM parse fallback

- **Trigger**: a deterministic pre-filter (first-person or trip subject plus a personal-fact cue) fires and the rules produced nothing for that clause. The pre-filter may be loose; a miss only means "not remembered". It must pass all 20 rule-miss statements `b01`–`b20`; report its pass rate on the `c` and `d` rows.
- **Call**: the existing LLM client, JSON only, temperature 0, a `purpose` for token attribution. It runs concurrently with the Turn Resolver so it does not add first-token latency.
- **Output** per clause: `{category, value, polarity, evidence}` or `null`.
- **Host validation**, all required, otherwise the result is dropped (the existing background extraction may still propose it):
  - category is in the whitelist and the value matches the category's canonical schema;
  - `evidence` is a verbatim substring of the user's message (`evidence_quotes_user`);
  - sensitive categories (mobility, religious diet) require that quote;
  - scope is `default_scope(category)` and is never taken from the model.
- **Config**: `memory.semantic.llm_parse: true | false`.

#### 2B.2 LLM relation classifier

- **Band**: multi-valued category, different canonical value, similarity ≥ the band threshold from 2A, any polarity. One call lists the new statement and up to 3 nearest existing items; output per item is `same | compatible | conflict` plus one sentence of reason.
- **Mapping**: `same` → ask 同一个意思 / 两条都留; `conflict` → ask 改成新的 / 两条都留; `compatible` → create silently. No silent merge or replace in any case.
- **Failure or invalid output** → row 7 (create, no question).
- **Config**: `memory.semantic.llm_relation: true | false`.

#### 2B.3 Evals and gates

- **Relation**: run the classifier over the 36 on-topic pairs of the relabelled fixture (offline from recorded outputs by default; `--live` records to `evals/fixtures_memory_semantic/llm_relations.json`). Report overall accuracy on the 36, per-class accuracy, the confusion matrix, the number of `conflict` → `compatible` errors, and the same numbers for the 18 multi-valued pairs where the classifier is actually used. **Gate**: overall ≥ 85% and `conflict` → `compatible` ≤ 1. Pass → `llm_relation` defaults to true; fail → false, and the band keeps asking in the high-similarity range.
- **Parse**: run the parser over the 20 rule-miss statements and the 12 non-personal sentences. Report exact-match accuracy (category, value, polarity) on the 20 and the false-positive count on the 12. Also run the 28 adversarial `d` rows and report their false-positive count. **Gate**: ≥ 90% on the 20, ≤ 1 false positive on the 12, and ≤ 2 on the `d` rows. Pass → `llm_parse` defaults to true; fail → false.
- **Disagreement report**: for all 76 statements print rule result, model result and expected, with a verdict for each disagreement. A disagreement is either a rule gap (fix the rule, add a test) or a model error (keep the rule). Remaining disagreements are listed in the report.
- **Latency**: on a test backend on another port, measure first-token time for a turn that triggers the parse fallback, flag on and off, 3 runs each.

#### 2B.4 Tests, trace, docs

- Fakes only: parse validation (bad category, quote not in the message, sensitive without a quote), relation mapping, model-failure fallbacks, flags off equals 2A behaviour.
- Trace: spans for parse and relation calls with model, duration and status; tokens attributed by purpose.
- Docs: README, and the spec decision line becomes "the model may parse an explicit statement; activation stays rule-gated on a verbatim user quote".

## Constraints (Stage 2)

- **Model calls.** 2A: no chat model calls; at most 10 real embedding requests (canonical phrases for 48 pairs and the retrieval fixture). 2B: at most 120 chat model calls in total (relation 36, parse 76). No Tianyi or Ctrip calls.
- **Quota.** The chat model `kimi-k3.1-pro` returned `403 Free quota exhausted` on 2026-12-16 (one-call probe), so 2B starts by switching `config/models.yaml` to the model `deepseek-v4.1-flash-1214`; the user authorised this switch. Change only the model id, keep `temperature: null` unless the provider rejects it, and report the exact diff. Probe the new model with one tiny call before any eval; if the probe fails, stop and report without running the evals and without trying other models. `config/models.yaml` carries the user's uncommitted changes: do not revert or reformat anything else in it.
- Do not stop or restart the shared Elasticsearch on 9200, the backend on 8000 or the frontend on 5173. To exercise a running backend, start one on another port with the test configuration.
- Never read, print or modify `.env`; the key is used only in-process through `python-dotenv`. Never put key material in code, logs or the report.
- Tests use the test database and the test index prefix only.
- Do not run `scripts/reindex_from_mysql.py` against the development index.
- Do not commit, stage or push.

## Acceptance for 2A (report evidence for each)

1. Relabel diff and the new counts; the offline eval table on sentence vectors and on canonical vectors; the chosen `same` threshold for row 6 with ask rates per class; retrieval recall@3 with canonical phrases.
2. Rule coverage report: wrong hits (must be zero) and the list of misses.
3. Decision table: one test per row, with the output of each.
4. Correction tests, with output.
5. Ask flow tests, with output, and how the memory question coexists with a pending resolver question.
6. Undo: the SSE payload with N ids; frontend test counts; `npm run build` result.
7. Full backend suite counts with live-model tests skipped; frontend test counts.
8. Files changed, config keys added, and anything in 2B that depends on a 2A choice.

## Deliverable

Code in place, uncommitted. Report in your `worker_done`.
