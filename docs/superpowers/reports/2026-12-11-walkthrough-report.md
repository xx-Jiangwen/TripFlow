# Browser walkthrough report

**Date:** 2026-12-14 (Asia/Shanghai)  
**Environment:** isolated backend `127.0.0.1:8010`, Vite `localhost:5174`, Vite
`/api` proxied to `:8010`. The existing `:8000` backend and `:5173` frontend were
not stopped or restarted.  
**Account:** one `@example.invalid` throwaway account; removed after the run.  
**Model quota:** 19 top-level user turns, 18 of which reached the model. One lock
operation was host-only. The delegated sub-agent/planner run necessarily issued
additional provider calls within that turn.

## Flow results

| Flow | Result | What happened |
| --- | --- | --- |
| 1. Auth | PASS | Register, logout, login, and wrong password worked. The wrong-password alert was the non-enumerating “邮箱或密码错误”. |
| 2. First turn | PASS | The reply streamed, survived reload, appeared in the sidebar, and reopened with its message history. Naive DB timestamps were incorrectly rendered eight hours behind; fixed. |
| 3. Clarification | PASS | The Tokyo-to-Hangzhou ambiguity produced “换成杭州，还是另开一趟？” with 替换/另开 buttons. Selecting 另开 replaced the card and continued the turn. |
| 4. Topic switch | PASS | “回到东京那趟” showed “已切到：东京旅行”. The Tokyo trip remained version 1 with its existing state while the separate Hangzhou topic/trip existed. |
| 5. Confirm gate | PASS | Cancel kept the trip count unchanged. Confirm created a new trip and it appeared under 我的行程. The first saved copy lacked destination/date metadata; fixed and verified with a second copy showing 东京 and 2026-12-26 — 2026-12-29. |
| 6. Lock | PASS | A demo flight card showed the demo-data banner and 用这个 changed to 已锁定. Reload originally cleared the UI lock even though the travel state contained it; fixed and reverified after reload with the banner intact. |
| 7. Auth card | PASS | A live-flight request produced “需要连接 天翼出行” without making a Tianyi call. 打开插件设置 opened 我的插件 with 天翼出行 expanded on its API-key field. |
| 8. Sub-agents | PASS, degraded | Nested transport/research/planner steps, in-progress lines, a four-day itinerary card, and the map button were shown. The map panel opened with 32 coordinate-bearing places. Overpass returned 502 and the UI correctly labelled fallback POI data; the planner took 238.6s and the turn also displayed a deadline warning. |
| 9. Memory | PASS | “我不吃海鲜” showed 已记住 and 撤销. Background extraction originally created a duplicate proposal, so undo left a visible copy; fixed. A fresh preference disappeared from 我的偏好 after undo. |
| 10. Stop | PASS | Stop during a long streamed response rendered 已停止, restored the send button, and accepted a new draft. |
| 11. Failure visibility | PASS | Failed `artifact_get` calls rendered as explicit red 失败 tool steps; they were not silent blanks. The turn continued and still delivered flight/research/itinerary artifacts. |

Screenshots are in
[`screens/2026-12-11-walkthrough/`](screens/2026-12-11-walkthrough/).

## Bugs found and fixed

1. **Expired relative-date test** — `tests/test_step2b_agent.py` now derives
   `下周六` from `conversation_date` with `parse_date_value`. No other test had a
   hardcoded date derived from a relative expression.
2. **Lock lost after reload** — conversation detail now returns persisted
   artifact locks from the current trip, and the frontend rehydrates them:
   `src/agent/store.py`, `src/agent/router.py`, `frontend/src/App.vue`,
   `frontend/src/types/chat.ts`. Covered in `tests/test_step2_agent.py`.
3. **Explicit memory duplicated by extraction** — a turn with successful
   host-owned explicit memory writes no longer schedules the extraction pass:
   `src/agent/router.py`. Covered in `tests/test_step3a_memory_search.py`.
4. **Saved itinerary lost destination/date metadata** — saving now inherits
   destinations and dates from the source conversation trip when the artifact's
   days do not carry dates: `src/agent/actions.py`. Covered by
   `test_save_itinerary_inherits_source_trip_metadata`.
5. **UTC timestamps displayed as local time** — naive server datetimes are now
   parsed as UTC before local formatting: `frontend/src/utils/time.ts`, with a
   timezone-independent assertion in `frontend/src/utils/time.test.ts`.

## Left unfixed

- 我的行程 lists conversation-created draft trips before the explicit save
  confirmation. Cancellation did not add a record, but prior drafts were already
  visible, so “My Trips” does not yet represent only confirmed/saved artifacts.
  Separating draft and saved-trip semantics needs a product decision and a schema
  or explicit lifecycle marker.
- The sub-agent flow took 238.6 seconds. It displayed a deadline warning while
  still completing the itinerary, and repeated artifact retrieval failures plus
  duplicate demo flight cards appeared in the transcript. The final artifacts
  were correct, but turn-state messaging and duplicate retrieval remain noisy.
- OSM/Overpass returned 502 during POI research. The fallback and “降级数据” label
  worked, so this was not hidden, but real POI freshness was not available.

## Verification

- Backend affected test files: **42 passed**.
- Frontend Vitest suite: **41 passed**.
- `npm run build`: passed, including `vue-tsc --noEmit`.
- Throwaway cleanup removed 1 account, 5 conversations, 6 trips, 65 messages,
  8 topics, and 7 memory rows, plus their outbox/search-index records.
