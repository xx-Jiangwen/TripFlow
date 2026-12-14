# Step 3, slice A: token cost governance

> For: Codex. Author: Claude (plan). Date: 2026-12-14.

## Goal

Every turn has a token budget that covers the whole prompt and a hard per-turn cap. Cost is attributable by purpose and by prompt component. The effect is measured on a fixed benchmark, before and after.

Today (main = `5da8620`): 10,614 tokens per turn on average, P95 26,993, about 3 model calls per turn. `context_budget_tokens` (6000) only covers conversation history. The system prompt, the plugin skill texts and the tool schemas are outside the budget and are resent on every call.

## 1. Benchmark script `scripts/bench_turns.py`

- A fixed prompt set of 12 turns: six single-turn prompts (chitchat; a flight request; a POI question; a train request; a stated preference; a parks question) and one six-turn conversation (plan a trip; ask to save it; confirm; revise one meal; a follow-up question; a topic switch).
- Takes `--base-url`. Registers a throwaway `@example.invalid` account, runs the turns through `POST /api/agent/chat`, then prints the same aggregates as `scripts/metrics_report.py` for that account plus one line per turn (tokens, model calls, duration, outcome).
- `--cleanup` deletes only that account's rows, in every table that has a `user_id` column, and prints what it deleted.
- It costs model quota. It must not run in CI. Document it in the README's test section in one line.

## 2. Attribution in traces

- Model spans get a `purpose`: `main`, `resolver`, `memory_extract`, `memory_topic`, `subagent:transport`, `subagent:research`, `planner`. Set it through a context variable next to the trace context variable, so call sites do not change shape.
- Model spans from the agent loop also get `prompt_breakdown`, estimated with `estimate_tokens` from `src/agent/transcript.py`: `system`, `skills`, `tools`, `memory`, `history`, `tool_results`, `current`. Other purposes record what they can (`system` and `current`).
- If the provider reports cached tokens (`prompt_tokens_details.cached_tokens` or equivalent), record them on the span. Do not send any provider-specific option.
- Metrics API and CLI: add `tokens_by_purpose` (calls, tokens) and `prompt_breakdown_average` per turn. Keep the existing fields.
- Tests with the fake LLM.

## 3. Whole-prompt budget

- New `AgentConfig.prompt_budget_tokens`, default 12000 for `main` and 8000 for the sub-agents, in `config/agents.yaml`. The budget covers system prompt, skill texts, tool schemas, memory context, history and the current round's tool results.
- History gets what remains, with a floor of 1500 tokens; below the floor keep only the newest turn. `context_budget_tokens` stays as the history cap when it is smaller.
- When the fixed parts leave too little, evict in this order, each step logged at debug level: other-topic index, then related topic blocks, then memory context halved, then optional tools. Delegates and write tools are never dropped; among optional tools, those whose manifest marks them `idempotent` go first.
- Within a turn, when a later step would exceed the budget, fold the oldest tool results into a one-line placeholder that keeps the `[artifact:…]` reference. Never remove an assistant tool-call message or its tool replies.
- Tests: a long fake history with a large tool list gives a prompt within budget that still contains the newest turn; the eviction order is as specified.

## 4. Per-turn token cap

- New `AgentConfig.max_tokens_per_turn`, default 40000 for `main`, 0 meaning off. Sub-agents and the planner count toward the main turn's total through the same trace.
- Before another tool step, if the tokens used so far plus the next call would pass the cap, stop calling tools and make one final call without tools, the same path as `max_steps`. The `done` reason and the trace outcome are `token_budget`; the frontend shows it like `max_steps`, as a neutral note.
- When the provider returns no usage, fall back to the estimate so the cap still works.
- Tests: a fake LLM that reports large usage triggers the stop; the turn still ends with a final answer and one trace row with outcome `token_budget`.

## 5. Measure

- Run the benchmark against your own backend on port 8010 **before changing any code**, then again after. Both runs must use the same `config/models.yaml`; if the user's file changes during the task, restore the copy you started with. Never edit that file.
- Report: tokens per turn (average, P95) before and after; tokens by purpose; the prompt breakdown; whether any turn hit the cap; which of items 3 and 4 moved the number and by how much.

## Constraints

- The tree is `5da8620` plus the user's own `config/models.yaml` and untracked directories. Leave those alone. Do not commit, stage or push.
- A backend runs on port 8000 and a frontend on 5173: do not stop or restart them.
- Real model calls: at most 26 turns in total, all on the throwaway account; remove its rows at the end.
- No calls to the Tianyi or Ctrip endpoints.

## Acceptance (report evidence for each)

1. `scripts/bench_turns.py` runs end to end and cleans up after itself.
2. The attribution fields appear in traces, the metrics API and the CLI; tests pass.
3. The budget and the cap behave as specified; tests pass.
4. The full backend suite and the frontend tests and build are green; give the counts.
5. The before/after table from item 5, with the purpose breakdown.
6. Files changed, model turns used, anything left open.

## Deliverable

Code in place, uncommitted. Report in your `worker_done`.
