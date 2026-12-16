# Memory compression and forgetting

> For: Codex. Author: Claude (plan). Date: 2026-12-16.
> Slices 1–4 are dispatched: rules only, no model calls. Slices 5–6 are written down so the design is complete; do not start them.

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

## Slice 5: semantic merge (model proposes; do not start)

- For each user and multi-valued category, kNN over the user's active items for pairs with similarity ≥ `near` and different canonical keys, at most K pairs per user per run; classify with `classify_relations_with_llm`.
- `same` → card 「这两条是同一个意思吗？」; `conflict` → 「哪条对？」; `compatible` → nothing. No silent merge. Asked pairs are recorded so they are not asked again.

## Slice 6: forget command in chat (rules; do not start)

- Host rule for 「忘掉 / 别再记 / 删掉 (我的) 饮食 | 行动能力 | 常住地 | 同行 | 节奏 | 兴趣」: archive every active item of that category, reply with the count, point to the panel for hard delete.

## Constraints

- Slices 1–4: no chat model calls; no embedding requests.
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

## Deliverable

Code in place, uncommitted. Report in your `worker_done`.
