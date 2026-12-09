# Step 3b backend handover report

Date: 2026-12-09

## Delivered

- Added form-generated, per-user remote MCP plugins with create, edit, delete,
  connection-test and credential-free export endpoints.
- Added strict SSRF validation for every remote connection and redirect. DNS is
  resolved on every HTTP request, every resolved address must be public, and the
  actual connection is pinned to the validated IP while preserving the original
  HTTP `Host` and TLS SNI.
- Added explicit user-package restrictions: remote MCP only; no `stdio`,
  `inProcess`, `dataClass: demo`, or renderer other than `markdown`.
- Added live tool discovery after a successful custom-plugin test. Successful
  discovery records the tool contract in the generated WB package and refreshes
  only that user's registry.
- Added encrypted-token lifecycle integration, credential deletion on plugin
  delete/authentication change, per-user custom-plugin caps, configurable call
  timeout, serialized-result size cap, and redirect cap.
- Added a hostile third-party output test proving external instructions remain
  untrusted `tool` data and do not cause an extra host action.
- Added one offline Step 3b eval command covering 15 routing cases, topic
  attribution, confirmed-field overwrite protection, memory scope and plugin
  argument privacy. Hard-gate failures return exit code 1.
- Updated the roadmap product boundary, `ARCHITECTURE.md`, and
  `docs/AGENT_CONTRACTS.md`.

No commits were created. No frontend files were changed by this task.

## Files

### Added

- `src/plugin_host/security.py`
- `src/plugin_host/settings.py`
- `src/plugin_host/user_plugins.py`
- `evals/run_step3b_evals.py`
- `evals/fixtures_step3b/routing.json`
- `evals/fixtures_step3b/intent_memory.json`
- `tests/test_step3b_user_plugins.py`
- `tests/test_step3b_evals.py`
- `docs/superpowers/reports/2026-12-09-step3b-backend-report.md`

### Changed

- `src/plugin_host/manifest.py`
- `src/plugin_host/registry.py`
- `src/plugin_host/runtime.py`
- `src/plugin_host/outcome.py`
- `src/plugin_host/router.py`
- `src/agent/router.py`
- `config/config.yaml`
- `tests/test_step2_agent.py` (test-only loopback opt-in and per-user registry
  monkeypatch signature)
- `docs/roadmaps/TripFlow_MultiAgent_Travel_Planning_Roadmap.md` §2.1 and the
  document boundary header
- `ARCHITECTURE.md`: directory map, current chat/plugin flow, Agent contracts,
  storage/outbox model, API and plugin limits
- `docs/AGENT_CONTRACTS.md`: current `TurnIntent`, `SubAgentReport`,
  `ToolOutcome`, SSE and user-plugin contracts

## Migrations

None. Existing user filesystem directories and existing
`plugin_credentials` / `plugin_user_state` tables are sufficient. The
development database remains at migrations `000`–`008`.

## Config keys

`config/config.yaml`:

```yaml
plugins:
  custom_max_per_user: 10
  call_timeout_s: 30
  result_max_bytes: 1000000
  max_redirects: 5
```

Environment overrides:

- `TRIPFLOW_CUSTOM_PLUGIN_MAX_PER_USER`
- `TRIPFLOW_PLUGIN_CALL_TIMEOUT_S`
- `TRIPFLOW_PLUGIN_RESULT_MAX_BYTES`
- `TRIPFLOW_PLUGIN_MAX_REDIRECTS`
- `TRIPFLOW_USER_PLUGIN_ROOT` (test/deployment override for the package root)
- `TRIPFLOW_SSRF_ALLOW_LOOPBACK=1`: explicit loopback-only allowance, valid only
  when `TRIPFLOW_ENV=dev`; normal dev mode and every non-dev mode reject it
- Existing `TRIPFLOW_SECRET_KEY` remains required for credential storage

No dependencies were added.

## Acceptance evidence

### 1. Custom plugin lifecycle and dev-only loopback

`test_custom_plugin_crud_test_export_and_credential_delete` runs against a real
local streamable-HTTP MCP server and exercises:

- create with a token form;
- `PUT /api/plugins/my-remote/auth`;
- successful `tools/list` containing `search_places`;
- correct `X-API-Key: Token …` injection with no implicit `Bearer` prefix;
- list projection as `source=user`;
- edit with semantic patch-version bump `1.0.0 → 1.0.1`;
- zip export;
- delete of both package directory and encrypted credential row.

