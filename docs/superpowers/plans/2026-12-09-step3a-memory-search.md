# Step 3a handover: long-term memory, ES derived index, history_search, src/memory shrink (backend only)

> For: Codex. Author: Claude (plan). Date: 2026-12-09.
> The authoritative design is `docs/superpowers/specs/2026-12-08-chat-plugin-agent-design.md`. The parts this step touches:
> - §8.1 principles;
> - §8.2 storage;
> - §8.3 `needs_history`;
> - §8.4 the retrieved-snippet layer;
> - §8.6 memory;
> - §8.7 ES as a derived index;
> - §8.8 failure semantics;
> - §8.10 the `src/memory` cleanup.
>
> D8 and D9 are confirmed by the user. Where this plan and the spec disagree, the spec wins; report the conflict.
>
> **Out of scope:**
> - frontend work, including the preferences page UI (backend endpoints only);
> - user-defined plugins and the evals suite (step 3b).

## Starting point (Step 2b, verified 2026-12-09)

- Steps 1–2b are uncommitted in the tree. Migrations run up to `007`. See the reports `docs/superpowers/reports/2026-12-09-step2{a,b}-backend-report.md`.
- Baseline: the full suite gives **724 passed, 12 failed, 3 skipped**. The 12 failures are the known live-LLM `403 Free quota exhausted` ones. Nothing else may go red, except tests that cover code this plan deletes. Those tests get deleted along with the code, and each one must be listed in the report.
- Environment rules are the same as in the 2a plan's "Environment rules" section:
  - use uv;
  - DB tests use `_client_on_test_db`;
  - every new table goes into `_truncate`;
  - the dev DB stays clean;
  - make no commits;
  - put no secrets in logs or SSE.
- ES runs on localhost:9200 with the IK plugin. See `scripts/init_es.py`. ES/IK versions must match each other.

## Work items

### 1. `memory_items` (spec §8.6)
- Add a new migration `008_...` that creates `memory_items` with exactly the fields listed in §8.6. Also add an `outbox` table: `id`, `aggregate`, `aggregate_id`, `op`, `payload`, `created_at`, `processed_at`, `attempts`, `last_error`.
- **Default scope by category, in code:**
  - `diet`, `mobility` and `home` default to global;
  - `companion`, `pace` and date-like categories default to trip;
  - when the category is unknown, use trip.
- **Write tiers (spec §8.6 table):**
  - `active` is only ever set by deterministic rules;
  - the model can only produce `proposed`;
  - `inferred` items never become hard constraints;
  - sensitive categories (`mobility`, religious diet) are accepted only from explicit user statements, and the `evidence` must quote the user's words.
- **Extraction** runs asynchronously after the reply is sent. It uses the fast model with JSON output, calls `memory_propose` internally, and then applies the rules above. When extraction fails, the error is logged and the turn is unaffected.
- **Built-in tool `memory_propose(category, value, evidence)`** (spec §7.2) is mounted on main only. It is a host-internal tool and is **never** exposed over MCP.
- **Usage acknowledgement:** when an active memory affects a reply, the context tells the model to mention it. A user correction in the next turn updates or archives the item. Implement the correction path deterministically wherever a rule can detect it, e.g. 「我其实吃海鲜」 against `diet` 不吃海鲜.
- **Batch promotion:** an item that repeats across ≥3 trips becomes a promotion candidate. Expose the candidates; promote nothing automatically.
- **Injection:** active memories go into the stable prefix. When they exceed the injection budget, recall by relevance through ES (item 2), with a deterministic fallback to the most recent ones when ES is down.
- **Privacy, enforced in code:** the host never adds profile or memory content to third-party plugin arguments. Add a deterministic test: plant a memory value, run a ctrip-wendao call, and assert the value is absent from the outgoing request arguments.
- **Endpoints**, all requiring login and CSRF and scoped per user:
  - `GET /api/memory`;
  - `PATCH /api/memory/{id}`;
  - `DELETE /api/memory/{id}` (soft delete, meaning `archived`);
  - `GET /api/memory/export`;
  - `GET /api/memory/candidates`;
  - `POST /api/memory/candidates/confirm` (batch).

