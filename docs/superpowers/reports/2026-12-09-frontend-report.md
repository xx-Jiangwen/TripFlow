# Frontend WorkBuddy-style handover report

Date: 2026-12-09

Status: frontend implementation complete and uncommitted. Automated checks pass.
The custom-plugin creation UI that awaited Step 3b is delivered in the addendum.

## Delivered

- Replaced the map workbench with the conversation workbench from
  `docs/index.html`: 264px sidebar, 38px top bar, 784×133 composer at the
  reference viewport, 13px type, neutral surfaces, and light/dark tokens.
- Added authentication screens, session recovery, conversation navigation and
  search, theme persistence, mobile drawer behavior, travel prompts, composer
  slash-plugin insertion, stop generation, and logout.
- Added streaming conversation handling for `session`, `intent`,
  `text_delta`, `tool_call`, `tool_result`, `progress`, `artifact`,
  `need_input`, `confirm_required`, `auth_required`, `done`, and `error`.
- Added collapsible nested tool trees, calm status styling, pending question,
  confirmation, auth, stop, deadline, max-step, and error states.
- Added markdown, flight, hotel, POI, and itinerary cards. Markdown is rendered
  and sanitized with marked + DOMPurify; links keep their exact URL and open in
  a new tab. Demo artifacts always show the `演示数据` banner.
- Added `用这个` locking, plugin-source badges, long-list expansion, and the
  lazy-loaded right-side Leaflet map for POI/itinerary cards.
- Added the plugin panel with enable/disable, token-schema forms, encrypted
  connection APIs, connection testing, built-in/custom and demo/real badges.
- Added preferences with category grouping, scope, edit, soft delete, export,
  promotion-candidate confirmation, privacy wording, and inline undo after
  `已记住`.
- Added read-only trip list/detail UI. The list works. Opening a saved trip
  currently exposes a backend serialization defect documented below.
- Removed the old map-workbench UI and its unused renderers/types/assets.

## Backend endpoints added (task 1)

All four endpoints require login and `X-Requested-With: XMLHttpRequest`, filter
by the logged-in user, and return the shared error envelope. Another user's id
returns the same 404 as a missing conversation.

### `GET /api/agent/conversations?q=`

Returns newest first:

```json
{"conversations":[{"id":"...","title":"东京旅行","updated_at":"...","topic_count":2,"has_pending":true}]}
```

The title is the first topic title, then the first user sentence, then the
conversation title. `q` filters that projection with MySQL `LIKE`.

### `GET /api/agent/conversations/{id}`

Returns conversation metadata, ordered persisted messages, `intent` on user
rows, tool steps, artifacts with raw `data` and provenance, topics
`{id,title,trip_id,status}`, and `pending_need_input` / `pending_confirm`.
Nested artifact steps are rebuilt from the persisted
`parent_call_id:child_call_id` convention.

### `PATCH /api/agent/conversations/{id}`

Request `{"title":"..."}`. Titles are trimmed to 1–200 characters.

### `DELETE /api/agent/conversations/{id}`

Hard-deletes the owned conversation. Existing foreign keys cascade messages,
topics, and artifacts. Returns 204.

## Frontend files

### Added

