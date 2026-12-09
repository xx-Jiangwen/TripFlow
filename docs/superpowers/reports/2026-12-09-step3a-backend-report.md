# Step 3a backend handoff report

Date: 2026-12-09

## Delivered

- Added MySQL `memory_items` and transactional `outbox` storage.
- Added deterministic memory scope, active-write, sensitive-evidence, correction,
  acknowledgement, injection-budget, privacy-filter, and promotion-candidate
  rules.
- Added host-only `memory_propose` and `history_search` tools on main only.
- Added asynchronous post-reply extraction with the fast model. Extraction
  failures are logged and never affect the completed turn.
- Added `conv_messages`, `conv_topics`, and `memory_items` Elasticsearch
  indices, the lifecycle-managed outbox worker, user-filtered search, and a full
  MySQL rebuild script.
- Added needs-history pre-retrieval into the dedicated retrieved-snippet context
  layer.
- Added the authenticated memory management/export/candidate API.
- Removed the old ES memory path, Redis Streams MQ, regex classifier,
  `memory_node`, and unused `memory_context` graph wiring.
- Kept `/api/chat*` working through a process-local compatibility session cache.

No commits were created.

## Files changed

- `config/agents.yaml`
- `config/config.yaml`
- `evals/harness/runner.py`
- `scripts/init_es.py`
- `src/agent/builtin_tools.py`
- `src/agent/loop.py`
- `src/agent/resolver.py`
- `src/agent/router.py`
- `src/agent/store.py`
- `src/agent/transcript.py`
- `src/api.py`
- `src/chat_session.py`
- `src/memory/models.py`
- `src/models.py`
- `src/orchestrator.py`
- `src/plugin_host/runtime.py`
- `src/trips/db.py`
- `tests/conftest.py`
- `tests/test_chat_session.py`
- `tests/test_plan_agent.py`

## Files added

- `scripts/migrations/008_memory_items_outbox.sql`
- `scripts/reindex_from_mysql.py`
- `src/memory/extraction.py`
- `src/memory/router.py`
- `src/memory/rules.py`
- `src/memory/search.py`
- `src/memory/store.py`
- `tests/test_step3a_memory_search.py`

## Files deleted

- `src/memory/classifier.py`
- `src/memory/embedding.py`
- `src/memory/es_store.py`
- `src/memory/memory_mq.py`
- `src/memory/memory_orch.py`
- `src/memory/mysql_store.py`
- `src/memory/redis_store.py`

The MySQL connection lifecycle and `users` table remain. The application pool is
now shared by conversation storage, memory storage, and the outbox worker.

## Migration

`008_memory_items_outbox.sql` adds:

- `memory_items` with exactly the §8.6 fields: id, user, scope, trip, category,
  JSON value, source, status, JSON evidence, updated time, and version.
- `outbox` with id, aggregate, aggregate id, operation, payload, creation time,
  processing time, attempts, and last error.
- idempotent migration of legacy `user_profiles` records into `memory_items`.
- removal of `user_profiles.budget_pref_cny`.

The migration ran successfully on the development DB. `memory_items` and
`outbox` were added to the shared test `_truncate` list.

## Elasticsearch indices

All indices use `dynamic: strict` and a custom `zh_analyzer`. The default
tokenizer is `ik_max_word`; `cjk` is used only when the IK analyzer cannot be
installed. The old `tripflow_memory` schema and field names are not reused.

### `conv_messages`

- `user_id`, `conversation_id`, `topic_id`, `trip_id`: keyword
- `turn_index`, `seq`: integer
- `role`: keyword
- `content`: analyzed text
- `created_at`: date

### `conv_topics`

- `user_id`, `conversation_id`, `topic_id`, `trip_id`: keyword
- `title`, `content`: analyzed text
- `status`: keyword
- `last_turn_index`: integer
- `updated_at`: date

### `memory_items`

- `user_id`, `memory_id`, `scope`, `trip_id`, `category`, `status`, `source`:
  keyword
- `content`: analyzed text
- `updated_at`: date

Every `history_search`, topic-recall, and memory-relevance query contains a
mandatory `term` filter on `user_id`.

