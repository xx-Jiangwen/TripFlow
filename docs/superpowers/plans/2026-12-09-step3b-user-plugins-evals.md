# Step 3b handover: user-defined plugins, evals, doc sync (backend only)

> For: Codex. Author: Claude (plan). Date: 2026-12-09.
> Authoritative design: `docs/superpowers/specs/2026-12-08-chat-plugin-agent-design.md`. Relevant parts: §9 (user plugins, form A), §13 (security), §14 "第 3 步", §15 (tests), §0.1 (product boundary). Where this plan and the spec disagree, the spec wins; report the conflict.
> **Out of scope:** frontend (the plugin form UI comes later; backend endpoints only).

## Starting point (Step 3a, verified 2026-12-09)

- Steps 1–3a are in the tree, uncommitted. Migrations run up to `008`. See the reports in `docs/superpowers/reports/`.
- Baseline: full suite **683 passed, 12 failed, 2 skipped**. The 12 failures are the known live-LLM `403 Free quota exhausted` tests. Nothing else may go red.
- Environment rules are the same as in the 2a plan ("Environment rules"): uv instead of pip; DB tests use `_client_on_test_db`; new tables go in `_truncate`; the dev DB and dev ES stay clean; no commits; no secrets in logs, SSE, exceptions or the repo.

## Work items

### 1. User-defined plugins, form A (spec §9)
- Backend endpoints (login + CSRF required, per user, all under `/api/plugins`):
  - `POST /api/plugins/custom`: create from the §9.1 form (name, description, remote MCP URL, token fields, skill text);
  - `PUT /api/plugins/custom/{id}`: edit;
  - `DELETE /api/plugins/custom/{id}`: delete, including stored credentials;
  - `POST /api/plugins/custom/{id}/test`: connect, run `tools/list`, return the tool names.
- The host **generates** a WB-format package from the form (`plugin.json`, `mcp.json`, `connectors`, `token-schema.json` where tokens are needed, a `SKILL.md`). User plugins are **remote MCP only**: `inProcess` and `stdio` must fail validation. A user plugin cannot claim `dataClass: real`; the host fixes it, and a user plugin cannot choose renderers other than the built-in table (default `markdown`).
- **SSRF protection** (spec §9.1, §13), checked on **every connection** and on every redirect hop:
  - only `https`, or `http` only when `TRIPFLOW_ENV=dev`;
  - resolve the host, then reject loopback, private (10/8, 172.16/12, 192.168/16), link-local (169.254/16 incl. cloud metadata), CGNAT, multicast and IPv6 equivalents; reject when any resolved address is blocked;
  - connect to the validated IP, so a DNS rebind between check and use cannot slip through;
  - reject URLs with credentials in them and non-standard schemes; cap redirects.
- Tests: 127.0.0.1, 10.x, 169.254.169.254, `localhost`, IPv6 loopback, a redirect to a private address, a DNS name that resolves to a private address, and a rebind simulation. Each must be rejected, and the rejection must be an explicit error, not an empty result.
- No default `Bearer` prefix: the form must say how the token goes in (header name + optional prefix), per spec §9.1.
- Export: `GET /api/plugins/custom/{id}/export` returns a zip with no credential values. The zip must pass the WorkBuddy validator (see `/Users/xiaoxin/WorkBuddy/2026-12-07-18-42-37/docs/WorkBuddy插件开发技术规范.md` §6 and any `validate_plugin.py` referenced there; if the script is not available locally, implement the same checks in a test and say so in the report).
- Third-party tool output stays untrusted data: it reaches the model as a tool message, and the system prompt already says instructions in it are not to be executed. Add a test with a hostile fake server returning instructions in its result and assert the host does not act on them (e.g. no extra tool call is made by host code).
- Per-user caps: max custom plugins per user (default 10) and per-call timeout/size limits from config.

### 2. Evals (spec §14 step 3, §15)
Add to `evals/` using the repo's existing harness conventions (`tests/test_evals_harness.py` shows them). Offline, with **recorded LLM responses**, so they run without the live model and cost nothing.
- **Routing eval**: 15 fixed user phrasings → expected tool or delegate target. Cover: single flight query (direct tool), flight plus itinerary (parallel delegates), POI question, chitchat (no tool), a write request (confirm gate), and no-ctrip-credentials (`auth_required`).
- **Intent/memory eval**: multi-topic scripts → report
  - topic attribution accuracy;
  - **confirmed fields overwritten by mistake**: must be 0, and the eval fails otherwise;
  - memory scope error rate;
  - whether any third-party plugin call carried memory content: must be 0.
- A single command prints a summary table and exits non-zero on any hard-gate failure. Document it in the report.

### 3. Doc sync
- `docs/roadmaps/TripFlow_MultiAgent_Travel_Planning_Roadmap.md` §2.1: apply the boundary change from spec §0.1 (price display + jump links through plugins; still no in-product ordering, payment or budget planning; demo data labelled). Add a short dated note that the old "no flight/hotel" line was superseded and why.
- `ARCHITECTURE.md`: add the chat+plugin layer (plugin host, agent loop, sub-agents, resolver, storage layers incl. the ES derived index and the removal of the old `src/memory` hybrid).
- `docs/AGENT_CONTRACTS.md`: add contracts for `TurnIntent`, `SubAgentReport`, `ToolOutcome`, and the SSE event list.
- Keep edits factual and scoped; do not rewrite unrelated sections.

## Acceptance (put evidence for each in your report)

1. Create, edit, test and delete a custom plugin against a **local** fake remote MCP server. `dev` mode permits the loopback address for this test only; prove that outside dev the same URL is rejected.
2. Every SSRF case above is rejected, with explicit errors.
3. The exported zip contains no credential values and passes the validator checks.
4. The hostile-output test passes.
5. Both evals run offline with one command; the hard gates are enforced (show a deliberately broken run failing).
6. Docs updated as described; list the sections you touched.
7. Full suite counts with the known 12 failures listed separately. The dev DB and dev ES stay clean.

## Deliverable

Code, tests and docs in place, uncommitted. Report at `docs/superpowers/reports/2026-12-09-step3b-backend-report.md`: files changed, migrations, config keys, test and eval results, deviations with reasons, and the frontend contract (the custom-plugin form fields and the endpoints).
