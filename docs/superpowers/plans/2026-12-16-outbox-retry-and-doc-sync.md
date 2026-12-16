# Outbox retry that survives an index outage, and spec decision sync

> For: Codex. Author: Claude (plan). Date: 2026-12-16.

## Part 1: outbox retry

### Problem

`OutboxWorker` in `src/memory/search.py` ticks every 0.4 s, selects rows with `processed_at IS NULL AND attempts < 8`, and on any failure increments `attempts`. When Elasticsearch is unreachable the failure is immediate, so a row uses up its 8 attempts in about 3 seconds and is never selected again, even after Elasticsearch recovers. A five-minute outage therefore leaves every row written during it unindexed until someone runs `scripts/reindex_from_mysql.py`.

Writes are safe (MySQL is the source of truth, the outbox row stays), but recovery is not automatic.

### Design

1. **Two failure classes**, decided by an explicit function, not by message text.
   - *Index unavailable*: connection error, timeout, 5xx, any transport-level exception from the Elasticsearch client. Do not increment `attempts`. Record `last_error`. Open a circuit breaker.
   - *Document rejected*: 4xx from Elasticsearch, serialization or mapping error, unknown aggregate. Increment `attempts`. After `max_attempts` the row is dead and no longer selected, as today.
   - If a type is ambiguous, classify it as unavailable. Losing a row is worse than retrying a bad one.
2. **Circuit breaker.** After an unavailable error the worker stops selecting rows until a health check on the index client succeeds. Check at 1 s, 2 s, 4 s, capped at 30 s. On success, resume with the oldest pending row. While open, `healthy` is false and exactly one warning is logged per state change.
3. **No schema change.** Rows that already exhausted their attempts before this change stay dead. Report how many such rows exist in the development database (read-only count) and give the one-line SQL that requeues them. Do not run it.
4. **Visibility.** `scripts/metrics_report.py` prints an "Outbox" section: pending, dead, and the age of the oldest pending row in seconds. Log one error when the dead count goes from 0 to more than 0.
5. **Tests with a fake index client. No real Elasticsearch.**
   - Unavailable for 200 ticks, then healthy: every row enqueued during the outage is indexed after recovery, and the outage did not increment `attempts`.
   - A document that always returns 4xx becomes dead after `max_attempts`; other rows keep flowing.
   - While open, the breaker makes at most one health check per second and closes on recovery.
   - The report shows the Outbox section from seeded rows.
6. `scripts/reindex_from_mysql.py` stays the full-rebuild path. Confirm in the report that it writes straight to the index and does not depend on outbox rows.

### Constraints

- Do not stop or restart the shared Elasticsearch on port 9200, the backend on 8000 or the frontend on 5173.
- Do not run the requeue SQL.
- Do not touch `config/models.yaml` or `.env`. Never print key material.
- Tests use the test database only. Do not commit, stage or push.

## Part 2: spec decision sync (docs only)

In `docs/superpowers/specs/2026-12-08-chat-plugin-agent-design.md`:

- **Line 15, decision D3**: rewrite the decision text to the current state. The Mock flight/hotel plugin stays as the demonstration of the plugin mechanism with the host-forced 「演示数据」 label. The default real plugin is 天翼出行 (`tianyi-travel`). 携程问道 stays in the repository, off by default. Keep the row's other columns and the dated note at line 25.
- **Decision D2, item ④**: keep the decision and append the implementation status in the same cell: 当前一次规划一个目的地，多城市尚未实现.
- **Line 332**: the example `issues` string names 携程问道; change the plugin name to 天翼出行.

Do not rewrite other sections. Do not touch the step reports or the plans.

## Acceptance (report evidence for each)

1. The tests in item 5 pass. Give the full backend suite counts, run with the live-model tests skipped.
2. The metrics report shows the Outbox section.
3. `git diff` for the spec shows only the three edits above.
4. Report: files changed, the dead-row count in the development database, the requeue SQL, anything left open.

## Deliverable

Code and docs in place, uncommitted. Report in your `worker_done`.
