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

No commits were created. The initial backend delivery left frontend files
unchanged; later addenda include the cached-result and quota UI.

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

---

## 2026-12-09 addendum: Ctrip Wendao flaky-upstream fix

### Files changed

- `src/plugin_host/runtime.py`
- `src/plugin_host/outcome.py`
- `src/plugin_host/manifest.py`
- `src/plugin_host/registry.py`
- `src/plugin_host/settings.py`
- `src/plugin_host/user_plugins.py`
- `src/plugin_host/router.py`
- `config/config.yaml`
- `plugins/builtin/ctrip-wendao/ai.TripFlow/plugin.json`
- `plugins/builtin/ctrip-wendao/skills/ctrip-wendao/SKILL.md`
- `tests/test_ctrip_resilience.py`
- `tests/test_agent_host.py`
- `tests/test_step2_agent.py`
- `tests/test_step3b_user_plugins.py`
- `docs/superpowers/specs/2026-12-08-chat-plugin-agent-design.md` §4.2, §5.1,
  §5.2, §5.3, §5.4
- `docs/AGENT_CONTRACTS.md` §7.6

No commit or migration was created.

### New manifest fields

Server fields under `ai.TripFlow/plugin.json`:

- `servers.<name>.attemptTimeoutS`: default 12 seconds, maximum 120. Covers the
  entire fresh MCP attempt from initialize through list/call.
- `servers.<name>.totalTimeoutS`: default 45 seconds, maximum 300; validated as
  not less than the attempt timeout.
- Existing `servers.<name>.timeoutS` remains the in-process/legacy timeout.

Tool field:

- `tools.<tool>.idempotent`: default false. Only true tools may retry after an
  attempt timeout; retries are capped at three total attempts. Every retry owns a
  fresh HTTP client, initialize, and MCP call.

Ctrip Wendao now declares `attemptTimeoutS: 12`, `totalTimeoutS: 45`, and
`search_info.idempotent: true`.

Global custom-plugin defaults added to `config/config.yaml`:

```yaml
plugins:
  attempt_timeout_s: 12
  total_timeout_s: 45
```

Environment overrides are `TRIPFLOW_PLUGIN_ATTEMPT_TIMEOUT_S` and
`TRIPFLOW_PLUGIN_TOTAL_TIMEOUT_S`. Generated user plugins use attempt
`min(12, total)`, total from the existing `timeout_s` form field (default 45),
and `idempotent: false`.

### Behavior

- Remote calls no longer wait on a pooled session whose initialize may hang.
  Each attempt opens a fresh streamable-HTTP client and completes
  initialize + operation under its own deadline.
- Timeout logs include attempt number and elapsed time for every attempt.
- Exhausted attempts return `TIMEOUT` with a visible unstable-upstream message,
  and `ToolOutcome.extra.attempts` / `timed_out_attempts` contain the attempt
  count.
- HTTP 401/403, real error responses, successful bodies and non-timeout
  exceptions never trigger retries.
- JSON objects with non-empty `error` map to ERROR or NEEDS_AUTH instead of
  EMPTY. Error messages redact stored credentials and token-shaped fragments.
- Plain text, including leading U+200B, U+180E and U+00AD, is stored in
  `artifact.data.markdown` without stripping or rewriting. Genuine empty text is
  still EMPTY.
- Model-visible remote schemas remove `token` and `timeout`. The discovered
  schema returned by custom-plugin testing and `_FallbackTool` both use the
  sanitized projection.
- The Ctrip skill no longer tells the model to supply a token. It requires the
  model to stop on NEEDS_AUTH, direct the user to the plugin panel, and never ask
  for a token in chat. Its scope is limited to flights, hotels, trains,
  attractions, visas and travel advice; prices/availability must come only from
  tool output and links/prices remain unchanged.

### Tests and validation