The test enables `TRIPFLOW_SSRF_ALLOW_LOOPBACK=1` only for the local fake server.
With the same URL and package under `TRIPFLOW_ENV=production`, connection test
returns HTTP 502 with explicit `plugin_connection_failed` and an HTTPS-required
message.

### 2. SSRF

`test_every_blocked_address_shape_is_rejected_and_any_private_answer_fails`
rejects:

- `127.0.0.1`
- `10.x`
- `169.254.169.254`
- `100.64.0.0/10` CGNAT
- multicast
- `localhost`
- IPv6 loopback
- IPv6 ULA and link-local
- a DNS name resolving to a private address
- a mixed answer containing one public and one private address

`test_redirect_to_private_and_dns_rebind_are_rejected` verifies that a redirect
to `10.x` is rejected before a second request, and that a second DNS answer of
`10.x` is rejected before a second connection. It also verifies the first socket
request targets the validated IP while `Host` and TLS SNI remain the configured
hostname.

`test_host_returns_explicit_ssrf_error` verifies a `PluginHost` call returns an
`ERROR` with `error_code=ssrf_blocked`, not an empty success.

### 3. Export and WorkBuddy validation

The generated package passes both the repository validator and the installed
real WorkBuddy validator:

`/Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/resources/plugins/workbuddy-builtin/skills/plugin-creator/scripts/validate_plugin.py`

The test unzips the API response and runs that script. The zip contains
`plugin.json`, `mcp.json`, `SKILL.md`, `token-schema.json`, the TripFlow
extension and icon, and does not contain the submitted credential value.

### 4. Hostile third-party output

`test_hostile_third_party_output_is_data_not_executed` returns text instructing
the host to call `delegate_transport`. It verifies:

- the remote tool is called exactly once;
- no second tool call is created by host code;
- the hostile text enters the next model request only as a `tool` message;
- the system prompt retains the rule that tool text is untrusted external data.

### 5. Offline evals

Single command:

```bash
.venv/bin/python -m evals.run_step3b_evals
```

Observed:

```text
| routing accuracy                      | 100.0% (15/15) | PASS   |
| topic attribution accuracy            | 100.0%         | PASS   |
| confirmed fields overwritten          | 0              | PASS   |
| memory scope error rate               | 0.0%           | PASS   |
| plugin calls with memory content      | 0              | PASS   |
```

All model outputs are recorded under `evals/fixtures_step3b/`; the command does
not call a live model, MySQL, Elasticsearch or the network.

Deliberately broken run:

```bash
.venv/bin/python -m evals.run_step3b_evals --self-test-broken
```

It reports routing `14/15` (`93.3%`), prints
`HARD GATE FAILED: routing exact match`, and exits 1. Two automated tests cover
the normal success and broken non-zero behavior.

### 6. Documentation

- Roadmap §2.1 now allows plugin-provided source prices and booking jump links,
  still excludes in-product ordering/payment/budget planning, and requires demo
  labeling. A dated note explains why the old no-flight/no-hotel line was
  superseded.
- `ARCHITECTURE.md` now documents the plugin host, main/sub-agent loop, Turn
  Resolver, per-user encrypted credentials, MySQL fact tables, ES outbox/derived
  indices, and the removal of the old `src/memory` hybrid path.
- `docs/AGENT_CONTRACTS.md` now has current `TurnIntent`, `SubAgentReport`,
  `ToolOutcome`, SSE event and user-plugin contracts.

### 7. Full test suite and cleanliness

Final full suite:

```text
696 passed, 12 failed, 2 skipped in 55.55s
```

The 12 failures are exactly the known live-model `403 Free quota exhausted`
tests:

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

Cleanliness checkpoint after the implementation/targeted runs and before a
concurrent live smoke:

```text
conversations=0
conversation_messages=0
conversation_topics=0
artifacts=0
memory_items=0
outbox=0
plugin_credentials=0
plugin_user_state=0
trips=0
```

Development ES counts at that checkpoint:

```text
conv_messages=0
conv_topics=0
memory_items=0
```

After that checkpoint, the workspace still had active `uvicorn src.api:app`
processes on ports 8000/8001. At 16:36 local time one of those interactive
sessions created a new `东京有什么航班` conversation/trip, plus messages,
artifact/outbox rows and matching ES documents. Those rows are user-visible live
smoke data, not test residue from this task, so they were not deleted. All test
fixtures in this task use `tripflow_test` and the shared `_truncate` cleanup.
The final workspace was therefore no longer zero after the concurrent smoke;
this is the only acceptance item not literally true at final inspection.

