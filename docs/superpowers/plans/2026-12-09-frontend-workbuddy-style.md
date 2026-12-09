# Frontend handover: the conversation workbench (WorkBuddy-style), replacing the map workbench

> For: Codex. Author: Claude (plan). Date: 2026-12-09.
> **Decided by the user (2026-12-09):** the new interface is built from the static prototype `docs/index.html` (design rules in `docs/design.md`, esp. Appendix A). The old map-workbench frontend is no longer needed. There is no map workbench any more; the page is a conversation, with navigation and plugins on the left.
> Backend contracts come from the step reports in `docs/superpowers/reports/` (2a, 2b, 3a, and 3b when it lands) and from the code in `src/agent/`, `src/plugin_host/`, `src/trips/`. Where this plan and the code disagree about a field, the code wins; report it.

## Reference material (read first)

- `docs/index.html`: the prototype, a single file with inline CSS, JS and an SVG sprite. It is the source of truth for look and layout.
- `docs/design.md`: tokens (§9), light and dark themes, component sizes, and **Appendix A**: DOM skeleton, measurements at 1249×848, interaction state machine (A.7), responsive rule (A.9), acceptance checklist (A.10).
- Old frontend: `frontend/src/` (Vue 3 + Vite + TS). A backup of the old sources is at `~/Developer/_backup/` (tgz); the old files may be deleted at the end (task 8).
- Keep the user-facing scale from `design.md` ("copy the app scale": 13px base, 32–34px controls, 6/8px radii). Do not enlarge.

## Environment rules

- Node lives in `~/.local/node/bin`; run commands through a login shell (`zsh -lc '...'`). Vue 3 + Vite + TS is already set up in `frontend/`.
- Dependencies: add few, pin **exact versions at least two weeks old**. Likely needed: a markdown renderer and a sanitizer (e.g. `marked` + `dompurify`), `vitest`, and a map library for the optional map card (Leaflet is already used by the old UI). No UI framework, no CSS framework: port the prototype's CSS tokens.
- Do not commit, stash, reset or reformat unrelated files. No secrets in code or logs.
- Dev: Vite on 5173 proxies `/api` to the backend on 8000. Every request uses `credentials: 'include'` and sends `X-Requested-With: XMLHttpRequest` (GET included, see 3a report). Local http dev needs `TRIPFLOW_COOKIE_SECURE=0` on the backend.
- Node quirks and the backend start recipe: see `scripts/start_all.sh`; for a quick backend run use `TRIPFLOW_COOKIE_SECURE=0 TRIPFLOW_SECRET_KEY=<any Fernet key> .venv/bin/python -m uvicorn src.api:app --port 8000`.

## Work items

### 1. Small backend read endpoints (the UI cannot work without them)
The backend has no way to list or reload conversations. Add, under the existing agent router, with tests (login + CSRF, per user, other users get 404):
- `GET /api/agent/conversations`: list `{id, title, updated_at, topic_count, has_pending}` newest first; title = the first topic's title or the first user sentence (truncated). Supports `?q=` text filter on the title (MySQL `LIKE` is enough; no ES needed here).
- `GET /api/agent/conversations/{id}`: messages in order, each with role, text, tool-call steps (nested by `parent_call_id`), artifacts (raw data included, so cards can re-render after reload), the persisted `intent` for user rows, plus `topics` (id, title, trip_id) and `pending_need_input` / `pending_confirm` if any.
- `PATCH /api/agent/conversations/{id}` (rename) and `DELETE /api/agent/conversations/{id}`.
- These are read/manage endpoints only: no change to the agent loop.

