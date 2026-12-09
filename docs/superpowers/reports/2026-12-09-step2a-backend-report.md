# Step 2a backend handoff report

Date: 2026-12-09

## Delivered

- Added `main`, `transport`, `research`, and graph-based `trip_planner` agent definitions.
- Added `delegate_transport`, `delegate_research`, and `delegate_trip_planner`; delegated calls run through the existing host under the same concurrency limit.
- Added the `SubAgentReport` protocol and nested SSE tool events via `parent_call_id`.
- Added host-enforced `NEED_INPUT` and write-confirmation pauses, persisted on the conversation.
- Added `trip-workspace.save_itinerary`; approval and denial both resume the main loop.
- Added structured lock messages that write to the current trip's `travel_state` and increment `state_version`.
- Added encrypted per-user plugin credentials, per-user enabled state, streamable-HTTP runtime, and `ctrip-wendao`.
- Added the plugin management API required by the plan.
- Kept all frontend files unchanged.

## Files changed

- `config/agents.yaml`
- `pyproject.toml`
- `src/api.py`
- `src/models.py`
- `src/orchestrator.py`
- `src/agent/actions.py`
- `src/agent/events.py`
- `src/agent/loop.py`
- `src/agent/router.py`
- `src/agent/store.py`
- `src/agent/subagents.py`
- `src/plugin_host/auth.py`
- `src/plugin_host/manifest.py`
- `src/plugin_host/registry.py`
- `src/plugin_host/router.py`
- `src/plugin_host/runtime.py`
- `plugins/builtin/flight-hotel-mock/ai.TripFlow/plugin.json`
- `plugins/builtin/poi-search/ai.TripFlow/plugin.json`
- `plugins/builtin/trip-workspace/**`
- `plugins/builtin/ctrip-wendao/**`
- `scripts/migrations/006_step2_plugins_pending.sql`
- `tests/conftest.py`
- `tests/agent_fakes.py`
- `tests/test_agent_host.py`
- `tests/test_agent_api.py`
- `tests/test_step2_agent.py`

## Migration and dependencies

- Migration `006_step2_plugins_pending.sql` adds `conversations.current_trip_id`, `plugin_credentials`, and `plugin_user_state`.
- Pending confirmation and need-input columns already existed in migration `005`.
- Added direct dependency `httpx2>=2.16,<3`; it is used by the MCP 2.3 streamable-HTTP client for request headers and HTTP-status observation.
- `cryptography` and `mcp==2.3.0` were already declared.

## Acceptance evidence

1. The exact scripted request 「下周六上海去东京，帮我看机票再排 4 天行程」 is covered by `test_acceptance_parallel_transport_and_planner_delegation_sse`. It asserts two parallel parent delegates, nested transport events, a demo flight artifact, an itinerary artifact, and the final SSE `done`.
2. `test_remote_401_is_needs_auth_and_not_retried` covers both no credentials and an invalid token. `test_remote_credentials_api_and_markdown_artifact` sets credentials through the API, runs the local MCP server, and verifies only `result` reaches the Markdown artifact. Token redaction is checked in SSE, recorder rows, logs, and result content. `test_remote_timeout_maps_to_timeout` covers timeout.
3. Approval, denial, and stale confirmation are covered by `test_confirm_approve_and_deny_save_through_trip_service`; stale approval does not create a second trip.
4. `test_lock_demo_artifact_bumps_version_and_foreign_artifact_is_404` verifies version increment, `dataClass: demo`, and foreign-owner 404.
5. `test_subagent_tool_menu_never_contains_delegate_tools` deterministically checks the child tool schema.
6. Full suite: **716 passed, 12 failed, 3 skipped**.
7. The development `tripflow` database still has zero rows in `conversations`, `conversation_messages`, `artifacts`, `plugin_credentials`, and `plugin_user_state`.

## Known full-suite failures

All 12 failures are the pre-existing live-LLM `403 Free quota exhausted` condition:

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

## Deviations

- `travel-guides` was skipped because no package exists; the plan explicitly allows this.
- Remote tool discovery is lazy for process startup and uses the package's declared TripFlow tool contract. `/api/plugins/{id}/test` performs a live authenticated `tools/list`. This keeps startup independent of the third-party endpoint and still exposes a deterministic tool schema before authorization.

## Frontend contract

- `POST /api/agent/chat` accepts exactly one of `message`, `confirm: {call_id, approve}`, or `lock: {artifact_id, item_index}`.
- SSE additions: `progress`, `need_input`, `confirm_required`; `done.reason` may be `completed`, `need_input`, `confirm`, `max_steps`, or `deadline`.
- `tool_call`, nested `tool_result`, and child `artifact` events carry `parent_call_id` for collapsible nesting.
- Itinerary artifacts use `renderer: "itinerary"` and raw itinerary data (`title`, `days`, `status`) rather than a nested `itinerary` field.
- Plugin endpoints:
  - `GET /api/plugins`
  - `PUT /api/plugins/{id}/enabled`
  - `PUT /api/plugins/{id}/auth`
  - `DELETE /api/plugins/{id}/auth`
  - `POST /api/plugins/{id}/test`
- All plugin endpoints require login and `X-Requested-With`; credential values are never returned.

## Real Ctrip Wendao manual smoke test

1. Set `TRIPFLOW_SECRET_KEY` to a deployment secret and start the backend.
2. Log in, include `X-Requested-With: XMLHttpRequest`, and call `PUT /api/plugins/ctrip-wendao/auth` with `{"API_KEY":"<user-supplied key>"}`.
3. Call `POST /api/plugins/ctrip-wendao/test`; expect `search_info` in the returned tool list.
4. Send an agent message such as 「下周六上海去东京，帮我看机票」.
5. Verify a Markdown artifact whose content comes only from JSON `result`, with links and prices unchanged.
6. Confirm that the key is absent from SSE, response bodies, application logs, and database plaintext; rotate/remove it with `DELETE /api/plugins/ctrip-wendao/auth` when finished.
