# Memory compression and forgetting

> For: Codex. Author: Claude (plan). Date: 2026-12-16.
> Slices 1–4 are done and committed (`cb90d49`). Slices 5–6 are dispatched.

## Goal

- **Compression**: the same constraints take fewer tokens and fewer rows.
- **Forgetting**: memories that no longer hold leave, reversibly first (archive), irreversibly only on an explicit user action or after a retention window.
- Everything destructive is deterministic and rule-driven. The model is used in exactly one place (slice 5) and only proposes.

## What exists today (verified)

- `memory_items`: `id, user_id, scope, trip_id, category, value, source, status, evidence, updated_at, version`. No `created_at`, no expiry.
- `outbox.op` is `VARCHAR(16)`; the worker already handles `op == "delete"` (`src/memory/search.py`, `_process_row`); the store only enqueues `upsert`.
- `GET /api/memory` returns every status; the panel hides `archived`. `PATCH /api/memory/{id}` can already set `status`, so restore exists but is not exposed. `DELETE /api/memory/{id}` archives.
- `active_for_context`: active items with scope `global` or the current trip; budget 600 tokens estimated as `estimate_tokens(str(value)) + 12` per item; over budget it uses hybrid recall, then fits.
- `_memory_context` renders one line per item: `- [{category}] {human_value}`.
- `trips`: `start_date`, `end_date` (NULL without a start date, otherwise `start + days − 1`, recomputed in `apply_topic_state`), `status` (`draft` | `active`), `archived_at`, `updated_at`. There is no lifecycle code.
- `days` is a single int. `_heuristic_params` takes the first number directly followed by 天 / 日游, so 「3至5天」 gives 5 and 「三天到五天」 gives 3.
- Development data: 15 trips (11 without `end_date`), 0 active memories, 6 proposed; the ES index holds 29 documents that no longer match MySQL.

## Slice 1: trip lifecycle and expiry (rules)

### 1.1 Trip lifecycle function

`src/trips/lifecycle.py`:

```python
def trip_lifecycle(trip: Mapping[str, Any], today: date,
                   *, last_planned_day: date | None = None) -> TripLifecycle
```

`TripLifecycle` has `state` (`planning` | `ongoing` | `ended`), `ended_on: date | None`, `reason: str`.

| # | Condition | state | ended_on | reason |
|---|---|---|---|---|
| 1 | `archived_at` is not null | ended | date of `archived_at` | `trip_deleted` |
| 2 | `status == 'ended'` | ended | date of `updated_at` | `user_marked` |
| 3 | `end_date` not null and `end_date < today` | ended | `end_date` | `end_date_passed` |
| 4 | `end_date` null, `start_date` not null, and the window end is before today | ended | window end | `start_date_passed` |
| 5 | both dates null and `updated_at` is more than 180 days old | ended | `updated_at` + 180 days | `inactive` |
| 6 | `start_date <= today <= end_date` (or the window end) | ongoing | — | |
| 7 | otherwise | planning | — | |

- Window end for rule 4: `last_planned_day` (the latest `itinerary_days.day_date`) when present, otherwise `start_date + 14 days`.
- Pure function, no I/O. Tests use dates relative to `today`; no hard-coded calendar dates.

### 1.2 End date uses the upper bound of a range

- Trip state gains `days_min` and `days_max`. `days` stays and equals `days_max`.
- 「3至5天」, 「3到5天」, 「3-5天」, 「三到五天」 give min 3, max 5; a single number gives both. `_heuristic_params` recognises the range forms. A model-provided `days` that is a string or a list is validated by the host into the same pair and never stored raw.
- `apply_topic_state`: `end_date = start_date + days_max − 1`.
- Start-date range: only the narrow pattern 「X号或Y号」 / 「X号到Y号」 takes the later date. Two unrelated dates in one message (「20号去，21号回」) keep today's behaviour.
- `_topic_date_range` and `_dates_overlap_or_missing` in the resolver use `days_max`, so a trip is not split in two because of the lower bound.

### 1.3 `expires_at`