- `tests/test_ctrip_resilience.py`: 11 passed against a local flaky
  streamable-HTTP server. Coverage includes a hung first initialize, retry
  success, three-attempt timeout, non-idempotent single attempt, HTTP 401
  single request, JSON error/redaction, JSON auth error, empty vs plain
  Markdown, zero-width preservation, tools/list retry, hidden schema fields,
  and a normal AgentRunner reply after the first hung attempt.
- Focused regression subset: 96 passed.
- Full backend suite:

```text
724 passed, 2 skipped in 188.34s
```

- Step 3b offline eval: all five hard gates PASS, including routing 15/15.
- Frontend: 27 tests passed; `npm run build` succeeded.
- WorkBuddy validator:

```text
✅ Plugin "ctrip-wendao" is valid.
✅ Plugin "validator-plugin" is valid.
```

The second result was run on a freshly exported custom package.

### Deviations and notes

- Remote tool calls intentionally use a fresh connection per attempt rather
  than a reusable pool. This matches the measured stateless/flaky upstream and
  keeps initialize inside the bounded attempt.
- `tools/list` retries up to three times because it is intrinsically read-only;
  it uses the configured global attempt/total defaults rather than a tool-level
  idempotent flag.
- The existing custom-plugin frontend field `timeout_s` remains for API
  compatibility and maps to new total timeout. No frontend idempotency control
  was added; discovered custom tools default to no retries.
- The real endpoint was not called because no token was supplied. The local
  server reproduces header-only 200 hangs, 401, plain Markdown, JSON errors and
  initialize/list/call retry behavior.
- Final development MySQL business tables were empty, so this task created no
  development rows. Pre-existing development Elasticsearch documents
  (`conv_messages=69`, `conv_topics=5`, `memory_items=1`) had no matching MySQL
  rows; they were not created or deleted by this task and were left untouched.

---

## 2026-12-09 addendum 2: stateless direct-request hedging

This supersedes the “fresh SDK attempt” behavior for stateless servers described
in the previous addendum. Raw endpoint measurements showed that initialize and
tools/call each independently hang, so the SDK session path was removed for
stateless calls.

### Files changed

- `src/plugin_host/manifest.py`
- `src/plugin_host/registry.py`
- `src/plugin_host/runtime.py`
- `src/plugin_host/router.py`
- `src/plugin_host/user_plugins.py`
- `plugins/builtin/ctrip-wendao/ai.TripFlow/plugin.json`
- `tests/test_ctrip_hedged.py` (new)
- `tests/test_agent_host.py`
- `tests/test_step3b_user_plugins.py`
- `docs/superpowers/specs/2026-12-08-chat-plugin-agent-design.md` §4.2, §5
- `docs/AGENT_CONTRACTS.md` §7.6
- this report

The Ctrip skill and error normalization remain unchanged from the prior
addendum. No commit or migration was created.

### Manifest contract

New server fields:

- `stateless`: default false. When true and the called tool is idempotent, the
  host sends `tools/call` directly without initialize or session id.
- `hedge.intervalS`: default 9. A still-empty request causes another independent
  request to launch after this interval.
- `hedge.maxInFlight`: default 4, range 1–4.
- `hedge.totalS`: default 45; all hedges share this deadline.

`attemptTimeoutS` / `totalTimeoutS` remain for non-stateless SDK remote servers.
`tools.<tool>.idempotent` remains mandatory for both hedging and retry.

Ctrip Wendao now declares:

```json
{
  "stateless": true,
  "hedge": { "intervalS": 9, "maxInFlight": 4, "totalS": 45 }
}
```

with `search_info.idempotent: true`. Generated custom plugins explicitly default
to `stateless: false`, keep the non-stateless attempt/total fields, and discovered
custom tools default to non-idempotent.

### Runtime behavior

- Stateless calls POST direct JSON-RPC with `Content-Type: application/json` and
  `Accept: application/json, text/event-stream`.
- No initialize, notifications, MCP protocol-version header or session id is
  sent.
