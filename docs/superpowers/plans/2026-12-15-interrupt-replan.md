# Interrupt and replan: queue by default, "send now" cancels the running turn

> For: Codex. Author: Claude (plan). Date: 2026-12-15.
> Repo: worktree `/Users/xiaoxin/orca/workspaces/TripFlow/trout`, branch `xx-Jiangwen/feat-agent-interrupt-replan` (pushed at `eea1419`). Backend and frontend.

## Why

Today a turn can only be stopped by the client closing the connection, and the server has no idea that a conversation has a turn running. A second `POST /api/agent/chat` for the same conversation starts a second turn next to the first (`begin_turn` only locks the conversation row while it allocates the turn index).

The product decision, taken from how Orca behaves: while an agent is working, a new message is **queued** on the client; **立即发送** interrupts the running turn and starts a new one with the new message. So the server needs three things:

1. one active turn per conversation, owned by the server and cancellable without a disconnect;
2. a fence so that a cancelled turn's late writes cannot land after the next turn has begun;
3. provenance on results, so results computed under old requirements cannot be locked into, or replanned from, a trip whose requirements have changed.

Point 3 is not only about interruption. With queueing it is the main path: the old turn finishes normally, then the queued "改成 5 个人" runs as the next turn. Two bugs exist today:

- `current_context` takes the itinerary artifact with the highest turn index as `previous_itinerary` regardless of trip or state. After "改去西安" the planner still receives the Chengdu itinerary as "上次生成的行程" (`src/agents/plan_agent.py`).
- `lock_artifact` locks an item from any flight, hotel or POI card of the conversation into the current trip. The planner then treats it as a hard constraint.

Verified on 2026-12-14 with read-only probes: cancelling `Orchestrator.run()` cancels the running LangGraph node within a millisecond; a client RST cancels the SSE generator in the same millisecond. The cancellation plumbing works. What is missing is the server-side owner, the fence and the provenance.

## 1. Turn registry and an explicit turn task

New `src/agent/turns.py`, a process-local registry:

- `ActiveTurn`: key (conversation id), `turn_index`, `reason` (set when a cancel is requested: `superseded`, `stopped`, `disconnected`), the task currently running for the turn, and a `closed` event.
- `TurnRegistry`: `get(key)`, `open(key)`, `rekey(turn, key)`, `close(turn)`, and a cancel that sets `reason` and cancels the attached task. `attach(task)` must cancel the task at once if a reason was already set.
- `TurnInProgress(TripError)`: code `turn_in_progress`, HTTP 409.
- A module-level registry instance, like the other in-process singletons; tests reset it.

`src/agent/router.py`:

- `AgentChatRequest` gains `interrupt: bool = False`, allowed only together with `message` (same rule as `refresh`).
- At the start of `agent_chat`, when `session_id` is given and a turn is active for it:
  - without `interrupt`: raise `TurnInProgress` (plain 409, before any stream);
  - with `interrupt`: cancel it with reason `superseded` and wait for it to close, bounded (5 s). If the wait times out, log a warning and continue: the fence in §2 is what makes that safe.
- Open a handle before `begin_turn` and re-key it to the conversation id right after `begin_turn` (no `await` between the two). `lock` and `confirm` requests follow the same rule: refused with 409 while a turn is active.
- The resolver call runs as a task attached to the handle, so an interrupt during the resolver (up to 8 s of LLM time) cancels it at once. If the pre-stream part is cancelled with a reason set, answer with a short stream: `session`, then `done {reason: "interrupted"}`. If it is cancelled without a reason (client gone), let it propagate. Close the handle on every pre-stream exit.
- The streaming part: run the existing `stream()` generator inside a task (`pump`) that forwards its items to a bounded queue; the response generator only reads that queue. Required properties:
  - the turn's work is owned by the task, not by the SSE response;
  - when the response generator ends because the client went away, it cancels the turn with reason `disconnected` using synchronous calls only (the server's cancel scope cancels awaits in that generator's cleanup);
  - the turn's final persistence (the rows of a cut-off turn) must finish before `closed` is set; the pump awaits it, shielded, with its own bound;
  - the response generator always terminates when the pump has finished, also when the queue is full at that moment;
  - `lock_stream()` and `paused_stream()` go through the same pump.
