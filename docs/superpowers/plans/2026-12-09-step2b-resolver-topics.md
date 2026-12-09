# Step 2b handover: Turn Resolver, query rewrite, topic blocks, artifact_get (backend only)

> For: Codex. Author: Claude (plan). Date: 2026-12-09.
> Authoritative design: `docs/superpowers/specs/2026-12-08-chat-plugin-agent-design.md`. The relevant parts are §8.2–§8.5 (storage, Turn Resolver, context assembly, topic blocks), §8.8 (failure semantics), §15 (rows for Turn Resolver, context assembly and topic blocks) and §16 (rewrite and confidence risks). Where this plan and the spec disagree, the spec wins; report the conflict.
> **Out of scope:** frontend; `memory_items`, ES outbox, `history_search` and `memory_propose` (all step 3). `needs_history` is computed and persisted here, but because there is no `history_search` yet it only produces a trace entry, not a retrieval.

## Starting point (Step 2a, verified 2026-12-09)

- Backend through 2a is uncommitted in the tree: `src/agent/{loop,router,store,transcript,events,actions,subagents}.py`, `src/plugin_host/*`, migrations up to `006`. The 2a report is `docs/superpowers/reports/2026-12-09-step2a-backend-report.md`.
- Baseline: full suite **716 passed, 12 failed, 3 skipped**. The 12 failures are the known live-LLM `403 Free quota exhausted` tests listed in the 2a report. Nothing else may go red.
- The environment rules are the same as in the 2a plan (`docs/superpowers/plans/2026-12-09-step2a-subagents-remote-plugins.md`, "Environment rules"):
  - uv instead of pip;
  - `mcp==2.3.0`;
  - DB tests use `_client_on_test_db`, and every new table goes into `_truncate`;
  - the dev DB stays clean;
  - no commits, and leave unrelated files alone;
  - no secrets in logs or SSE.

## Work items

### 1. Topics as first-class rows (spec §8.2, §8.5)
- New migration `007_...`: a `conversation_topics` table with
  - `topic_id`, `conversation_id`, `user_id`, `title`, `trip_id?`;
  - `status` (`active`/`archived`);
  - `block` JSON (TopicBlock), `summary_version`;
  - `last_turn_index`, `created_at`, `updated_at`.
- `conversation_messages.topic_id` is already there; start filling it on every row.
- Each turn's `TurnIntent` is persisted with the user message. That includes `rewritten`, `slot_answers`, `related`, `needs_history`, `confidence`, and `source` (`rule`/`model`/`fallback`).
- A new topic that involves a destination gets a `status=draft` trip row, unless one already exists (spec §8.2). Its `trip_id` becomes the topic's trip and `conversations.current_trip_id`.

### 2. Turn Resolver, `src/agent/resolver.py` (spec §8.3)
- This step runs **before** the main loop and after login/CSRF. Its output is the `TurnIntent` defined in spec §8.3.
- Run the rules in the order of the spec table:
  1. **answer_pending**. Requires a `pending_need_input`. Then either the message matches one of its options, or it parses as the slot's type (date, number of people, city) and the slot is filled. The resolver writes `slot_answers` into TravelState through `src/state/updates.apply_updates` with source `USER_PROVIDED`. It then builds a **template rewrite** and makes no model call. Use a deterministic date parser that handles 「12.21」「12月21日」「21号」「下周六」 relative to the conversation's date and Asia/Shanghai, plus anything else you find already in `src/`. Example: pending `{slot: start_date, question: 多久去}` with topic 成都, user says 「12.21号」 → `slot_answers={start_date: 2026-12-21}`, rewritten 「我想 2026-12-21 出发去成都」.
  2. **switch_topic**. The message names an existing topic's title or destination city, or says 「刚才那趟」/「上一个」.
  3. **Fast model call**. Use the model configured as the main agent's fast tier, with `disable_thinking` and JSON output. In one call it returns `kind`, `topic_id`, `rewritten`, `related`, `needs_history` and `confidence`. Its input is:
     - the user message;
     - the last 2 raw turns;
     - the topic index, one line per topic;
     - the current topic's TravelState summary;
     - any pending question.

     If there are more than 20 topics, the index is cut to the 20 most recently active plus any whose title or destination literally matches the message. ES-based recall is step 3.
  4. **Ambiguity rule** (overrides 3). A new destination where the current topic's dates overlap or are missing → `ambiguity {question:「换成X，还是另开一趟？」, options:[替换, 另开]}`. The turn ends with SSE `need_input`, using the existing 2a pause mechanism. The answer comes back through rule 1.
  5. **Fallback**. Low confidence (threshold in config, default 0.5) → `continue`. If the model call fails, times out or returns invalid JSON → `continue` with `source=fallback`, logged. The turn is never blocked.