- `frontend/src/api/client.ts`
- `frontend/src/api/sse.ts`
- `frontend/src/api/sse.test.ts`
- `frontend/src/components/cards/ArtifactCard.vue`
- `frontend/src/components/cards/FlightListCard.vue`
- `frontend/src/components/cards/HotelListCard.vue`
- `frontend/src/components/cards/ItineraryCard.vue`
- `frontend/src/components/cards/MarkdownCard.vue`
- `frontend/src/components/cards/PoiListCard.vue`
- `frontend/src/components/chat/AssistantMessage.vue`
- `frontend/src/components/chat/MessageList.vue`
- `frontend/src/components/chat/ToolNode.vue`
- `frontend/src/components/chat/ToolSteps.vue`
- `frontend/src/components/chat/UserBubble.vue`
- `frontend/src/components/panels/MapPanel.vue`
- `frontend/src/components/panels/PluginPanel.vue`
- `frontend/src/components/panels/PreferencesPanel.vue`
- `frontend/src/components/panels/TripsPanel.vue`
- `frontend/src/components/shell/AuthScreen.vue`
- `frontend/src/components/shell/Composer.vue`
- `frontend/src/components/shell/HomeView.vue`
- `frontend/src/components/shell/PopMenu.vue`
- `frontend/src/components/shell/Sidebar.vue`
- `frontend/src/components/shell/Toast.vue`
- `frontend/src/components/shell/TopBar.vue`
- `frontend/src/stores/chat.ts`
- `frontend/src/stores/chat.test.ts`
- `frontend/src/styles/app.css`
- `frontend/src/styles/tokens.css`
- `frontend/src/types/chat.test.ts`
- `frontend/src/utils/links.ts`
- `frontend/src/utils/map.ts`
- `frontend/src/utils/markdown.ts`
- `frontend/src/utils/markdown.test.ts`
- `scripts/frontend_demo_server.py`
- `docs/superpowers/reports/screens/*.png`

### Changed

- `frontend/index.html`
- `frontend/package.json`
- `frontend/package-lock.json`
- `frontend/vite.config.ts`
- `frontend/src/App.vue`
- `frontend/src/main.ts`
- `frontend/src/types/chat.ts`
- `src/agent/router.py`
- `src/agent/store.py`
- `tests/test_agent_api.py`

### Deleted

- `frontend/public/vite.svg`
- `frontend/src/components/AgentChat.vue`
- `frontend/src/components/ChatPanel.vue`
- `frontend/src/components/ExportButton.vue`
- `frontend/src/components/InputPanel.vue`
- `frontend/src/components/ItineraryCard.vue`
- `frontend/src/components/ItineraryMap.vue`
- `frontend/src/components/PlanItemRow.vue`
- `frontend/src/components/renderers/ArtifactCard.vue`
- `frontend/src/components/renderers/FlightListCard.vue`
- `frontend/src/components/renderers/HotelListCard.vue`
- `frontend/src/components/renderers/MarkdownCard.vue`
- `frontend/src/components/renderers/PoiListCard.vue`
- `frontend/src/style.css`
- `frontend/src/types/agent.ts`
- `frontend/src/types/itinerary.ts`

`frontend/stitch_ai_agent_travel_planner/`, `frontend/ref/`, and `.stitch/`
were not modified.

## Dependencies

All versions are exact and were published at least two weeks before
2026-12-09.

| Package | Version |
|---|---:|
| `@lucide/vue` | `1.79.0` |
| `dompurify` | `3.5.0` |
| `leaflet` | `1.9.4` |
| `marked` | `18.3.0` |
| `vue` | `3.5.46` |
| `@types/leaflet` | `1.9.22` |
| `@vitejs/plugin-vue` | `5.2.4` |
| `happy-dom` | `20.14.6` |
| `typescript` | `5.9.3` |
| `vite` | `5.4.21` |
| `vitest` | `3.2.4` |
| `vue-tsc` | `2.2.12` |

`axios` and `@vue-leaflet/vue-leaflet` were removed. Production dependency
audit is clean: `npm audit --omit=dev` reports zero vulnerabilities. The full
audit still reports 10 advisories in the pinned development toolchain.

## Automated verification

- `cd frontend && npm test`: **16 passed / 4 files**.
- `cd frontend && npm run build`: Vue type check and Vite production build pass.
- `.venv/bin/python -m pytest tests/test_agent_api.py tests/test_auth_contract.py -q`:
  **27 passed**.
- `python -m py_compile src/agent/router.py src/agent/store.py scripts/frontend_demo_server.py`:
  pass.
- Unit coverage includes split SSE chunks, multi-line data, malformed frames,
  renderer dispatch, sanitized raw HTML/scripts, untouched links, every stream
  event, stop/max-step/error states, and reload hydration.

## Browser end-to-end evidence