### 2. App shell (prototype → Vue components)
Port `docs/index.html` into Vue single-file components. Suggested structure under `frontend/src/`: `App.vue` (shell + auth gate), `components/shell/{Sidebar,TopBar,Composer,PopMenu,Toast}.vue`, `components/chat/{MessageList,UserBubble,AssistantMessage,ToolSteps}.vue`, `components/cards/*`, `components/panels/*`, `api/*`, `stores/*` (plain `reactive`/composables, no extra state library unless justified), `styles/tokens.css` (the prototype's variables, light + dark).
- Brand slot (top-left): the product name as it already appears in the prototype's brand slot, plus the "发现应用" pill. Keep it.
- Sidebar navigation: 新建任务 / 插件 (replaces 专家·技能·连接器) / 我的行程 / 我的偏好 / 更多. **Remove** 助理, 定时任务 and 资料库: they are not product features. Conversation list below, with search and the grouping style from the prototype (time-ago labels). Footer: current user (email) and a menu with 退出登录 and theme toggle.
- Home view (new conversation): the prototype's Home composer. Title 「今天帮你做些什么？」 and a sub line suited to travel; replace the six chips with travel prompts, e.g. 「下周六上海去东京，查机票并排 4 天行程」, 「东京有哪些值得去的寺庙」, 「帮我看看成都到北京的航班」. Prompts fill the composer and send on click.
- Composer: keep the big rounded input. Placeholder text for this product (e.g. 「想去哪里？告诉我日期、人数和偏好」). The toolbar keeps only things that work: attach is hidden; "默认权限" and model pickers are **removed** (no such concept in the backend); the send button turns into a stop square while streaming. `/` opens a small list of enabled plugins (inserts a mention-style hint), optional.
- Mobile rule from A.9 (<860px: drawer sidebar).
- Theme: light/dark, remembered in `localStorage` (wrapped in try/catch). Default follows the system.
- Delete from the prototype everything that is a fake (simulated replies, fake conversations, fake notification/message menus).

### 3. Auth screens
- Login/register screens in the same visual language (card on the neutral background). Email + password, minimum 8 characters, the error text from the API, no distinction between unknown email and wrong password. A 401 from any request returns to the login screen and keeps the unsent draft in memory.
- `GET /api/auth/me` on startup decides the first screen. Logout calls `POST /api/auth/logout`.

### 4. Conversation streaming
- `POST /api/agent/chat` is a POST, so use `fetch` + `ReadableStream` and a small SSE parser (handle chunk boundaries and multi-line data). Unit test the parser with split chunks.
- Event handling (read exact payloads in `src/agent/events.py`, `src/agent/router.py`, `src/agent/loop.py` and the 2a/2b/3a reports):
  - `session`: store the conversation id;
  - `intent`: when `switched` is true show a quiet inline line 「已切到：<topic>」 between messages;
  - `text_delta`: append to the current assistant message;
  - `tool_call` / `tool_result`: collapsible step lines (title, status, duration); nest children under `parent_call_id`; statuses `OK/EMPTY/ERROR/TIMEOUT/SKIPPED/NEEDS_AUTH/DENIED` get distinct, calm styles; TIMEOUT and ERROR are visible, never hidden;
  - `artifact`: render the card inline in the assistant message (task 5);
  - `progress`: a thin progress line under the step it belongs to;
  - `need_input`: option buttons plus free text; picking an option sends it as the next message;
  - `confirm_required`: a confirm card with plugin, tool and arguments, 确认 / 取消, sending `{confirm:{call_id, approve}}`;
  - `auth_required`: a card 「需要连接 <插件>」 with a button that opens the plugin panel on that plugin;
  - `done` (`reason`): `completed`, `need_input`, `confirm`, `max_steps`, `deadline`; show a neutral note for `max_steps`/`deadline`;
  - `error`: a visible error line; HTTP 503 `session_store_unavailable` shows a clear retry message.
- The stop button aborts the fetch (`AbortController`) and marks the message 「已停止」.
- The request body is exactly one of `{message}`, `{confirm}`, `{lock}` plus the conversation id.
- Opening a conversation from the sidebar loads it through `GET /api/agent/conversations/{id}` and re-renders messages, steps and cards from stored data; a pending need_input or confirm is shown again.

### 5. Result cards (renderers)
One component per renderer in `components/cards/`: `MarkdownCard`, `FlightListCard`, `HotelListCard`, `PoiListCard`, `ItineraryCard`. The renderer name and data shape come from the artifact event (see the plugin packages in `plugins/builtin/*/ai.TripFlow/plugin.json` and the 2a report: itinerary artifacts carry raw `title`, `days`, `status`).
- **Demo marking:** an artifact with `demo: true` shows a visible 「演示数据」 banner on the card. Never hide it, never style it as a recommendation.
- Source badge on each card (plugin display name).
- `MarkdownCard`: sanitize everything (no raw HTML/script), links open in a new tab with `rel="noopener noreferrer"` and are **not rewritten** (the Ctrip skill requires links and prices unchanged).
- Flight/hotel cards: show the price and the booking jump link exactly as returned. **There is no booking, payment or budget feature:** the only action is 「用这个」, which sends `{lock:{artifact_id, item_index}}`; show the locked state afterwards. Demo items can be locked too and stay marked demo.
- `PoiListCard` and `ItineraryCard`: list view by default. A 「在地图中查看」 action opens a **right detail panel** (the prototype's panel-right slot) with a Leaflet map showing the card's coordinates. The map code is lazy-loaded and used only there; there is no map in the main layout.
- Long lists are collapsible ("展开全部").

### 6. Plugin panel (the 「插件」 entry)
- A panel/popover from the sidebar (design the layout in the prototype's visual style), listing `GET /api/plugins`: name, description, built-in vs custom, demo/real badge, enabled switch, connection state.
- Connect: a token form generated from the plugin's token schema (see the 2a report and `src/plugin_host/router.py` for the payload); password fields are never shown back; `PUT/DELETE /api/plugins/{id}/auth`; `POST /api/plugins/{id}/test` shows the tool names or the error.
- Custom plugins (form A, spec §9): **build this sub-step after Step 3b lands** (3b report documents the endpoints and form fields). Until then leave a disabled 「创建插件」 entry.

### 7. Preferences and trips
- 「我的偏好」: list from `GET /api/memory` grouped by category with scope shown (global vs trip), edit (`PATCH`), delete (`DELETE`, soft), export (`GET /api/memory/export`), and the batch-confirm list from `GET /api/memory/candidates` + `POST /api/memory/candidates/confirm`. Wording must make clear what the system remembers and that nothing is sent to third-party plugins.
- When the assistant says 已记住, show an inline 「撤销」 that archives the item.
- 「我的行程」: list/open trips from `/api/trips` (the backend is complete per the workspace status note); show days and items read-only for now. Saving is done through the chat's confirm flow.

### 8. Cleanup
After the new UI covers the above and the build passes: delete the old map-workbench sources that nothing imports any more (`ChatPanel.vue`, `InputPanel.vue`, `ItineraryMap.vue`, `PlanItemRow.vue`, the old `App.vue` content, the old `style.css` rules, unused `types/` and Vite assets). **Do not delete** `docs/index.html`, `docs/design.md`, or the backend. List every deleted file in the report. Do not touch `frontend/stitch_ai_agent_travel_planner/`, `frontend/ref/` or `.stitch/` (design references; the user decides about them).

## Acceptance (put evidence for each in your report)

1. `npm run build` and the type check pass; `vitest` covers the SSE parser (split chunks, multi-line data, malformed frames), the artifact-to-card dispatch, markdown sanitization (script/HTML stripped, links untouched), and the stream-state reducer for every event type.
2. **Visual:** screenshots of Home, an active conversation, the plugin panel, the preferences page, light and dark, at 1249×848 and at a phone width. Walk through the checklist in `docs/design.md` A.10 and list any deliberate deviation. Save the screenshots under `docs/superpowers/reports/screens/`.
3. **End-to-end against the real backend with a fake LLM** (the backend tests have scripted fakes; for the browser, add a small dev-only switch or fixture server if needed, and say how): the scenarios 「东京有什么航班」 (flight card with the 演示数据 banner), 「东京有哪些寺庙」 (POI card, map in the right panel), a pending question answered with the option buttons, a confirm card approved and denied, an auth_required card opening the plugin panel, a topic switch showing 「已切到：…」, reload of a conversation restoring cards.
4. Auth flows: register, login, wrong password, 401 mid-session returns to login, logout.
5. No request is made without `X-Requested-With`, and no token or password appears in the console, logs or network payloads other than the auth endpoints.
6. The old frontend files are removed as in task 8; the app builds without them.

## Deliverable

Code in place, uncommitted. Report at `docs/superpowers/reports/2026-12-09-frontend-report.md`: files added/changed/deleted, new dependencies (with exact versions), backend endpoints added in task 1, test results, screenshots, deviations with reasons, and the list of anything blocked on Step 3b (custom plugin form).
