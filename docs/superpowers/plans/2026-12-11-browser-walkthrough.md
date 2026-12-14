# Browser walkthrough of the main flows with the real model

> For: Codex. Author: Claude (plan). Date: 2026-12-11.

## Goal

Drive the real application in a browser (real backend, real model, throwaway account) through the main user flows, fix what breaks, and report the result of each flow. This is the end-to-end check the project has not had: until now only offline tests, offline evals and a few single turns were verified.

Prerequisite: the Tianyi switch (`docs/superpowers/plans/2026-12-11-switch-real-plugin-to-tianyi.md`) is in the tree. The throwaway account has no Tianyi API key, so a live Tianyi query is out of scope; the expected result there is the 「需要连接 天翼出行」 card.

## Setup

- Run your own backend on port 8010 and your own frontend dev server on port 5174 proxying `/api` to 8010. Do not stop or restart whatever is on 8000 / 5173. If the Vite proxy target is not configurable, make it read an environment variable.
- Use a throwaway account (an `@example.invalid` address). Never log in as the user, never open or change the user's conversations.
- Node needs a login shell (`zsh -lc`).

## Flows

For each: do the action, compare with the expected result, record pass or fail, and save a screenshot.

1. **Auth**: register, log out, log in, wrong password. Expected: each works, the error text does not reveal whether the email exists.
2. **First turn**: home → send a message → streamed text. Reload the page → the conversation is in the sidebar and reopens with its messages.
3. **Clarification**: a request missing a required detail → a question card → answer with an option button → the turn continues.
4. **Topic switch**: in one conversation, ask about a different destination → 「已切到：…」 appears, and the earlier topic's state is unchanged when you come back to it.
5. **Confirm gate**: ask to save the itinerary to 我的行程 → confirm card → 取消 (nothing saved), then 确认 (the trip appears under 我的行程).
6. **Lock**: a demo flight card → 「用这个」 → locked state, still locked after reload, 演示数据 banner still shown.
7. **Auth card**: ask for live flights → 「需要连接 天翼出行」 → the button opens the plugin panel on that plugin.
8. **Sub-agents**: a request needing transport, research and an itinerary → nested steps, a progress line, an itinerary card; 「在地图中查看」 opens the map panel.
9. **Memory**: state a preference → 「已记住」 with 撤销 → undo → gone from 我的偏好.
10. **Stop**: press stop during a long turn → 「已停止」, and the composer accepts a new message.
11. **Failure visibility**: a tool that times out or errors shows a visible TIMEOUT / ERROR step, never a silent blank.

## Budget

At most 25 model turns in total. These calls cost the user's model quota. If a flow would go past the budget, stop and report what you have.

## Fixes

Fix the bugs the walkthrough finds, with a test where that is cheap. Do not refactor. If a fix is clearly larger than about an hour, stop and report it instead of starting it.

## Constraints

- Do not call the Tianyi or Ctrip endpoints.
- Do not change `config/models.yaml`.
- Do not commit, stage or push.
- At the end remove only the rows you created (account, conversations, artifacts, memory, plugin state).
- Keep the browser driver outside the repository. If you think it is worth keeping, put it under `scripts/e2e/` and say so in the report.

## Deliverable

Screenshots under `docs/superpowers/reports/screens/2026-12-11-walkthrough/`. A report at `docs/superpowers/reports/2026-12-11-walkthrough-report.md`: one line per flow (pass / fail, what happened), the bugs found and fixed with file references, anything left unfixed, and the number of model turns used. Report in your `worker_done` with the same summary.