- Terminal events inside `stream()`: catch cancellation around the `runner.run(...)` loop. With reason `superseded` emit `done {reason: "interrupted"}`; with `stopped` emit `done {reason: "stopped"}`; with `disconnected` persist what was produced and set the trace outcome `aborted` as today. Nothing is emitted after the terminal event.
- New endpoint `POST /api/agent/chat/cancel` with body `{session_id}`: CSRF and login required, the conversation must belong to the caller (404 otherwise). It cancels the active turn with reason `stopped` and returns `{"cancelled": bool, "turn_index": int | null}`. It does not wait for the turn to close.
- `src/agent/trace.py`: add the outcomes `interrupted` and `stopped`, and map the new `done` reasons to them.

HTTP-level refusals stay as they are: login, CSRF, body shape, unknown conversation (404) and store unavailable (503) are plain statuses before any stream. `tests/test_api_error_contract.py` and `tests/test_auth_contract.py` must stay green.

## 2. Fence: late writes of a cancelled turn are refused by the database

New migration `scripts/migrations/014_conversation_fence.sql`: `conversations.fence_turn INT NOT NULL DEFAULT 0`, with a comment saying what it is.

- `begin_turn` sets `fence_turn` to the new turn index in the transaction that inserts the user row (it already holds `FOR UPDATE` on that row).
- A helper in `MySQLConversationStore` takes the conversation row `FOR SHARE` and compares `fence_turn` with the caller's turn index. Every turn-scoped write calls it first, in the same transaction, and raises `TurnFenced` on mismatch:
  `save_artifact`, `set_pending_confirm`, `set_pending_need_input`, `clear_pending_need_input`, `create_topic`, `switch_topic`, `apply_topic_state`, `record_turn_intent`, `save_topic_block`, `save_topic_index`.
  Add the `turn_index` parameter where a method lacks it (`switch_topic`, `save_topic_block`, `save_topic_index`).
- `finish_turn` is exempt from the comparison: it only appends the turn's own message rows, keyed by its turn index, and the interrupted turn's record must survive. It still takes the conversation row first so the lock order is uniform.
- Lock order: every transaction that touches conversation-scoped state locks the conversation row first. `apply_topic_state` currently locks topic and trip before updating the conversation; add the conversation lock at the top. Check the other writers for the same order.
- A `TurnFenced` in the turn pipeline ends the turn like a cancellation: `done {reason: "interrupted"}`, no further writes.
- No in-process shortcut replaces this check: "check, then write" across two awaits still lets a late write land, and it fails with more than one worker.

## 3. Provenance: results say which requirements they were computed under

- New helper, for example `src/agent/provenance.py`: `constraints_fingerprint(renderer, travel_state)` returns a short hash of the fields the renderer depends on.
  - `itinerary`: dest, origin, start_date, days, members, budget_cny, interests
  - `flight-list`: dest, origin, start_date, days, members
  - `hotel-list`: dest, start_date, days, members
  - `poi-list`: dest, interests
  - anything else: dest
- `current_context` also returns the trip's `state_version`.
- The router stores `trip_id`, `state_version` and `constraints` (the fingerprint) in the artifact's `provenance` when it saves an artifact. The turn's `run_context` is the source: the state does not change during a turn.
- `current_context` returns `previous_itinerary` only if that artifact's `trip_id` is the current trip and its `constraints` equal the fingerprint of the current state. Otherwise it is `None`.
- `lock_artifact` refuses with `Conflict` (409) when the artifact's `trip_id` is not the current trip or its `constraints` differ: "该结果卡片基于旧需求，已失效，请重新查询". A card that matches locks as before.
- `artifact_cards` reports `stale` per card against the current trip and state. `assemble_topic_context` marks such cards in the 结果卡片索引 line as "（旧需求下的结果）".
- `artifact_get` prefixes the excerpt with a one-line warning when the card is stale.
- When a turn superseded another one, the new turn's context gets one host-written system line: "上一轮在执行中被用户的新消息打断；其结果基于旧约束，除非仍然适用，不要直接沿用。"

## 4. MCP and the planner

No change is expected here; the probes showed cancellation reaches the LLM stream, ordinary tool calls and the planner graph. Do not restructure `src/plugin_host/`. If a test in §6 shows a call that is not cancelled, fix that one path and report it.

One small fix in `src/agent/loop.py`: `_run_trip_planner` calls `cleanup_progress(rid)` only on the cancel and deadline paths. Clean up on the success path too.

## 5. Frontend

The user edits `frontend/` while you work. Re-read each file before editing, keep the edits small, and put the queue logic in a new file.