- Migration `scripts/migrations/011_memory_expiry.sql`: `ALTER TABLE memory_items ADD COLUMN expires_at DATETIME(3) NULL`, `ADD KEY idx_memory_expiry (user_id, status, expires_at)`. Do not add `created_at`; age is measured from `updated_at`.
- `MemoryItem` gains `expires_at: str | None`.
- Values:

  | Item | `expires_at` |
  |---|---|
  | active, scope `trip`, trip known, trip ended | `ended_on` + 30 days; 0 days for `trip_deleted` |
  | active, scope `trip`, trip known, trip not ended | NULL |
  | active, scope `trip`, no `trip_id` | `updated_at` + 180 days |
  | active, scope `global` | NULL (diet, mobility, home never expire on their own) |
  | proposed | `updated_at` + 14 days |

- Set on write: `create` computes it for proposed items; `apply_topic_state` refreshes it for that trip's trip-scoped items whenever it recomputes `end_date`; the maintenance job covers everything else. Confirming a proposal clears it unless the trip rule applies.

### 1.4 Read path

- `list_items` for `status="active"` and `status="proposed"`, and `active_for_context`, exclude rows with `expires_at <= NOW()` without writing anything. An expired item is never injected, even if the job has not archived it yet.
- Queries for `status="archived"` are not filtered.

### 1.5 Maintenance job

- CLI: `python -m src.memory.maintenance [--dry-run] [--user-id ID]`. Idempotent, per user, prints counts.
- In-process: a loop started in the backend lifespan (once at startup, then every 24 hours), guarded by a Redis lock `tripflow:memory:maintenance` (TTL 1 hour) so several instances do not run it twice. A failure is logged and never affects a turn. It is on by default and off when `TRIPFLOW_MAINTENANCE` is `0` or `off`; the test suite and any temporary backend must set it off.
- Order per user:
  1. refresh `expires_at` for trip-scoped items from `trip_lifecycle`;
  2. archive active and proposed items with `expires_at <= NOW()`, writing `evidence.forgotten = {"reason": ..., "at": ..., "trip_id": ...}`;
  3. restore items archived with reason `end_date_passed`, `start_date_passed` or `inactive` whose trip is no longer ended;
  4. slices 2 and 4 hook in here.

### 1.6 Panel

- "已归档" section listing archived items with reason and time; 恢复 (existing `PATCH` with `status: active`) and 彻底删除 (slice 2).
- Trip state badge from `trip_lifecycle` (规划中 / 进行中 / 已结束); "标记为已结束" sets `trips.status = 'ended'`.

### 1.7 Tests

- One test per lifecycle row, relative dates; range parsing; `end_date` from `days_max`; expiry values per row of the table; read-path filter; job idempotency (second run changes nothing); restore after the trip is extended; panel section.

## Slice 2: hard delete, purge, index reconciliation (rules)

- `MemoryStore.purge(user_id, memory_id)`: `DELETE FROM memory_items` and `enqueue(cur, "memory_items", id, "delete", {})` in one transaction. The worker already handles `op == "delete"`.
- `DELETE /api/memory/{id}/purge` with CSRF; the panel's 彻底删除 asks for confirmation. `DELETE /api/memory/archived/purge` empties the user's archived items.
- Maintenance: archived rows with `updated_at` older than 90 days are purged.
- Index reconciliation: list the `memory_items` document ids in ES, compare with the MySQL ids, delete the documents MySQL no longer has; dry-run prints the count. The stale documents in the development index are an example.
- Tests: purge removes the row and enqueues `delete`; the worker removes the document; reconciliation deletes only missing ids; purge requires the owner.

## Slice 3: per-category digest (rules, no data change)

- `render_memory_context(items) -> (text, tokens)` in the memory package, used by both `_memory_context` and the budget estimate in `active_for_context`.
- A category with more than 5 active items renders as one line of canonical keys, most recently updated first: `- [diet] 不吃 海鲜；不吃 辣；不吃 花生`. Fewer items keep the current line format. Items whose `canonical_key` is `None` keep their own line.
- The budget is estimated from the rendered text. Measured on 10 diet items: 185 tokens today, 61 as a digest.
- Tests: rendering per category, polarity kept, estimate matches the rendered text, unknown keys fall back to their own line.

