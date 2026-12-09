# Step 2a handover: sub-agents, confirm gate, remote plugins (backend only)

> For: Codex. Author: Claude (plan). Date: 2026-12-09.
> Authoritative design: `docs/superpowers/specs/2026-12-08-chat-plugin-agent-design.md` (§5, §7, §8.9, §10, §11, §13, §14 "第 2 步", §15). Where this plan and the spec disagree, the spec wins; report the conflict.
> **Out of scope here**: any frontend work (the chat UI moves to the user's new WorkBuddy-style frontend, location TBD); Turn Resolver, topic blocks and `artifact_get` (those are step 2b, a separate handover).

## Starting point (Step 1, verified 2026-12-09)

- Backend in place, uncommitted: `src/plugin_host/{manifest,registry,runtime,outcome}.py`, `src/agent/{loop,router,store,transcript,events}.py`, `LLM.chat_messages` in `src/llm.py`, migrations `003`–`005`, built-in packages `plugins/builtin/{flight-hotel-mock,poi-search}`, test fakes in `tests/agent_fakes.py`.
- Baseline: full suite **704 passed, 12 failed, 3 skipped**. The 12 failures are all live-LLM `403 Free quota exhausted` (`test_intent.py`, `test_llm.py::test_llm_chat_returns_string`, two in `test_orchestrator.py`, `test_parse_agent.py::test_parse_agent_returns_parsed_constraint`). Nothing else may go red.
- Read the Step 1 modules before you change them. Extend them; do not build parallel versions.

## Environment rules

- Python: `.venv/bin/python`, `.venv/bin/pytest`. There is no pip in the venv; install with `~/.local/bin/uv pip install --python .venv/bin/python <pkg>` and declare it in `pyproject.toml` (`tests/test_declared_dependencies.py` enforces this).
- MCP SDK is `mcp==2.3.0`. Read the API from `.venv/lib/python3.12/site-packages/mcp`, not from memory, especially the streamable-http client.
- MySQL, Redis and ES run on localhost. DB-backed tests must run, not skip. For API tests, use the pattern `_client_on_test_db` in `tests/test_auth_contract.py`: set `TRIPFLOW_MYSQL_DSN` to the `trip_dsn` fixture **before** entering `TestClient`. Otherwise the lifespan pools the dev DB. Add new tables to `_truncate` in `tests/conftest.py`. At the end, check that the dev DB `tripflow` gained no test rows.
- The working tree has many uncommitted user changes. Do not commit, stash, reset, checkout or reformat unrelated files.
- Never put tokens or secrets in the repo, logs, exceptions or SSE payloads.

## Work items

### 1. Sub-agents as `delegate_*` tools (spec §7.1, §7.2, §7.4)
- `config/agents.yaml`: `main`, `transport` (mounts `flight-hotel-mock`, `ctrip-wendao`), `research` (mounts `poi-search`; travel-guides is optional and may be skipped if no package exists yet), `trip_planner` (type `graph`).
- Main sees `delegate_transport`, `delegate_research`, `delegate_trip_planner` plus directly mounted tools. A one-off query may still call a plugin tool directly (decision D2 ②).
- Sub-agents run the same `AgentRunner` with their own mount set and system prompt. **They cannot delegate**: the host strips `delegate_*` from their tool list (enforced in code).
- Return a `SubAgentReport` (spec §7.4). The main agent sees only the report summary. Artifacts produced inside the sub-agent go to the UI as normal `artifact` events and are persisted.
- Parallel `delegate_*` calls in one step run concurrently under the existing concurrency cap.
- SSE: sub-agent tool calls are nested under the parent call id (add `parent_call_id` to `tool_call`/`tool_result` events). Update the SSE contract test.

### 2. `trip_planner` adapter (spec §7.1, §16 row 4)
- Wrap the existing `Orchestrator.run(...)` in `src/orchestrator.py`, and forward its progress as `progress` events.
- Skip the graph's internal mock flight/hotel nodes. Flights and hotels only enter planning as user locks (§8.9).
- Mapping: incomplete params → `NEED_INPUT` with the missing fields; an error itinerary → `ERROR`. Don't treat a truthy error itinerary as success (there is a known guard in `src/api.py`).

### 3. NEED_INPUT pause/resume and confirm gate (spec §7.3, §7.5)
- `NEED_INPUT` or `confirm_required` **ends the turn in host code**, not just in the prompt.
- Store `pending_need_input {topic_id?, slot, question, options[]}` and `pending_confirm {call_id, plugin, tool, args}` on the conversation row (new migration `006_...`).
- `POST /api/agent/chat` accepts exactly one of `{message}`, `{confirm:{call_id, approve}}`, `{lock:{artifact_id, item_index}}`; anything else is 422. On confirm, the host executes the tool (or records `DENIED`) and resumes the main loop with that tool result.
- A stale or foreign `call_id` returns 409 or 404 and must never execute.

### 4. `trip-workspace.save_itinerary` (spec §10)
- Built-in in-process plugin with `confirm: true` on `save_itinerary`. It writes through the existing `TripService` (`/api/trips` backend) as the current user.
- End-to-end test: the call → `confirm_required` → approve → trip exists for that user; deny → no trip, outcome `DENIED`.

### 5. Lock message → TravelState (spec §8.9)
- `{lock:{artifact_id, item_index}}` loads the artifact, checks it belongs to this user and conversation, and writes into the current trip's `travel_state` via `src/state/updates.add_lock`, bumping `state_version`.
- The model cannot lock. No tool exposes locking.
- Demo artifacts may be locked, but the lock keeps `dataClass: demo`.

### 6. Remote MCP + auth + ctrip-wendao (spec §5.1 auth, §5.4, §10, §13)
- `src/plugin_host/auth.py`: per-user plugin credentials in MySQL, encrypted with Fernet. The key comes from `TRIPFLOW_SECRET_KEY`; without it, credential endpoints return 503. Never log or echo tokens. Token values are never returned by any API.
- Add a streamable-http runtime with a per-call timeout and a connection lifecycle as in §5.4. Map auth failures (401/403 from the remote) → `NEEDS_AUTH`, which is **not retried** and emits SSE `auth_required`.
- `plugins/builtin/ctrip-wendao`: a WB-format package mirroring the user's installed connector:
  - `mcp.json` is `{"type":"streamable-http","url":"https://online.ctrip.com/newmedia/wendao/mcp"}`;
  - auth header is `Authorization: Bearer <API_KEY>`;
  - the single tool is `search_info(query, token?)`;
  - the result is JSON whose `result` field is Markdown, rendered with the `markdown` renderer;
  - links and prices are kept verbatim, and only `result` is shown.

  Reference package, read-only: `~/.workbuddy/plugins/cache/workbuddy-connector-plugins-official/wendao-partner-workbuddy-connector/`.
- Minimal plugin API (spec §11.2), backend only:
  - `GET /api/plugins` lists plugins with enabled/connected state;
  - `PUT /api/plugins/{id}/enabled` toggles a plugin;
  - `PUT /api/plugins/{id}/auth` sets credentials (fields per `token-schema.json`);
  - `DELETE /api/plugins/{id}/auth` removes them;
  - `POST /api/plugins/{id}/test` tests the connection.

  All endpoints require login and CSRF and are per user.
- Tests:
  - Run a local streamable-http fake server with the MCP SDK that returns the wendao-shaped JSON → markdown artifact.
  - Fake server returns 401 → `NEEDS_AUTH` + `auth_required`, with no retry.
  - A timeout → `TIMEOUT`.
  - The token never appears in captured logs, SSE text or exception messages.

  The real ctrip service is a manual smoke test only and is not in CI.

## Acceptance (put evidence for each in your report)

1. Scripted fake LLM: 「下周六上海去东京，帮我看机票再排 4 天行程」. The main agent calls `delegate_transport` and `delegate_trip_planner` in one step. Transport returns a flight-list artifact with the demo marker; the planner returns `NEED_INPUT` or an itinerary. The SSE sequence is asserted in a test.
2. Without ctrip credentials: `auth_required` appears and the tool is not retried. With credentials set through the API, the fake wendao server returns a markdown artifact.
3. Confirm gate approve and deny paths for `save_itinerary`. Stale `call_id` → no execution.
4. Lock writes TravelState, and the version increments. A foreign artifact → 404.
5. Sub-agents cannot see `delegate_*` (deterministic test).
6. Full suite: report counts with the known 12 failures listed separately. The dev DB stays clean.
7. List the manual smoke steps for the real ctrip-wendao endpoint (the user supplies the API key).

## Deliverable

Code and tests in place, uncommitted. Report:
- files changed;
- new migrations and dependencies;
- test results;
- deviations from the spec, with reasons;
- anything the frontend will need, such as new SSE fields and endpoints.