The browser E2E used `scripts/frontend_demo_server.py`; it imports the real
application and overrides only the LLM runner dependency. Auth, MySQL,
conversation persistence, plugins, pending pause storage, lock, confirmation,
memory, and trip APIs remain the real implementation.

Verified:

- `东京有什么航班`: nested transport tools and a flight card with
  `演示数据 · 非真实报价` and unchanged prices.
- `东京有哪些寺庙`: POI list, right-side lazy Leaflet map, eight map points.
- Ambiguous `杭州呢`: option card; selecting `另开` emitted
  `已切到：杭州旅行`; `回到东京那趟` emitted `已切到：东京旅行`.
- `帮我排四天`: pending date question; `12月20日` generation produced an
  itinerary card.
- Saving an itinerary showed the confirm card. `取消` produced DENIED; a
  repeat request plus `确认` produced OK and created the trip.
- Ctrip requiring auth showed the `需要连接 携程问道` card; `打开插件设置`
  opened the plugin panel with that plugin expanded and its token field.
- `我不吃海鲜` showed `已记住` plus an inline `撤销` action and created a
  preference visible on the preferences page.
- Stop aborted an active POI request and displayed `已停止`.
- `用这个` locked the demo flight and changed the button to disabled `已锁定`.
- Reloading the conversation restored messages, nested tool hierarchy, cards,
  lock-relevant API state, topics, and pending UI structures.

## Authentication verification

- Register succeeded and signed in.
- Wrong password rendered the API text `邮箱或密码错误`.
- Login with the correct password succeeded.
- Revoking the server-side session mid-use caused the next request to return
  401 and returned the app to login.
- An unsent composer draft remained in memory through 401 and re-login; it was
  read back as `未发送草稿`.
- Logout returned to the login screen.
- Every API request goes through `apiFetch`, which always includes
  `credentials: include` and `X-Requested-With: XMLHttpRequest`.
- Browser console contained only Vite debug lines, no runtime errors.

## Visual evidence

The screenshot matrix is stored under `docs/superpowers/reports/screens/`.

| View | Light 1249×848 | Dark 1249×848 | Light 390×844 | Dark 390×844 |
|---|---|---|---|---|
| Home | [home-light-1249x848.png](screens/home-light-1249x848.png) | [home-dark-1249x848.png](screens/home-dark-1249x848.png) | [home-light-390x844.png](screens/home-light-390x844.png) | [home-dark-390x844.png](screens/home-dark-390x844.png) |
| Conversation | [conversation-light-1249x848.png](screens/conversation-light-1249x848.png) | [conversation-dark-1249x848.png](screens/conversation-dark-1249x848.png) | [conversation-light-390x844.png](screens/conversation-light-390x844.png) | [conversation-dark-390x844.png](screens/conversation-dark-390x844.png) |
| Plugins | [plugins-light-1249x848.png](screens/plugins-light-1249x848.png) | [plugins-dark-1249x848.png](screens/plugins-dark-1249x848.png) | [plugins-light-390x844.png](screens/plugins-light-390x844.png) | [plugins-dark-390x844.png](screens/plugins-dark-390x844.png) |
| Preferences | [preferences-light-1249x848.png](screens/preferences-light-1249x848.png) | [preferences-dark-1249x848.png](screens/preferences-dark-1249x848.png) | [preferences-light-390x844.png](screens/preferences-light-390x844.png) | [preferences-dark-390x844.png](screens/preferences-dark-390x844.png) |

Additional map and earlier flight evidence:

- [conversation-poi-map-dark-1249x848.png](screens/conversation-poi-map-dark-1249x848.png)
- [conversation-flights-dark-1249x848.png](screens/conversation-flights-dark-1249x848.png)

### A.10 measurement check

At 1249×848 the live DOM measured:

```text
sidebar   [0, 0, 264, 848]
topbar    [264, 0, 985, 38]
composer  [365, 677, 784, 133]
disclaim. [264, 812, 985, 22]
body font 13px
sidebar #f7f7f7, main #ffffff
composer radius 24px
```