- New `frontend/src/stores/queue.ts` with pure functions for a queue of pending messages (add, edit, remove, take first) and `frontend/src/stores/queue.test.ts`.
- `App.vue`:
  - sending while `busy` puts the message into the queue instead of returning;
  - when a stream ends with `done`, send the first queued message; after `error` or a user stop, pause the queue (items stay, nothing is sent automatically);
  - 立即发送 on a queued item: take it out of the queue, abort the running fetch with an "interrupting" flag so the notice reads "已按新需求重开" instead of "已停止", then send it with `interrupt: true`;
  - the stop button calls `POST /api/agent/chat/cancel` first, then aborts;
  - a 409 `turn_in_progress` puts the message back at the front of the queue; it is retried when the running stream ends, at most three times.
- `Composer.vue`: allow sending while busy (the parent decides queue or send) and show the "已排队" list above the input, each item with edit, delete and 立即发送.
- `frontend/src/stores/chat.ts`: a reducer case for the interrupted notice.

## 6. Tests

Backend (use the test database, never the dev database):

- registry and interrupt:
  - a second request while a turn is active answers 409 `turn_in_progress`; with `interrupt: true` the old turn's in-flight tool sees cancellation, the old stream ends with `done {reason: "interrupted"}` and emits nothing after it, and the new turn starts afterwards;
  - the cancel endpoint ends an in-flight turn with `done {reason: "stopped"}` without the client disconnecting;
  - an interrupt during the resolver cancels the resolver call.
- fence:
  - after the new turn's `begin_turn`, a late `save_artifact`, `set_pending_confirm` and `apply_topic_state` from the old turn are refused, and `get_conversation` shows no such artifact;
  - the interrupted turn's own message rows are still persisted;
  - a tool that swallows cancellation: the interrupt still returns within the bound, the new turn starts, and the straggler's late write is refused.
- provenance:
  - after a change of requirements, `previous_itinerary` is `None` and a lock on an earlier card is 409; with unchanged requirements both behave as before;
  - stale cards are marked in the assembled context.
- the existing deadline, artifact and error-contract tests stay green.

Frontend: `npm test` covers the queue functions and the interrupted notice.

## 7. Docs

`docs/AGENT_CONTRACTS.md`: the new `done` reasons, the 409, the cancel endpoint, the fence column, and the provenance fields.

## Constraints

- Interpreter: this worktree has no `.venv`. Run from the worktree root with `/Users/xiaoxin/Developer/TripFlow/.venv/bin/python -m pytest …`. For the frontend, Node is at `~/.local/node/bin` (put it on `PATH`; there is no brew). No new dependencies; if one turns out to be needed, stop and report.
- Database: the migration is additive, but run it only against the test database. Set `TRIPFLOW_MYSQL_DSN` to the test DSN before entering `TestClient` (pattern in `tests/test_auth_contract.py`). Never write to the dev database `tripflow`; the user picks the migration up when they next start the app.
- A backend with the current code may be running on port 8000 and a frontend dev server on 5173: do not stop or restart either. If you need a backend, run your own on 8010 against the test database.
- No real model calls, no Tianyi or Ctrip calls. Use fakes, as the existing agent tests do.
- The user edits this tree while you work. Re-read a file before editing it. Touch only the files this plan names. Do not commit, stage, stash, reset, checkout or reformat anything. `config/models.yaml` is the user's and is read-only.
- Out of scope: a server-side queue; steering without cancellation; more than one worker process (the registry is in-process; the fence is not); a planner mode that revises a previous itinerary with a diff of what changed; the `guide-list` renderer.

## Acceptance (report evidence for each)

1. The interrupt and cancel tests, the fence tests and the provenance tests above, with counts. Full backend suite with `TRIPFLOW_XHS_DIR` set, compared with the 813 passed / 23 skipped baseline.
2. One end-to-end demonstration with fakes, printed as a timeline: turn N runs a slow tool, an `interrupt: true` request arrives, turn N ends with `done {reason: "interrupted"}`, turn N+1 starts, a late artifact from turn N is refused, and `get_conversation` shows no artifact from turn N after the fence.
3. The frontend: `npm test` result, and what you changed in `App.vue` and `Composer.vue`.
4. Files changed, the migration file, and anything left open or done differently from this plan.

## Deliverable

Code in place, uncommitted. Report in your `worker_done`.
