# Switch the default real plugin from Ctrip Wendao to Tianyi Travel

> For: Codex. Author: Claude (plan). Date: 2026-12-11.

## Goal

天翼出行 (`plugins/builtin/tianyi-travel/`) becomes the default real plugin for flights, trains and hotels. 携程问道 stays in the repository, unchanged, but is **off by default** and can be switched back on per user in the plugin panel. Nothing is deleted. No credential is touched.

The package already loads cleanly (checked 2026-12-11, no network): 8 tools, mounts `main` + `transport`, `dataClass: real`, auth header `X-API-Key` bound to token field `API_KEY`, attempt 30 s / total 60 s, `stateless: false`. The frontend already has `frontend/src/utils/tianyiArtifact.ts` and `ArtifactCard.vue` handles `tianyi-travel`.

## Work items

### 1. Default-off for a configured list of plugins

- `src/plugin_host/settings.py`: add `disabled_by_default: tuple[str, ...]` to `PluginSettings`, read from `config/config.yaml` → `plugins.disabled_by_default` (a list) and env `TRIPFLOW_PLUGINS_DISABLED_BY_DEFAULT` (comma-separated). Empty when absent.
- `src/plugin_host/auth.py::is_enabled`: when there is no `plugin_user_state` row (and when there is no user or no pool), return `plugin not in plugin_settings().disabled_by_default` instead of `True`. An explicit row always wins in both directions.
- `config/config.yaml`: `plugins.disabled_by_default: [ctrip-wendao]`.
- Every caller already goes through `is_enabled` (tool projection `tools_for_async`, skill projection `skills_for_async`, the call gate, the list endpoint). Confirm that, and change a caller only if it bypasses it.

### 2. Ship the Tianyi package

`plugins/builtin/tianyi-travel/` is untracked. It will be committed as it is; do not edit its files unless a check fails, and do not stage or commit anything yourself. Confirm it contains no credential value (only the `API_KEY` field declaration in the token schema).

### 3. Update what assumes Ctrip is the real plugin

- `evals/run_step3b_evals.py`: the `auth_required` gate case calls `ctrip_wendao__search_info`; switch it to `tianyi_travel__check_flight` with its required arguments (`ori_cityname`, `des_cityname`, `date`), and update the fixture case that expects the Ctrip tool. Keep the case count and the hard gates.
- `scripts/frontend_demo_server.py`: the fake replies keyed on 携程问道 / `ctrip_wendao__search_info` become 天翼出行 / `tianyi_travel__check_flight`.
- Tests: `tests/test_ctrip_resilience.py`, `tests/test_ctrip_hedged.py`, `tests/test_plugin_cache_quota.py` exercise the Ctrip package's own behaviour and stay, because the package stays. In `tests/test_step2_agent.py`, `tests/test_agent_host.py`, `tests/test_step3a_memory_search.py` change only the places where Ctrip is used as "the real plugin" for a generic behaviour and would break or mislead with it default-off. Add tests for item 1.
- Docs: in `docs/superpowers/specs/2026-12-08-chat-plugin-agent-design.md`, `docs/AGENT_CONTRACTS.md` and `docs/roadmaps/TripFlow_MultiAgent_Travel_Planning_Roadmap.md` add a short dated note (2026-12-11) that the default real plugin is 天翼出行 and 携程问道 is default-off. Do not rewrite the step reports or earlier plans.

### 4. Prove the Tianyi result path offline

Nobody has a Tianyi API key yet, so this must run against a **local** fake streamable-http MCP server that returns Tianyi-shaped JSON (`data.tripList[0].flightItineraryList` with `detailUrl`, `data.hotelList` with `detailUrl`).

- Show that a tool call through the host produces an artifact whose data reaches `tianyiArtifact.ts` (`artifact.data.data.tripList` / `.hotelList`) and renders as the flight / hotel card with prices and `detailUrl` links.
- If the raw JSON does not survive into the artifact, fix the host so that it does without breaking the Markdown rendering. The link notice in `src/plugin_host/outcome.py` for `tianyi-travel` must still appear when no `detailUrl` is present.
- Take one browser screenshot of the rendered card against the frontend dev server with mocked API (the technique used for the composer fix: a driver outside the repo, `/api/*` fulfilled locally).

## Constraints

- The working tree has the user's own uncommitted `config/models.yaml` (kimi model) and untracked `.lsf/`, `.stitch/`, `01_initial.png`, `frontend/ref/`. Leave them alone. `plugins/builtin/tianyi-travel/` is the user's work: read it, do not rewrite it.
- **No request to `https://skill.118114.cn/mcp` and none to the Ctrip endpoint.** No key is available and failed auth attempts may be rate-limited.
- Do not commit, stage or push.
- Tests use the test database only; remove only rows you created. Do not log in as, or change data of, the user's account.
- Node needs a login shell (`zsh -lc`).

## Acceptance (report evidence for each)

1. A fresh user with no `plugin_user_state` rows: `GET /api/plugins` lists 天翼出行 enabled and 携程问道 disabled; the `main` and `transport` tool lists and skill lists contain Tianyi and not Ctrip; a row that enables Ctrip brings its tools and skill back.
2. The Tianyi package loads with its 8 tools and the `X-API-Key` binding.
3. The fake-server test passes and the screenshot shows a flight or hotel card with price and link.
4. The step3b evals pass with the Tianyi `auth_required` case; counts unchanged.
5. Full backend suite and frontend tests + build are green; give the counts.
6. List every file changed, and say plainly what still needs the user's API key.

## Deliverable

Code in place, uncommitted. Report in your `worker_done` with the evidence above.