The phone check at 390×844 measured
`clientWidth=390`, `scrollWidth=390`, so there is no horizontal page overflow.
The sidebar becomes a drawer below 860px. Console has no runtime errors.

## Deviations and known backend issues

1. At initial handover, custom-plugin creation was disabled pending Step 3b.
   That dependency is complete and the UI is delivered in the final addendum.
2. `/api/trips/{id}` currently returns HTTP 500 when an item has `start_time`.
   FastAPI serialization receives MySQL `TIME` as `datetime.timedelta` instead
   of `datetime.time`. The trip list works and is verified; opening a saved trip
   is blocked by this existing backend bug. It was not changed because this
   task restricted backend edits to the four small agent endpoints.
3. Child-agent tool rows are not separately persisted by the existing loop.
   The new detail endpoint reconstructs nested child steps when a persisted
   artifact carries the `parent_call_id:child_call_id` value. A nested child
   call with no artifact (for example, a timeout) can only be restored as the
   parent delegate step; full nested failure history requires a future loop/store
   persistence change.
4. The existing runtime maps a delegated child `NEED_INPUT` outcome to tool
   status `DENIED`. The frontend shows both the calm DENIED step status and the
   actionable `need_input` option card.
5. The model/permission pickers and fake notification/share/message menus were
   removed deliberately per the plan. The remaining share button copies the
   current title and reports success through a toast.
6. The prototype’s sample `WorkBuddy` brand copy is mapped to the actual
   product name `TripFlow`; its position, type scale, mark, and
   `发现应用` control are preserved.

## Blocked on Step 3b

- None. Step 3b landed and the custom-plugin creation form is implemented in
  the addendum below.

## Addendum: follow-up backend fixes (2026-12-09)

The two backend defects listed above are fixed in scope.

- MySQL `TIME` values are normalized in `src/trips/store.py` to
  `HH:MM[:SS]` strings, and `ItemOut` now declares that public string shape.
  A real-API regression creates timed items and reads them back through
  `GET /api/trips/{id}`.
- `TurnRecorder` now persists child tool steps with call id,
  `parent_call_id`, display name, args preview, status, summary, and duration.
  The model-facing transcript still ignores these nested rows because their
  ids are not pending from the parent assistant call. Reload now reconstructs
  the complete nested tree, including child steps with no artifact.
- Focused agent/trip suite: **68 passed**.
- Full suite: **698 passed, 2 skipped, 12 failed**. All 12 failures are the
  existing live-LLM `403 Free quota exhausted` tests; no backend or frontend
  regression remains.
- Frontend: **16 Vitest tests passed**; `vue-tsc --noEmit` and the Vite
  production build passed.
- Test work used the `tripflow_test` schema. Development counts after cleanup:
  conversations, messages, topics, artifacts, trips, memory items, plugin
  credentials/state, and outbox are all zero. The single pre-existing real-user
  auth session was preserved.

## Addendum: custom plugin creation UI (2026-12-09)

The previously blocked custom-plugin form is now implemented.

### Delivered

- Enabled `创建插件` and added a three-stage configuration / connect / test flow.
- Form fields: immutable-on-edit name with live WB validation, Chinese and
  optional English display/description copy, MCP URL, auth mode, token field,
  header, explicit prefix (`不添加`, `Bearer `, or custom), skill instructions
  with 300/4000 counters, mount, and timeout.
- Token values use a password input, are cleared immediately after
  `PUT /api/plugins/{id}/auth`, and are never read back or logged.
- Custom plugin test calls `POST /api/plugins/custom/{id}/test` and shows the
  returned tool names. SSRF messages, `plugin_connection_failed`, 409, and 422
  errors retain readable API details.
- Custom rows now provide enable, edit, test, export, and confirmed delete.
  Editing through `PUT /api/plugins/custom/{id}` blocks saving after an auth
  descriptor change until the user acknowledges that the stored credential
  will be deleted.
- Export uses the credential-free ZIP endpoint and preserves the server
  filename. Because Step 3b has no custom-plugin detail GET, edit prefill reads
  the exported generated package in the browser.
