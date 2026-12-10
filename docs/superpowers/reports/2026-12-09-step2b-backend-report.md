# Step 2b backend handover report

Date: 2026-12-09

## Delivered

- Added first-class conversation topics, persisted `TurnIntent` on user-message
  rows, topic/trip assignment on all new user, assistant, and tool rows, and a
  draft trip for each new destination-based topic.
- Added a deterministic-first Turn Resolver ahead of the main agent loop.
  Pending-slot answers and explicit topic switches use rules; the fast model
  handles the remaining classification, rewrite, related-topic, and
  `needs_history` output.
- Added the ambiguity pause and resume path: 「换成X，还是另开一趟？」 emits
  `intent`, `need_input`, and `done`, and 「另开」 creates a separate topic and
  draft trip without modifying the previous topic's TravelState.
- Added deterministic rewrite validation for cities, dates, and numbers.
- Added the five-layer context assembly with token-budget eviction of the
  current topic's oldest raw turns, related full topic blocks, one-line indexes
  for other topics, and artifact cards represented only by id/title.
- Added asynchronous incremental `TopicBlock` summaries, non-contiguous range
  merging, the 400-character cap and re-compression, TravelState fact stripping,
  optimistic version checks, and degraded index lines on failure.
- Added host-owned `artifact_get(id)`, mounted on both main and sub-agents, with
  user/conversation ownership checks and a 4,000-character JSON excerpt cap.
- Added the new `intent` SSE event.

## Files changed

- `config/agents.yaml`
- `scripts/migrations/007_step2b_resolver_topics.sql`
- `src/llm.py`
- `src/agent/builtin_tools.py`
- `src/agent/events.py`
- `src/agent/intent.py`
- `src/agent/loop.py`
- `src/agent/resolver.py`
- `src/agent/router.py`
- `src/agent/store.py`
- `src/agent/topics.py`
- `src/agent/transcript.py`
- `tests/agent_fakes.py`
- `tests/conftest.py`
- `tests/test_agent_api.py`
- `tests/test_step2_agent.py`
- `tests/test_step2b_agent.py`
- `docs/superpowers/reports/2026-12-09-step2b-backend-report.md`

No commits were created.

## Migration

`007_step2b_resolver_topics.sql` adds:

- `trips.status`, defaulting existing real trips to `active`; resolver-created
  destination topics use `draft`.
- `conversations.current_topic_id`.
- `conversation_messages.intent` for the persisted `TurnIntent`.
- `conversation_topics`, including topic/conversation/user/title/trip/status,
  TopicBlock JSON, `summary_version`, and `last_turn_index`.

`conversation_topics` was added to the test `_truncate` list.

## Config keys added

- `resolver_confidence_threshold: 0.5`
- `resolver_timeout_s: 8`
- `resolver_model: qwen-fast`
- `topic_summary_char_cap: 400`
- `artifact_get_max_chars: 4000`

No dependencies were added.

## Acceptance evidence

1. `test_pending_date_short_answer_is_rule_only_and_template_rewritten` starts
   with a Chengdu topic and a pending `start_date`, answers 「12.21号」, and
   verifies the resolver fake is never called, the state becomes
   `2026-12-21`, and the rewrite is
   「我想 2026-12-21 出发去成都」.
2. `test_multi_topic_ambiguity_pauses_and_choice_keeps_tokyo_state` runs the
   ten-turn Tokyo/visa/Tokyo/ambiguity/另开 script through the real API and
   MySQL test schema. It checks every user row has `topic_id` and `intent`,
   Tokyo rows span turns 1–5 and 8–9, visa rows span 6–7, turn 10 belongs to
   Hangzhou, Tokyo and Hangzhou have distinct draft trips, Tokyo state remains
   unchanged, and no confirmed field is overwritten in turns 9–10. Rule hits
   use no resolver model call for 「回到东京那趟」 and 「另开」.
3. `test_low_confidence_and_invalid_json_fall_back_and_still_stream` verifies
   both cases produce `kind=continue` and `source=fallback`; the API still emits
   streamed text and `done`.
4. `test_rewrite_guard_rejects_entity_not_in_context` feeds a rewrite
   containing 大阪 against a context containing only 「那趟呢」 and verifies
   the rewrite is replaced by the original and `rewrite_rejected` is logged.
5. `test_context_layer_order_budget_eviction_and_no_raw_artifact_data` verifies
   state before blocks before raw turns, oldest-current-topic eviction, the
   visa related block, id/title artifact cards, original/rewrite/intent ordering,
   and absence of artifact raw data.