## Slice 4: exact merge and evidence shrink (rules)

- In the maintenance job, per user: group active items by `(category, canonical_key)` for keys that are not `None`; global items across all trips, trip-scoped items only within the same `trip_id`. If a group has more than one item, keep the one with `source == user_explicit`, then the oldest `updated_at`; archive the others with `evidence.merged_into = <keeper id>`; append their quotes to the keeper (cap 5).
- Items unchanged for 60 days keep only their last 2 evidence quotes.
- Tests: the explicit item survives; no merge across trips; unknown keys are never merged; idempotent.

## Slice 5: semantic merge (model proposes, user decides)

The write-time band already asks about paraphrases as they arrive. This slice does the same for pairs that already exist, in the maintenance job.

### 5.1 Candidate pairs

In the maintenance job, per user, after expiry, restore, purge and exact merge:

- multi-valued categories only (diet, mobility, interest); active items only; trip-scoped items are paired only within the same `trip_id`;
- for each item, `find_similar_memory` with its canonical phrase; keep neighbours with similarity ≥ `near` and a different canonical key; pairs are unordered and de-duplicated; items without a vector simply do not appear;
- at most `memory.semantic.merge_pairs_per_run` pairs per user per run (default 5), highest similarity first;
- skipped when `memory.semantic.llm_relation` is off, when no LLM is configured, or in `--dry-run`; dry-run prints the candidate pairs and makes no model call.

### 5.2 Classification

`classify_relations_with_llm(llm, statement, existing)` with the older item as the statement and up to 3 neighbours as existing. Invalid output or a failed call skips the pair. `compatible` records nothing.

### 5.3 Questions

Migration `scripts/migrations/012_memory_merge_questions.sql`:

`memory_merge_questions(id CHAR(36) PK, user_id VARCHAR(128), kind VARCHAR(16), item_a CHAR(36), item_b CHAR(36), question TEXT, options JSON, status VARCHAR(16), asked_at DATETIME(3) NULL, created_at DATETIME(3), UNIQUE KEY (user_id, item_a, item_b))`

- `item_a` is the older item, `item_b` the newer. `status` ∈ `open`, `asked`, `resolved`, `dismissed`, `stale`.
- `same`: 「你之前记的是『A』，还记了『B』。这两条是同一个意思吗？」 options 同一个意思 / 两条都留.
- `conflict`: 「你之前记的是『A』，还记了『B』。哪一条对？」 options 保留旧的 / 保留新的 / 两条都留.
- A pair that already has a row is never asked again.

### 5.4 Asking

- At the start of a chat turn, when no memory question is pending, take the user's oldest question with status `open`, or `asked` more than 30 days ago.
- Put it in the conversation's pending slot with `kind: "memory"`, `relation: "merge_same"` or `"merge_conflict"`, `question_id`, `existing_id` (item_a), `new_id` (item_b), both texts and the options; mark it `asked`; emit a `need_input` card.
- One question per turn. If the next message is not an answer, the pending slot closes as it does today, and the question is not asked again for 30 days.

### 5.5 Answering (host work, no model call)

- `merge_same` + 同一个意思: archive item_b with `evidence.merged_into = item_a` and append item_b's quote to item_a; status `resolved`.
- `merge_conflict` + 保留旧的: archive item_b; 保留新的: archive item_a; status `resolved`.
- 两条都留: status `dismissed`.
- The job marks a question `stale` when either item is no longer active.

### 5.6 Tests (fakes)

Pair finding with a fake index; the cap; dry-run without a model call; classification mapping for same / compatible / conflict and for a failed call; asked once and the 30-day cooldown; each answer and the resulting rows; stale; flags off produce no questions.

## Slice 6: forget command in chat (rules)

### 6.1 Rule

`forget_requests(text)` in `src/memory/rules.py` returns the categories and the intent:

- intent `forget` for 「忘掉 / 删掉 / 删除 / 清除 (我的) X」: archive now.
- intent `never` for 「别再记 / 不要再记 / 以后别记 (我的) X」: archive now and stop recording that category.
- X maps: 饮食 / 忌口 / 过敏 / 吃的 → diet; 行动能力 / 腿脚 / 走路 → mobility; 常住地 / 住址 / 住哪 / 城市 → home; 同行 / 同伴 / 和谁 → companion; 节奏 / 快慢 → pace; 兴趣 / 爱好 / 喜欢 → interest.
- 「所有 / 全部 (记忆)」 → all six.
- Only first-person requests count; a question (「怎么删掉记忆？」) and a third person (「我朋友不吃辣」) do not.

### 6.2 Action

In the router, before the write path, host work, no model call:

- archive every active and proposed item of the requested categories with `evidence.forgotten = {"reason": "user_requested", "at": ...}`;
- for intent `never`, record the categories in `memory_suppressions` (migration `013_memory_suppressions.sql`: user_id, category, created_at, PK (user_id, category));
- in the same turn, explicit and parsed statements of an affected category are not written;
- a note at DONE: 「已按你的要求不再记录 X，共归档 N 条。」 for `never`, 「已归档 N 条 X 记忆。」 for `forget`, followed by 「可以在"我的偏好"的已归档里恢复或彻底删除。」

### 6.3 Suppression

- `apply_explicit_detailed`, `propose` and the parse fallback skip suppressed categories; `apply_explicit_detailed` reports them so the note can say 「按你的要求未记录」.
- 「可以记我的饮食了」 / 「恢复记录我的饮食」 removes the suppression.
- The panel lists suppressed categories with a 恢复记录 button (`DELETE /api/memory/suppressions/{category}`).

### 6.4 Tests

Each phrase and its category; questions and third persons ignored; archive counts; suppression blocks writes and proposals in all three paths; a same-turn statement is not written; unsuppress by phrase and by endpoint; panel.

## Constraints

- Slices 1–4: no chat model calls; no embedding requests. Slices 5–6: at most 10 real chat model calls in total for a smoke check; every other check uses fakes. The maintenance `--dry-run` never calls a model.
- Do not stop or restart the shared Elasticsearch on 9200, the backend on 8000 or the frontend on 5173. Temporary backends on other ports must set `TRIPFLOW_MAINTENANCE=0`.
- Never read, print or modify `.env`. `config/models.yaml` is the user's file: leave it alone.
- Tests use the test database and the test index prefix only. Do not run the maintenance CLI against the development database.
- Do not edit this plan file. Do not commit, stage or push.

## Acceptance (report evidence for each)

1. The migration applies on the test database; `memory_items.expires_at` exists with its index.
2. Lifecycle tests per row; range parsing examples with the resulting `end_date`.
3. Expiry values per row; read-path filter test; job output on a seeded test user (dry-run, then real), second run no-op, restore after extending the trip.
4. Purge: row gone, outbox row with op `delete`, document gone after the worker runs; reconciliation dry-run count on the test index.
5. Digest: rendered text for a seeded user and the token estimate before and after.
6. Exact merge: seeded duplicates become one active item, the others archived with `merged_into`; cross-trip and unknown-key cases untouched.
7. Panel: archived section, restore, purge; frontend test counts; `npm run build`.
8. Full backend suite counts with live-model tests skipped; frontend test counts.
9. Files changed, migration added, config and environment keys, anything slice 5 depends on.
10. Merge: candidate pairs on a seeded user (dry-run output, no model call), classification with a fake model for same / compatible / conflict and for a failed call, card text and options, each answer with the resulting rows, asked once and the cooldown, stale.
11. Forget: the phrase table, archive counts, suppression in the three write paths, a same-turn statement, unsuppress by phrase and by endpoint, the panel.
12. The final backend suite counts with live-model tests skipped; frontend test counts; `npm run build`.

## Deliverable

Code in place, uncommitted. Report in your `worker_done`.
