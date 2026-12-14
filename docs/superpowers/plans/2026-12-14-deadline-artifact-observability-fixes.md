# Follow-up fixes: turn deadline, artifact_get, trace details

> For: Codex. Author: Claude (plan). Date: 2026-12-14.

## Why

A real-model benchmark on 2026-12-14 (10 turns, kimi-k3.1-pro, throwaway account without a Tianyi key) and the browser walkthrough showed three things. The trip planner takes 205–338 s, so planner turns pass the 240 s turn deadline and end as `deadline` even though the itinerary is produced and saved. `artifact_get` fails in the sub-agent flow and the model repeats the internal failure wording to the user. A review of the trace code found three small correctness gaps.

## 1. Turn deadline

- `config/agents.yaml`: `main.turn_deadline_s` and `trip_planner.turn_deadline_s` go from 240 to 420. Leave the transport and research values.
- The deadline must actually stop work. Today `_run_trip_planner` runs the orchestrator task to completion whatever the deadline, and the loop only notices afterwards. Pass the turn deadline into tool execution so that:
  - the planner polls against it, cancels its orchestrator task when it passes, and returns a TIMEOUT outcome;
  - ordinary tool calls are bounded by the remaining time and cancelled on timeout, recorded as TIMEOUT;
  - after the `done: deadline` event nothing else is emitted for that turn (no late artifact, no late progress).
- Tests: a slow fake planner ends the turn with reason `deadline` within the deadline plus a small margin, emits nothing after `done`, leaves no running task, and records `deadline` in the trace; a planner that finishes inside the new deadline ends as `completed`.

## 2. Planner speed

The planner's model calls (`chat`, `chat_json`, `chat_with_tools`, `chat_stream` in `src/llm.py`) do not send `enable_thinking: False`; only `chat_messages` has `disable_thinking`. An earlier finding in this project was that thinking tokens made the planner take 479 s instead of 39 s.

- Measure before changing anything: one planner turn as it is now, then one with thinking disabled on the planner path, same prompt, on a throwaway account against your own backend on port 8010. Budget: at most 4 real planner turns in total.
- If disabling thinking is clearly faster and the itinerary is still valid, keep it, driven by `config/agents.yaml` (`trip_planner.disable_thinking: true`) and passed through to the planner's model calls. **Do not edit `config/models.yaml`.**
- If it is not faster, leave the planner as it is and report the numbers.

## 3. artifact_get

Known: the router saves every artifact event, including sub-agent ones, before yielding it; the main agent sees card ids in the "结果卡片索引" lines and in delegate reports. In the real runs the main agent still called `artifact_get` and got `not_found` several times, then wrote "（系统提示：artifact_get调用失败…）" into its reply. The id it passed is not recorded anywhere.

- Make failures diagnosable: log the requested id (an opaque id, not user content) when `artifact_get` does not find it.
- Find the root cause with one real reproduction (a POI question, throwaway account) or by reasoning from the code, and fix it. Check at least: the model passes something that is not an artifact id (a tool call id, a truncated or invented id); the artifact is not stored under this conversation; a timing problem within the turn.
- Whatever the cause, a miss must not leak: the failure content must not read like a system note and must not invite the model to repeat internal names. When the id is unknown, tell the model which ids this conversation actually has, so it can correct itself. Add a line to the main prompt that internal tool names, arguments and system wording are never repeated to the user.
- Tests: not-found returns the conversation's valid ids; a sub-agent artifact id fetched in the same turn succeeds; the failure content contains no "系统提示" wording.

## 4. Trace details

- `TurnTraceStore.save` inserts a placeholder row into `users`. Do that only when `TRIPFLOW_ENV=dev` (the flag the plugin host already uses). Otherwise a missing user means the trace is skipped with a debug log; a trace write must never create a user.
- An LLM call that raises must record its span with status `ERROR`, not `OK`.
- Metrics: add `tool_failure_rate` (TIMEOUT + ERROR over all tool spans) and `tool_by_status` (counts per status). Keep `tool_success_rate` and say in `docs/AGENT_CONTRACTS.md` that gate outcomes (NEEDS_AUTH, DENIED) count as non-success there. Update the CLI to print the new fields.
- Tests for each.

## Constraints

- The working tree holds uncommitted work from the plugin switch, the walkthrough and the observability round, plus the user's own `config/models.yaml` and untracked directories. Leave all of it alone except the files this plan names. `config/models.yaml` is read-only.
- A backend with the current code runs on port 8000 and a frontend dev server on 5173: do not stop or restart either. Run your own backend on 8010 for the real runs.
- Real runs use a throwaway `@example.invalid` account and remove only its rows afterwards, including trace rows. Never log in as the user.
- Do not call the Tianyi or Ctrip endpoints.
- Do not commit, stage or push.

## Acceptance (report evidence for each)

1. Deadlines are 420 in `config/agents.yaml`; the deadline tests above pass; the full backend suite is green with counts.
2. Planner timings before and after, and whether thinking was disabled; the itinerary from the faster run is valid.
3. The root cause of the `artifact_get` miss, the fix, and the tests.
4. The trace tests pass; `scripts/metrics_report.py` prints the new fields.
5. Files changed, real model turns used, and anything left open.

## Deliverable

Code in place, uncommitted. Report in your `worker_done`.