6. `test_topic_blocks_merge_ranges_strip_state_and_refuse_stale_write` verifies
   `[[3,3],[9,9],[15,16]]`, state-value removal, and a refused stale
   `summary_version` write. The companion failure test verifies degraded index
   lines are returned/logged and persisted without advancing the summary.
7. `test_artifact_get_own_and_foreign_have_no_existence_leak` verifies owner
   access, size truncation, a fixed ERROR for a foreign user, no card-content
   leak, and model-callable mounting through `AgentRunner`.
8. Full suite: **724 passed, 12 failed, 3 skipped** in 54.75 seconds.

### Known full-suite failures

All 12 failures are the same pre-existing live-LLM `403 Free quota exhausted`
tests listed in the Step 2a report:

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

The development `tripflow` database still has zero rows in `conversations`,
`conversation_messages`, `conversation_topics`, `artifacts`, and `trips`.

## Deviations from the spec

- `history_search` is not implemented because it is explicitly Step 3 scope.
  `needs_history=true` is computed, persisted in the user row's TurnIntent trace,
  and logged, but no retrieval occurs yet.
- A failed summary persists its degraded
  `第 x–y 轮：<用户首句>` lines in the topic's `block.degraded_index` without
  advancing `summary_version`. This preserves the index for future assembly
  while keeping the segment semantically “unsummarized”; the ordinary TopicBlock
  decision/rejected/open-question fields remain untouched.
- When rule 1 or rule 2 matches, the resolver does not make the optional extra
  model call merely to improve an anaphoric rewrite. It uses the original
  message, which is the lower-risk deterministic behavior.
- No topic-list endpoint was added; the deliverable only requires reporting one
  if it exists. Existing trip APIs expose resolver-created draft trips.

## Frontend contract changes

- New SSE event:

  ```text
  event: intent
  data: {kind, topic_id, topic_title, switched}
  ```

  It is emitted immediately after `session` for ordinary message turns.
  `switched=true` is the signal for 「已切到：…」.
- Ambiguity turns use the existing pause contract, with this shape:

  ```text
  event: need_input
  data: {
    question: "换成杭州，还是另开一趟？",
    options: ["替换", "另开"],
    field: "topic_mode"
  }
  ```

  The selected option is sent as the next normal `message`; no request-body
  schema change is required.
- `done.reason=need_input` remains unchanged.
- `artifact_get` is available to the model on main and sub-agent mounts; it adds
  no user-facing SSE event beyond the existing `tool_call`/`tool_result`.

## Addendum: origin vs destination fix (2026-12-10)

The real conversation 「我想去成都玩玩」 → 「我想玩5天吧，下周一出发从杭州出发…」
exposed three coupled defects: bare city fallback treated 杭州 as a destination,
Rule 4 did not distinguish origin from destination or implement the date
condition, and the continue path could silently write such a city into `dest`.

The resolver now parses route roles deterministically:

- `从X`、`由X`、`X出发`, and the left side of `X飞Y` / `X到Y` / `X去Y` are origins.
- Only cities following destination markers (`去`、`到`、`往`、`飞往`、`前往`,
  `换成`, `改去`, `改成`, or `Y玩/旅行/游`) are destination candidates.
- A bare city mention is usable for topic switching but does not trigger the
  ambiguity rule and cannot rewrite existing `dest`.

`TravelState.origin` is now a tracked `FieldValue`; stored JSON without it loads
with an unset default. Origin is included in resolver/context state summaries,
the transport delegate brief, `ParsedConstraint`, and the existing flight mock's
`origin` argument path. No new plugin tool parameters were created.

Rule 4 now requires a marked destination, a different already-set current
destination, no pending-answer path, and overlapping/missing dates. A confident
`continue` rewrite that retains the current destination wins. An unambiguous
single-target explicit replacement updates the current topic directly; otherwise
the existing `替换/另开` pause is used.

Deterministic regression coverage is in
`tests/test_step2b_origin_destination.py`. The exact follow-up preserves
`dest=成都` and writes `origin=杭州`, `days=5`, the next Monday relative to the
conversation date, and `budget_cny=5000`. The offline eval now has explicit
state and ambiguity hard gates:

- routing: 15/15
- topic attribution: 100%
- origin/destination state: 15/15
- ambiguity decisions: 6/6
- confirmed fields overwritten: 0

Final verification on 2026-12-10:

- backend: **773 passed, 3 skipped, 0 failed**
- Step 3b offline evals: **all gates PASS**
- frontend tests: **39 passed**
- frontend production build: **PASS**

Database isolation audit: the development database already contained the real
reported conversation and earlier user-created trips before this verification.
Their timestamps predate this worker run, so they were left untouched. The new
regression tests and eval run added no development-database rows; database-backed
tests remain on `tripflow_test`.