- **Rewrite guard** (deterministic, spec §8.3). Extract the place names, dates and numbers in `rewritten`. Each one must appear in the original message, the last 2 raw turns, or the current or related topic's TravelState. Otherwise drop `rewritten` (set it to the original) and log `rewrite_rejected` with the offending entity.
- Run rules 1 and 2 without a model call. Exception: when the message contains an anaphor or ellipsis (「那/这个/第二个/也/呢/换」 and similar), a rule-1 or rule-2 hit may still call the model, for `rewritten` only.
- Record the resolver latency and `source` in the turn trace. SSE: emit a new `intent` event with `{kind, topic_id, topic_title, switched: bool}`. The frontend will show 「已切到：…」.

### 3. Context assembly uses the intent (spec §8.4)
Extend `assemble_context` to build the layers in this order:
1. Stable prefix.
2. Current-topic TravelState summary plus a card index (artifact id and one-line title), with the line 「冲突时以状态为准」.
3. The current topic's full block, plus full blocks for the topics in `related`. Every other topic gets one line.
4. Recent raw text: the last 2 turns of the conversation, plus the current topic's recent turns, within the token budget (default 6k).
5. The current round: the original message, then `rewritten` (only when it differs), then a compact `TurnIntent`.

When over budget, evict the current topic's oldest raw turns first. Raw artifact data must never enter the context.

### 4. Topic block summaries (spec §8.5)
- Trigger: turns of a topic were evicted from the raw window during assembly. Schedule an **async** incremental summary, old block + evicted turns → new block, using the fast model. Never block the reply on it.
- The block is structured `TopicBlock` JSON:
  - `turn_ranges`, which merge non-contiguous segments into the same topic;
  - `decisions`, `rejected`, `open_questions`;
  - `artifacts`;
  - `summary_version`, which is optimistic: increment it and refuse a stale write.
- Rules:
  - Cap: 400 chars over the text fields. If the result is over the cap, re-compress the block.
  - **No TravelState facts in the block.** Strip any field value that equals a TravelState field value (date, destination, travellers) with a deterministic post-check, and log it.
  - Chitchat goes to a chitchat topic that keeps at most one line.
  - **On failure**: the segment stays unsummarized and is injected as an index line 「第 x–y 轮：<first user sentence>」. Log the error and drop nothing.

### 5. `artifact_get(id)` built-in tool (spec §7.2)
- Mount it on main and on sub-agents. It returns the artifact's model-facing summary plus a size-capped JSON excerpt of its data.
- It checks the user and conversation ownership: a foreign id gets an `ERROR` outcome and must not reveal that the artifact exists.

## Acceptance (put evidence for each in your report)

1. Pending slot short answer: 「我想去成都」 → the agent asks 「多久去」 (NEED_INPUT `start_date`) → 「12.21号」. The resolver uses no model call (assert the fake LLM is not called for the resolver), TravelState `start_date=2026-12-21`, and the rewrite is the template string.
2. Multi-topic script with a fake LLM:
   - Tokyo planning for turns 1–5;
   - a visa question for turns 6–7, which becomes a new topic;
   - 「回到东京那趟」, which is `switch_topic` by rule;
   - 「换成杭州」 while the Tokyo dates exist, which triggers the ambiguity question and pauses;
   - choose 另开, which creates a new topic and a new draft trip, while Tokyo's TravelState stays unchanged.

   Assert the topic_ids on the message rows, and that **no confirmed field was overwritten** (0 such overwrites).
3. Low-confidence or invalid model output → `continue`, `source=fallback`, and the reply still streams.
4. Rewrite guard: the fake model returns a rewrite containing a city that is not in the context → the rewrite is rejected and logged.
5. Context assembly: layer order, the budget eviction order, `related` blocks included, no raw artifact data. These are deterministic tests on the assembled message list.
6. Topic blocks: non-contiguous segments merge into one block; a summary failure degrades to an index line; the block contains no TravelState values; a stale `summary_version` write is refused.
7. `artifact_get` returns the user's own artifact, and gives an `ERROR` without existence leak for a foreign one.
8. Full suite counts, with the known 12 failures listed separately. The dev DB stays clean.

## Deliverable

Code and tests in place, uncommitted. Write the report to `docs/superpowers/reports/2026-12-09-step2b-backend-report.md` with:
- files changed;
- migration;
- config keys added;
- test results;
- deviations from the spec, with reasons;
- frontend contract changes (the `intent` event, the topic list endpoint if you add one).