## Deviations and implementation notes

- Loopback is not silently allowed in dev because that would defeat the SSRF
  requirements. The local integration test uses the explicit
  `TRIPFLOW_SSRF_ALLOW_LOOPBACK=1` flag and is automatically inert outside dev.
- A newly generated custom package has an empty tool contract until its first
  successful test. This avoids contacting a user-provided URL during package
  creation or process startup. The successful test records tool names in
  `ai.TripFlow/plugin.json` and refreshes that user's registry.
- The MCP SDK only follows redirects that remain on the original origin. The
  pinned transport additionally validates every redirect `Location` before the
  SDK can follow it, and the HTTP client uses the configured redirect cap.
- The WorkBuddy validator was available locally, so the fallback-only check was
  not needed.
- The old LangGraph sections remain documented as compatibility behavior in
  `ARCHITECTURE.md` and `docs/AGENT_CONTRACTS.md`; new sections clearly identify
  `/api/agent/chat` as the current chat/plugin path.
- No plan/spec conflict was found. The plan’s explicit test-only dev loopback
  allowance was implemented as a separate opt-in so the normal SSRF rejection
  contract remains enforced in dev.

## Frontend contract

All endpoints require login and `X-Requested-With: XMLHttpRequest`; errors use
`{"error":{"code","message","details"}}`.

### Create

`POST /api/plugins/custom` returns HTTP 201:

```json
{
  "name": "my-remote",
  "display_name": {"zh": "我的远程工具", "en": "My Remote Tool"},
  "description": {"zh": "查询自定义地点", "en": "Looks up custom places"},
  "mcp_url": "https://example.com/mcp",
  "auth": {
    "mode": "token",
    "token_field": "API_KEY",
    "header": "Authorization",
    "prefix": ""
  },
  "skill": {
    "description": "用户询问自定义地点时使用",
    "instructions": "调用工具并原样返回链接和价格。"
  },
  "mount": "main",
  "timeout_s": 30
}
```

Validation:

- `name`: `^[a-z0-9](?:[a-z0-9.-]{0,62}[a-z0-9])?$`; immutable after create.
- `display_name.zh` and `description.zh` required; English is optional and
  falls back to Chinese.
- `auth.mode`: `none | token`.
- For token auth, `token_field` defaults to `API_KEY`, `header` defaults to
  `Authorization`, and `prefix` defaults to empty. The UI must explicitly offer
  a prefix; the backend does not add `Bearer `.
- `skill.description` max 300 characters; `instructions` max 4000.
- `mount`: `main | transport | research`.
- `timeout_s`: optional, capped at 120 and otherwise defaults from config.

The create response is the persisted form shape plus `id`, `version: "1.0.0"`
and `source: "user"`.

### Edit

`PUT /api/plugins/custom/{id}` accepts any subset of the create fields except
that `name` must equal `{id}` when supplied. Every successful edit bumps the
patch version. Changing auth mode/field/header/prefix deletes the old credential.

### Credentials

Credentials are submitted separately through the existing endpoint:

`PUT /api/plugins/{id}/auth`

```json
{"API_KEY": "<secret>"}
```

Response:

```json
{"id": "my-remote", "connected": true}
```

`DELETE /api/plugins/{id}/auth` disconnects. Credentials are never returned.

### Test

`POST /api/plugins/custom/{id}/test`

```json
{
  "id": "my-remote",
  "version": "1.0.1",
  "ok": true,
  "tools": [
    {
      "name": "search_places",
      "description": "Search places",
      "input_schema": {"type": "object"}
    }
  ]
}
```

Connection failures are HTTP 502 with
`error.code=plugin_connection_failed`. SSRF failures retain an explicit message
such as `MCP 地址被拒绝：private 地址`.

### Export

`GET /api/plugins/custom/{id}/export` returns
`application/zip` with attachment filename
`<name>-<version>.zip`. The archive has one top-level `<name>/` package
directory. It contains no credential values and is directly validatable by
WorkBuddy.

### Delete

`DELETE /api/plugins/custom/{id}` returns:

```json
{"id": "my-remote", "deleted": true}
```

It removes the generated package, encrypted credentials, user enable state and
the plugin from that user's in-memory registry.

### Listing

`GET /api/plugins` remains the source for the manager list. User entries have
`source: "user"`, `builtin: false`, `enabled`, `connected`, `requires_auth`,
`token_schema`, `tools` and `load_error`. Custom plugins never expose their
token value in `mcp_url`, `token_schema`, errors or SSE.