- UI copy states: remote MCP only, plugin data is untrusted, and memory/preferences
  are never sent to plugins.

### Added/changed files

- Added `frontend/src/components/plugins/CustomPluginEditor.vue`
- Added `frontend/src/plugins/customPlugin.ts`
- Added `frontend/src/plugins/customPlugin.test.ts`
- Added `frontend/src/plugins/zip.ts`
- Added `scripts/custom_plugin_e2e_stack.py`
- Changed `frontend/src/components/panels/PluginPanel.vue`
- Changed `frontend/src/api/client.ts`
- Added custom-plugin form/list screenshots under
  `docs/superpowers/reports/screens/`

No frontend dependencies were added.

### Verification

- Frontend: **27 tests passed** across 5 files; `vue-tsc --noEmit` and the Vite
  production build passed.
- Full backend suite: **698 passed, 2 skipped, 12 failed**. All failures are the
  known live-LLM `403 Free quota exhausted` cases.
- Real browser E2E used `scripts/custom_plugin_e2e_stack.py`, which runs a fake
  loopback streamable-HTTP MCP server plus the real API with
  `TRIPFLOW_MYSQL_DSN` pointed at `tripflow_test`,
  `TRIPFLOW_ENV=dev`, `TRIPFLOW_SSRF_ALLOW_LOOPBACK=1`, and a temporary
  user-plugin root.
- E2E flow passed: create -> token connect -> tool discovery
  (`search_places`) -> ZIP download -> edit prefill and credential-deletion
  warning -> confirmed delete.
- After E2E, the exact test user, credentials/state, test packages, download,
  and temporary plugin root were removed. All application tables in
  `tripflow_test` returned to zero. The development `tripflow` database was not
  written to.

### Screenshots

- [custom-plugin-form-light-1249x848.png](screens/custom-plugin-form-light-1249x848.png)
- [custom-plugin-form-dark-1249x848.png](screens/custom-plugin-form-dark-1249x848.png)
- [custom-plugin-form-light-390x844.png](screens/custom-plugin-form-light-390x844.png)
- [custom-plugin-form-dark-390x844.png](screens/custom-plugin-form-dark-390x844.png)
- [custom-plugin-list-light-1249x848.png](screens/custom-plugin-list-light-1249x848.png)
- [custom-plugin-list-dark-1249x848.png](screens/custom-plugin-list-dark-1249x848.png)
- [custom-plugin-list-light-390x844.png](screens/custom-plugin-list-light-390x844.png)
- [custom-plugin-list-dark-390x844.png](screens/custom-plugin-list-dark-390x844.png)

---

## 2026-12-09 addendum: cached results and quota notices

### Files changed

- `frontend/src/types/chat.ts`
- `frontend/src/stores/chat.ts`
- `frontend/src/stores/chat.test.ts`
- `frontend/src/App.vue`
- `frontend/src/components/cards/ArtifactCard.vue`
- `frontend/src/components/chat/ToolNode.vue`
- `frontend/src/components/chat/ToolSteps.vue`
- `frontend/src/components/chat/MessageList.vue`
- `frontend/src/components/cacheQuota.test.ts` (new)

### Behavior

- Artifact provenance now carries `cached`, `cached_at`, and `fetched_at`.
- Cached cards show a neutral `缓存 · N 分钟前` badge. Its `重新查询` action finds
  the last user question and sends it again with `refresh: true`.
- Quota errors retain tool status ERROR and carry
  `error_code=quota_exceeded`. The tool step renders a calm `额度用完` state rather
  than the red error presentation.
- Streaming quota results add a neutral assistant-area notice:
  「携程问道今日额度已用完，请明天再试。」
- Reloaded conversations preserve `error_code` and reconstruct the same calm
  notice from persisted tool rows.
- SSE `tool_result` now accepts `error_code`; existing events remain compatible.

### Verification

- Frontend: **30 tests passed** across 6 files.
- New cache/quota component tests verify the cached age badge emits refresh and
  quota renders as the calm tool notice.
- `vue-tsc --noEmit` and the Vite production build pass.