`scripts/init_es.py` creates the three indices and verifies Chinese
tokenization. `scripts/reindex_from_mysql.py` rebuilds all three indices from
MySQL using stable MySQL row ids, so repeated runs overwrite rather than
duplicate documents.

## Config keys

- `config/agents.yaml`: `memory_context_tokens: 600`
- `config/config.yaml`:
  - `memory.es_index_prefix: ""`
  - `memory.index_interval_sec: 0.4`
  - `memory.index_batch_size: 50`
  - `memory.index_max_attempts: 8`

Environment overrides:

- `TRIPFLOW_ES_INDEX_PREFIX`
- `TRIPFLOW_INDEX_INTERVAL_S`
- `TRIPFLOW_INDEX_BATCH_SIZE`
- `TRIPFLOW_INDEX_MAX_ATTEMPTS`
- Existing `ES_URL` remains supported.

No dependencies were added.

## Acceptance evidence

### 1. Write tiers

`test_write_tiers_scope_sensitive_proposal_and_correction` verifies:

- 「我不吃海鲜」 creates a global `active` item with source `user_explicit`.
- 「这次不想太累」 creates a trip-scoped item.
- a model-inferred interest remains `proposed` and is absent from the injected
  active context.
- a sensitive mobility proposal without an exact user quote is rejected.
- a sensitive proposal with an exact quote remains `proposed`; it never becomes
  active through the model.

`test_api_explicit_memory_is_active_injected_and_acknowledged` verifies the
active memory appears in the stable prefix and the user sees 「已记住」.
`test_async_extraction_only_proposes_and_failure_is_non_throw` verifies
post-reply extraction produces only proposals and that a fast-model failure is
returned as an extraction error without failing the turn.

### 2. Correction path

The write-tier test follows 「我不吃海鲜」 with deterministic correction
「我其实吃海鲜」. The original item becomes `archived`, and a new explicit
`accepts` memory becomes active.

### 3. Outbox and rebuild

`test_outbox_rollback_worker_es_and_idempotent_reindex` forces the outbox insert
to fail after the assistant message insert. It verifies both the message and
outbox row roll back. It then runs the worker and verifies searchable documents
plus identical first/second full reindex results.

`test_real_es_test_prefix_round_trip` runs against local Elasticsearch 8.19.23
with IK on a test-only prefix. The worker indexes a message and topic, a memory
item is indexed, history search returns the expected turns, and full reindex
reports 2 messages, 1 topic, and 1 memory item. The test-only indices are deleted
afterward.

### 4. Isolation and ES failure

`test_history_search_isolated_and_error_instead_of_empty` seeds the same text
for two users. A query for one user returns only that user's row and asserts the
user filter in the generated ES request. A broken ES client produces tool status
`ERROR` with `search_unavailable`, never an empty-success result.

### 5. Pre-retrieval

`test_needs_history_pre_retrieval_fills_context_layer` resolves
`needs_history=true` and asserts the rewritten query is searched before the main
loop. The retrieved, turn-labelled snippet appears after raw history and before
the current round.

### 6. Privacy

`test_privacy_filter_removes_memory_from_ctrip_arguments` plants a shellfish
memory and calls the Ctrip Wendao remote MCP tool through `PluginHost`. The
outgoing spy receives neither the memory JSON nor the value text; it contains a
redaction marker instead.

### 7. Cleanup and compatibility

The deleted modules have no remaining source/config/script/evals imports.
`memory_node` is gone from the graph and the eval monkeypatch. Host tools remain
outside the plugin registry and are mounted on main only.

`test_memory_endpoints_candidates_and_old_chat_contract` verifies list, patch,
soft delete, export, promotion candidate confirmation, and an old `/api/chat`
turn with a fake LLM.

### 8. Full suite and environment cleanliness

Final full suite:

```text
683 passed, 12 failed, 2 skipped in 62.80s
```

The 12 failures are exactly the known live-LLM `403 Free quota exhausted`
conditions:

- `tests/test_intent.py::test_llm_chat_with_tools`
- `tests/test_intent.py::test_param_extract_travel_plan`
- `tests/test_intent.py::test_param_extract_incomplete`
- `tests/test_intent.py::test_param_extract_with_accumulated`
- `tests/test_intent.py::test_query_rewrite_with_history`
- `tests/test_intent.py::test_query_rewrite_unrelated`
- `tests/test_intent.py::test_intent_agent_travel`
- `tests/test_intent.py::test_intent_agent_chitchat`
- `tests/test_llm.py::test_llm_chat_returns_string`
- `tests/test_orchestrator.py::test_orchestrator_full_pipeline`
- `tests/test_orchestrator.py::test_orchestrator_handles_invalid_dest`
- `tests/test_parse_agent.py::test_parse_agent_returns_parsed_constraint`

The development `tripflow` DB has zero rows in `conversations`,
`conversation_messages`, `conversation_topics`, `memory_items`, and `outbox`.
The development ES indices `conv_messages`, `conv_topics`, and `memory_items`
each contain zero documents; the legacy `tripflow_memory` index is also empty.
Integration tests use `tripflow_test` and `tripflow_test_step3a_*` ES names.

## Deleted tests

These tests covered only the removed implementation:

- `tests/test_classifier.py`
- `tests/test_embedding.py`
- `tests/test_es_store.py`
- `tests/test_memory_integration.py`
- `tests/test_memory_models.py`
- `tests/test_memory_mq.py`
- `tests/test_memory_orch.py`
- `tests/test_mysql_store.py`
- `tests/test_redis_store.py`

`tests/test_chat_session.py` remains, but now tests the in-process legacy chat
cache instead of Redis-backed storage.

## Deviations and implementation notes

- Deterministic explicit memory statements are applied before the main reply so
  they can enter the stable prefix and be acknowledged in that same reply. The
  fast-model extraction still runs asynchronously only after the SSE `done`
  frame has been yielded.
- The resolver produces `rewritten` in the same model pass that selects topics.
  For more than 20 topics, the initial candidate prompt uses the incoming
  message; after the model returns, the host performs the required candidate
  recall again with `rewritten`. If ES is unavailable, the Step 2b literal
  topic-index behavior remains the fallback.
- The host appends the memory acknowledgement as a normal `text_delta` before
  `done` when the model did not include the required acknowledgement itself.
- `/api/chat*` now uses an in-process dialogue cache because the old Redis-backed
  `src/memory` stack was removed. Requests within the same backend process keep
  their multi-turn behavior; this is the legacy/eval compatibility path.
- `tests/test_plan_agent.py` was adjusted to construct an `APITimeoutError`
  request with a headers object because the installed OpenAI 3.66 client inspects
  `request.headers` while constructing that exception. The assertion about one
  attempt remains unchanged.

No conflict between the plan and the authoritative design was found.

## Frontend contract

All endpoints require login and `X-Requested-With: XMLHttpRequest`, including
GET endpoints.

### `GET /api/memory`

```json
{"items": [MemoryItem, ...]}
```

### `PATCH /api/memory/{id}`

Optional body fields: `category`, `value`, `scope`, `trip_id`, `status`,
`evidence`, `expected_version`. Returns one `MemoryItem`.

### `DELETE /api/memory/{id}`

Soft delete. Returns:

```json
{"archived": true, "item": MemoryItem}
```

### `GET /api/memory/export`

Returns an attachment named `tripflow-memory.json`:

```json
{"items": [MemoryItem, ...]}
```

### `GET /api/memory/candidates`

```json
{
  "candidates": [
    {
      "id": "stable-candidate-id",
      "category": "pace",
      "value": {"preference": "慢节奏"},
      "trip_ids": ["t1", "t2", "t3"],
      "memory_ids": ["m1", "m2", "m3"],
      "trip_count": 3
    }
  ]
}
```

### `POST /api/memory/candidates/confirm`

Request:

```json
{"candidate_ids": ["stable-candidate-id"]}
```

Response:

```json
{"items": [MemoryItem, ...]}
```

There are no new SSE event names. The host-only tools use the existing
`tool_call`/`tool_result` flow, and a first-write acknowledgement appears as an
ordinary `text_delta` before `done`.