- The first request launches immediately. If no complete answer has arrived,
  another request starts on a new connection every `intervalS`, up to
  `maxInFlight`, without cancelling earlier requests.
- The first complete data response wins. SSE and plain JSON are both accepted and
  converted to a `CallToolResult` so normalization/artifact behavior is shared.
- HTTP 401/403, JSON-RPC error and `isError` terminate immediately and do not
  launch or wait for more hedges.
- Winner return does not await loser cleanup. Pending loser tasks are cancelled in
  a tracked background task with a 20-second cleanup bound, covering the observed
  17-second SDK teardown without delaying the response; shutdown waits for active
  cleanup boundedly.
- No answer within `hedge.totalS` maps to TIMEOUT with
  `extra.attempts = launched`.
- Logs contain only launch sequence/timing, winner index/latency and launched
  count. Authorization headers and response bodies are never logged.
- Stateless `/test` tools/list uses the same hedged direct path. Returned schemas
  are still sanitized to hide `token` and `timeout`.

### Acceptance evidence

`tests/test_ctrip_hedged.py` contains 12 passing local ASGI-server tests:

- first request hangs and second direct request wins (`attempts=2`, only two
  `tools/call` requests, no initialize);
- all requests hang, total deadline returns TIMEOUT with launched count;
- HTTP 401 launches exactly one request and maps NEEDS_AUTH;
- JSON-RPC error and JSON auth error are terminal and do not hedge;
- a slow-cancelling loser does not delay the winning response, and no
  tripflow hedge tasks remain after bounded cleanup;
- SSE and plain JSON produce identical artifacts;
- U+200B/U+180E/U+00AD, prices and m.ctrip.com links remain byte-for-byte;
- stored Authorization is injected and never appears in outcome/artifact/logs;
- stateless list and `/api/plugins/{id}/test` both use direct hedged tools/list;
- the first stateless request hangs while the agent turn still completes with a
  normal reply.

Focused regression subset: **101 passed**.

Full backend suite:

```text
740 passed, 2 skipped in 202.83s
```

Step 3b eval: all five hard gates PASS, routing 15/15.

Frontend: 27 tests passed; production build succeeded.

WorkBuddy validator:

```text
✅ Plugin "ctrip-wendao" is valid.
```

The exported custom package was also rechecked after adding the default
`stateless: false` field and remains valid.

### Deviations and notes

- Hedged timing tests use a 0.35s interval rather than sub-100ms values because
  creating the secure HTTPX client performs a one-time synchronous SSL/platform
  setup (~0.2s) that perturbs very small event-loop timers. This setup cost is
  immaterial versus the production 9s hedge interval.
- Direct tools/list intentionally hedges without a tool-level idempotent flag
  because listing tools is intrinsically read-only.
- `call_fn` injection remains authoritative when tests replace the transport;
  production hosting with no injected call function uses direct hedging.
- The real endpoint was not called because no token was supplied. The user will
  run the live smoke test.

---

## 2026-12-09 addendum 3: Ctrip quota protection and result cache

### Files changed

- `src/plugin_host/cache.py` (new)
- `src/plugin_host/manifest.py`
- `src/plugin_host/runtime.py`
- `src/plugin_host/router.py`
- `src/plugin_host/settings.py`
- `src/agent/loop.py`
- `src/agent/router.py`
- `src/agent/transcript.py`
- `config/config.yaml`
- `plugins/builtin/ctrip-wendao/ai.TripFlow/plugin.json`
- `tests/test_plugin_cache_quota.py` (new)
- `tests/test_agent_api.py`
- `tests/test_agent_host.py`
- `tests/test_step2_agent.py`
- `tests/test_ctrip_hedged.py`
- `docs/superpowers/specs/2026-12-08-chat-plugin-agent-design.md` §4.2, §5, §11.1
- `docs/AGENT_CONTRACTS.md` §7.4, §7.6, §7.7
- this report

No commit or migration was created.

### Cache contract

