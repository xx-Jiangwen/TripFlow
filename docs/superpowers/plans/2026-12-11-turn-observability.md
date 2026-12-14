# Turn observability, minimal set

> For: Codex. Author: Claude (plan). Date: 2026-12-11.

## Goal

Every `POST /api/agent/chat` turn leaves one trace row: timings, token usage, tool outcomes, end reason. A per-user metrics endpoint and a CLI report turn those rows into the numbers the project has been missing: first-response P95, turn completion rate, tokens per turn, tool success rate.

The trace stores counts, names, statuses, durations and token counts only. No message text, no tool arguments, no credential values.

## Work items

### 1. Migration `scripts/migrations/009_turn_traces.sql`

Table `agent_turn_traces`, following the conventions of `003_agent_chat.sql`:

- `id BIGINT AUTO_INCREMENT PRIMARY KEY`
- `user_id`, `conversation_id` (nullable), `turn_index` (nullable), `request_kind VARCHAR(16)` (`message` | `confirm` | `lock` | `refresh`)
- `started_at DATETIME(3)`, `duration_ms INT`, `first_token_ms INT NULL` (request accepted → first `text_delta` sent; NULL when the turn produced no text)
- `outcome VARCHAR(24)`: `completed` | `need_input` | `confirm` | `max_steps` | `deadline` | `error` | `aborted` (client disconnected)
- `error_code VARCHAR(64) NULL`
- `llm_calls INT`, `prompt_tokens BIGINT NULL`, `completion_tokens BIGINT NULL`, `total_tokens BIGINT NULL` (NULL when the provider returned no usage; do not write 0 for unknown)
- `tool_calls INT`, `tool_failures INT` (TIMEOUT + ERROR)
- `models JSON` (model name → `{calls, total_tokens}`), `spans JSON` (list of `{kind, name, status, duration_ms, total_tokens?}`, capped at 200 entries and 64 KB)
- indexes on `(user_id, started_at)` and `(conversation_id, turn_index)`; traces are deleted with the user, not with the conversation.

### 2. `src/agent/trace.py` (new)

`TurnTrace` with counters and spans, a `ContextVar` for the current trace, and `record_llm(model, duration_ms, usage)` / `record_tool(name, status, duration_ms, agent)`. Spans are appended under a lock, because sub-agents and the planner run in their own tasks. `summarize()` returns the row.

### 3. Token usage in `src/llm.py`

- `LLMResponse` gets optional `prompt_tokens`, `completion_tokens`, `total_tokens`.
- Non-stream: read `response.usage`.
- Stream: ask for usage with `stream_options={"include_usage": True}` and read `chunk.usage` on the final chunk (it has no choices). If the provider rejects the option, retry that call once without it, remember on the instance that this provider does not support it so later calls skip it, and leave usage as None.
- Every path that reaches a provider (`chat_messages`, `_call_openai`, `_call_anthropic`, `chat_stream`, `chat_with_tools`) records into the current trace when one exists. Test fakes that return `LLMResponse` without usage keep working.
- Do not change `disable_thinking`, `response_format`, the temperature omission, timeouts or retries.

### 4. Tools and delegates in `src/agent/loop.py`

After each tool result, including nested sub-agent events, call `record_tool(name, status, duration_ms, agent)`. A delegate counts as one tool span plus its nested spans. No change to control flow or emitted events.

### 5. Turn lifecycle in `src/agent/router.py`

In `/api/agent/chat`: start a trace when the request is accepted; set the first-token time on the first `text_delta`; set the outcome from the `done` reason, the `error` event or a client abort; persist exactly one row in every exit path (lock stream, paused stream, main stream, errors). Confirm, lock and refresh requests are their own rows with their own `request_kind`.

Persisting a trace must never fail the chat: on failure log a warning with the exception type and continue.

### 6. Read side

- `GET /api/agent/metrics?days=7` (login + CSRF header, the caller's own rows): `turns`, `completion_rate` (completed / turns), `first_token_ms` p50 and p95, `duration_ms` p50 and p95, `tokens_per_turn` average and p95, `tool_success_rate`, `by_model`, `by_outcome`. Say whether percentiles are computed in SQL or Python.
- `scripts/metrics_report.py`: prints the same table for one user or all users over a period, reading the DSN from the environment like the other scripts.

### 7. Tests

- Unit: percentiles and aggregation on fixed rows; trace summarization; usage parsing for stream and non-stream with fake clients (no network).
- Integration with the fake LLM: a chat turn writes exactly one trace row with the expected outcome, tool counts and first-token time; turns ending in `need_input` and `confirm` record those outcomes; a failing trace store does not fail the chat and logs.
- Privacy: a turn whose input carries a canary string leaves no trace row containing it (also check tool arguments and plugin credentials).

### 8. Docs

`docs/AGENT_CONTRACTS.md`: the trace row contract. `ARCHITECTURE.md`: one paragraph.

## Constraints

- The working tree holds the user's uncommitted `config/models.yaml` (kimi model) and untracked directories, and may hold the Tianyi plugin switch (`src/plugin_host/`, `evals/`, tests, docs). Leave all of that alone.
- No real model calls and no real plugin endpoints.
- Do not commit, stage or push. Tests use the test database only; remove only rows you created.

## Acceptance (report evidence for each)

1. The migration applies on the test database and the table has the columns above.
2. The tests in item 7 pass; give the full backend suite counts.
3. One row per turn in every exit path, shown by test output.
4. `scripts/metrics_report.py` prints a table from seeded rows.
5. In the report, define each metric precisely (what "first response" and "completion rate" mean) and list what can only be filled by real runs.

## Deliverable

Code in place, uncommitted. Report in your `worker_done` with the evidence above.
