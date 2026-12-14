# Fix the known defects found by the walkthrough and the benchmark

> For: Codex. Author: Claude (plan). Date: 2026-12-14.

## 1. The planner must ask instead of returning nothing

`python -m evals.run_evals_multiagent` reports 3/5. `japan-first-visit-unplanned` ("我想去日本玩") and `japan-returning-explorer` fail: the planner cannot determine the city, the reply to the user is empty, and "请确认目的地" only reaches the errors log. The scenarios expect a readable question (`expect_asks_user`) and no itinerary.

- When the destination or the number of days cannot be determined, the planner returns a clarification: `param_result.complete = False` with a non-empty `reply` asking which city and how many days, plus options drawn from the supported destination list. No itinerary is generated.
- Through the chat path this becomes the existing `need_input` card; the host already turns `param.complete is False` into NEED_INPUT. Do not add a second clarification channel.
- The eval must report 5/5, with both scenarios asking the user and producing no itinerary. Do not weaken the scenario assertions.

## 2. One card per identical read-only tool call in a turn

The walkthrough's sub-agent turn showed the same demo flight card twice, next to repeated artifact fetches.

- A tool marked `idempotent: true` in its manifest, called twice in one turn with the same arguments by the main agent and its sub-agents, produces one card: the second call reuses the first outcome, is told the card is already shown, and emits no second artifact event.
- The frontend renders a card id at most once per conversation view.
- Tools without `idempotent: true` keep their current behaviour.
- Tests at both layers.

## 3. POI source reliability

`src/providers/osm_provider.py` and `src/providers/geocoding.py` use one Overpass endpoint (`overpass-api.de`) and one Nominatim endpoint. On 2026-12-14 Overpass returned 502, and a Chengdu query returned no places, so the planner ran without POI data.

- Fail over across several public Overpass mirrors, listed in one place, with a short per-mirror timeout and one retry on 429 or 5xx. Do the same for geocoding where a second public endpoint exists.
- Cache successful lookups in-process for one hour, keyed by city and interests, so a repeat within a turn does not hit the network again.
- When everything fails, keep the existing behaviour: fall back and label the data 降级数据. An empty answer from a healthy mirror stays EMPTY, not fallback.
- No API key and no new dependency. Tests use a fake HTTP client; no real network in tests.

## 4. Draft trips in 我的行程

`GET /api/trips` lists every trip of the user, including the state trips the agent creates for a conversation topic before the user confirms a save. The panel says only confirmed trips appear there.

Product decision: keep drafts visible, but mark them.

- Migration `010`: `trips.origin` (`topic` | `saved`), backfilled so that trips referenced by a conversation or a topic are `topic` and the rest are `saved`.
- `TripOut` carries `origin`; `GET /api/trips` returns all trips, newest first, each with its origin.
- The panel shows saved trips first, then a separate group 「草稿 · 来自对话，尚未保存」 with a badge, and a filter to show saved only. Deleting a draft keeps working.
- Tests for the backfill, the API field and the panel grouping.

## Constraints

- The tree is commit `9c422a2` plus the user's own `config/models.yaml` and untracked directories. Leave those alone. Do not commit, stage or push.
- A backend runs on port 8000 and a frontend on 5173: do not stop or restart them. Use 8010 and 5174 for your own.
- Real model calls are not needed. If one is truly necessary, keep it to 3 turns on a throwaway account.
- No calls to the Tianyi or Ctrip endpoints.

## Acceptance (report evidence for each)

1. The multi-agent eval reports 5/5.
2. The duplicate-card tests pass at both layers.
3. The POI failover and cache tests pass.
4. The draft-trip migration applies on the test database; API and panel tests pass.
5. The full backend suite and the frontend tests and build are green; give the counts.
6. After items 1–3, run the legacy suite `python -m evals.run_evals` (2 of 4 pass today) and report the pass count. Fix a failure only when its cause is one of the items above; otherwise leave it and say so.
7. List the files changed and anything left open.

## Deliverable

Code in place, uncommitted. Report in your `worker_done`.