- Tool field: `tools.<tool>.cache: {"ttlS": 1800}`.
- Cache is disabled unless the tool also declares `idempotent: true`.
- Ctrip `search_info` uses a 1800-second TTL. Other built-in and custom tools are
  unchanged and default off.
- The process-local cache is a 200-entry total LRU (`plugins.cache_max_entries`),
  with TTL from the tool declaration.
- Key:

```text
(user_id, plugin, tool, canonical-JSON(args-without-token/timeout))
```

- Only `query` receives cache-specific normalization: trim and collapse
  whitespace. It does not lowercase, fold semantically, or rewrite.
- Only `OK` outcomes are cached. Errors, timeouts, empty results, auth failures,
  denials and skips never enter the cache.
- A hit creates a new artifact id, sets provenance
  `cached=true`, `cached_at=<hit ISO UTC>`, `fetched_at=<original ISO UTC>`,
  and prefixes model content with
  `[缓存结果，N 分钟前取得，价格可能已变化]`.
- Cache hits start zero hedges and make zero upstream requests.
- `POST /api/agent/chat {message, refresh:true}` bypasses the cache for the
  whole turn; a successful refresh replaces the cache entry.

### Quota contract

- Central markers live in `src/plugin_host/outcome.py`: `daily limit`,
  `limit exceeded`, `quota`, `rate limit`, `额度`, `次数`, `限流`.
- Quota remains `ToolStatus.ERROR` with `error_code=quota_exceeded`; no new SSE
  status enum was needed.
- User-facing summary starts with
  `携程问道今日额度已用完，请明天再试`; if the redacted upstream text contains a
  number, that upstream text is included. Model content explicitly says not to
  retry or call the tool again this turn and to tell the user.
- The quota memory is keyed by `(user_id, plugin)` for 1800 seconds
  (`plugins.quota_ttl_s`). While active, calls return the same ERROR with
  `extra.quota_short_circuit=true` and zero requests.
- AgentRunner serializes calls to the same plugin within a turn and maintains a
  blocked-plugin map. A second quota-hit call therefore cannot race into another
  upstream request even if the model emits two calls in one batch.
- A successful call clears quota. Auth PUT/DELETE and custom-plugin edit/delete
  purge both quota and cache for that user/plugin.

### Acceptance evidence

- `test_cache_hit_zero_requests_normalizes_query_and_hidden_params`: one upstream
  call, cached artifact/provenance, hidden token/timeout absent from requests and
  key.
- Per-user cache isolation: A/B/A produces exactly two upstream calls.
- TTL expiry and refresh: refresh bypasses and replaces, then normal read uses the
  replacement; injected monotonic/wall clock controls every assertion.
- Only OK cached: repeated EMPTY results both hit upstream.
- LRU bound and scoped purge.
- Exact fake-server quota message
  `Per-token daily limit exceeded (30).`: first ERROR, second call zero requests,
  number retained, token absent.
- Injected 30-minute clock: short-circuit persists at 29 minutes, expires at 31,
  a successful call clears quota.
- Same-turn double call: two tool calls to Ctrip produce one upstream request and
  two quota results.
- Auth credential PUT purges a cached entry.
- Agent API forwards `refresh:true` into the turn context; refresh without
  message is rejected.

Final results:

```text
Focused backend acceptance set: 136 passed
Full backend suite: 751 passed, 2 skipped in 186.90s
Step 3b eval: all gates PASS
WorkBuddy Ctrip validator: valid
WorkBuddy exported custom package: valid
```

### Deviations and notes

- Cache and quota are process-local by design for the current single-instance
  MVP. Multi-instance deployments would need a shared store before precise
  30-call quota coordination can be guaranteed.
- Same-plugin calls in one AgentRunner turn are serialized only when the host
  exposes quota state. This preserves the existing cross-plugin concurrency limit
  while preventing quota race-through.
- The real endpoint was not called; the exact quota server response and all cache
  behavior were exercised with local fakes and injected clocks.