### 2. ES derived index via transactional outbox (spec §8.7)
- Writes to `conversation_messages`, `conversation_topics` and `memory_items` add an outbox row **in the same transaction**.
- An index worker is started in the app lifespan. It has a health flag, does bounded retries, and records `last_error`. It indexes:
  - `conv_messages`, carrying `user_id`, `conversation_id`, `topic_id` and `trip_id`;
  - `conv_topics`;
  - `memory_items`.

  Write the new mappings with the IK analyzer. **Do not reuse** the broken `tripflow_memory` index or its field names.
- Every ES query filters by `user_id`, with no exceptions. Add a test for that.
- `scripts/reindex_from_mysql.py` does a full rebuild of all three indices from MySQL. It must be idempotent.
- Indexing lag is acceptable (see spec §8.7 for why).

### 3. `history_search(query, topic_id?)` (spec §7.2, §8.3, §8.4)
- A built-in tool mounted on main. It returns turn-labelled snippets.
- When ES is down it returns `ERROR`. **Never** return an empty result that pretends nothing was found (spec §8.8).
- Resolver pre-retrieval: when `needs_history` is true, the host runs `history_search(rewritten)` before the main loop and puts the hits in the "retrieved snippets" context layer (spec §8.4).
- Topic recall for the resolver: when there are more than 20 topics, recall the top-k topic blocks from ES using `rewritten`. This replaces the step 2b literal-match cut. Fall back to the 2b behaviour when ES is down.

### 4. `src/memory/` cleanup (spec §8.10, confirmed by the user)
- **Delete:**
  - the ES memory write and search path;
  - the Redis Streams MQ (`memory_mq`);
  - the regex classifier;
  - the `memory_node` in the LangGraph orchestrator, together with the `memory_context` wiring that nothing reads.
- **Keep:** the MySQL connection and the `users` table.
- **Migrate** `user_profiles` into `memory_items`. This goes in a migration or script that is idempotent. Drop `budget_pref_cny`.
- **Callers:** update all of them, including `src/api.py`, `src/orchestrator.py`, `evals/`, `src/chat_session.py` and `scripts/init_es.py`. Old `/api/chat*` must keep working, because evals use it.
- **Tests:** delete tests that only covered deleted code, and list them in the report.

## Acceptance (provide evidence for each in your report)

1. **Write tiers.** 「我不吃海鲜」 produces a global `active` item and the reply says 已记住. 「这次不想太累」 produces a trip-scoped item. A model-inferred preference stays `proposed` and is never injected as a hard constraint. A sensitive category without explicit user words is rejected.
2. **Correction path.** A correction in the next turn archives or updates the item. This must be a deterministic test.
3. **Outbox atomicity.** When the DB transaction rolls back, there is no outbox row. When the worker succeeds, the documents appear in ES and searching through the API finds them. The reindex script rebuilds the indices identically.
4. **Isolation.** `history_search` across users returns nothing from the other user. With ES down it returns `ERROR`, not empty.
5. **Pre-retrieval.** `needs_history` triggers pre-retrieval, and the hits appear in the assembled context layer.
6. **Privacy.** The privacy test above passes.
7. **Cleanup.** After the cleanup, grep shows no references to the deleted modules, and `/api/chat` still works with the fake LLM.
8. **Full suite.** Report the counts, with the known 12 failures listed separately. Also confirm the dev DB and the dev ES indices are clean of test data; use separate test index names or prefixes.

## Deliverable

Code and tests in place, uncommitted. Write a report to `docs/superpowers/reports/2026-12-09-step3a-backend-report.md` covering:
- files changed and files deleted;
- migrations;
- the ES index mappings;
- config keys;
- test results;
- deleted tests;
- deviations, with reasons;
- the frontend contract (memory endpoints, any new SSE fields).
