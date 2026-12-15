# XHS guides as a built-in plugin (`guide-search`) + a loud dataset path

> For: Codex. Author: Claude (plan). Date: 2026-12-14.
> Repo: worktree `/Users/xiaoxin/orca/workspaces/TripFlow/trout`, branch `xx-Jiangwen/feat-agent-interrupt-replan`. Backend only; no frontend work.

## Why

The scraped Xiaohongshu notes (`data/xhs_travel_dataset/`: 160 notes, 32 cities, 142 with usable text) are only reachable from the planner's internal RAG (`src/rag_store.py` → `orchestrator.rag_node` → `plan_agent`). The main agent and the `research` sub-agent cannot call it: `delegate_research` is described as "查目的地攻略…带来源" (`src/agent/subagents.py`) but only has `poi-search`. So "我没去过成都，介绍一下成都" is answered without the notes, and no source card is shown.

Two facts found while planning shape the work:

- With 5 notes per city, `RAGStore.search`'s `top_k=5` returns every usable note of the city. The `topic` argument changes the order at most, never the set. A tool advertised as topic search on top of it would be lying about what it does.
- The dataset path is hard-coded and cwd-relative, and the directory is gitignored (488 MB, only in the main checkout). In any fresh worktree `SUPPORTED_CITIES` silently drops from 34 to 2 and RAG returns empty. In this worktree that is 31 failing tests in `tests/test_dest_gate.py` and `tests/test_xhs_parser.py` (baseline for those two files plus `tests/test_rag_store.py`: 31 failed, 64 passed).

## 1. Dataset path: one resolver, loud when missing

New `src/knowledge/paths.py`:

- `xhs_dir() -> Path`: `TRIPFLOW_XHS_DIR` (call `load_dotenv()` first so `.env` works), else `knowledge.xhs_dir` in `config/config.yaml`, else `data/xhs_travel_dataset`. Relative paths resolve against the repo root, not the cwd.
- `xhs_available() -> bool`: `(xhs_dir() / "posts.csv").is_file()`.

Use it in `src/knowledge/xhs_parser.py` (`default_dataset_path`), `src/destinations.py` (`_load_data`) and `src/rag_store.py` (default `xhs_dir`). Explicit constructor arguments keep their meaning (`xhs_dir=None` still means off).

- `config/config.yaml`: add `knowledge: {xhs_dir: data/xhs_travel_dataset}`. `.env.example`: `TRIPFLOW_XHS_DIR=` and `TRIPFLOW_ALLOW_MISSING_XHS=`.
- A missing dataset must not be silent any more:
  - `src/destinations.py` logs a warning naming the path and the degraded city count.
  - `src/api.py::_lifespan` raises `RuntimeError` before serving when `not xhs_available()`, unless `TRIPFLOW_ALLOW_MISSING_XHS=1`. The message names the path, the env var and the escape hatch.
  - `tests/conftest.py` sets `TRIPFLOW_ALLOW_MISSING_XHS=1` at the top, before it imports `src`, so a missing snapshot skips the tests that need it instead of failing the whole suite.
- Tests that need the real snapshot (`tests/test_dest_gate.py`, `tests/test_xhs_parser.py`) read the path from `xhs_dir()` and skip with a one-line reason when it is unavailable. With `TRIPFLOW_XHS_DIR` set they must pass with the same assertions as today.
- Tests: env var beats config; a relative config path resolves against the repo root from any cwd; `default_dataset_path()` follows the resolver; lifespan raises without the flag and starts with it.

## 2. Pure retrieval, no Chroma: `src/knowledge/search.py`

`search_guides(city, topic=None, *, top_k=5, dataset_dir=None)` returning a small result object (city, hits, `topic_matched`, `snapshot_date`, `markdown`, `rows`):

- The city goes through `src.destinations.resolve_dest`, the same normalization as the gate. An unresolvable city gives an empty result. Otherwise keep the docs whose `city` equals the resolved name and whose `is_usable_advice` is true.
- `topic`: case-insensitive substring match of the whole topic over title, tags and body. Rank by weighted hit count (title > tags > body), then likes, then `doc_id`. No hit anywhere → return all city notes with `topic_matched=False`; no topic → `topic_matched=None`, ordered by likes then `doc_id`. `top_k` is clamped to 1..10.
- A missing snapshot raises `FileNotFoundError`, never an empty result.
- Parse cache: process-local, keyed by (resolved path, size, mtime). `load_xhs_docs` itself stays as it is.
- `markdown`: the digest shown on the card and sent to the model. The host truncates model-facing content at 2000 chars (`TOOL_CONTENT_MAX_CHARS` in `src/plugin_host/outcome.py`), so the digest must fit within 2000 itself: a header (`## 成都 · 攻略笔记 5 篇（小红书采集快照 2026-11-01）`) plus, per note, title, `@author`, 赞 N, a snippet and the 原文 link. Budget the snippets so the total stays under the limit; cap each at 250 chars.
- `rows`: per note `title, author, likes, favorites, tags, snippet, body, url, published, doc_id` (full body included; it is card data, not model context).

## 3. Plugin package `plugins/builtin/guide-search/` (mirror `poi-search`)

- `mcp.json` with `mcpServers.guides` (stdio, `python3 ./server/server.py`).
- `.codebuddy-plugin/plugin.json` with `name: guide-search` and the `ai.workbuddy` extension (display name 攻略搜索, one connector `guides`); an icon under `ai.workbuddy/assets/` as the other packages have.
- `ai.TripFlow/plugin.json`: `mount: ["main", "research"]`, `dataClass: "real"`, `inProcess: {guides: "./server/server.py:mcp"}`, `servers: {guides: {timeoutS: 15}}`, tool `search_guides` with `renderer: "markdown"`, `summary: "text"`, `displayName: "攻略搜索"`. Do not set `idempotent` or `cache`: the host's cached-outcome notice says "价格可能已变化", which is wrong for a static snapshot.
- `server/server.py`: `MCPServer("guide-search")`, one tool `search_guides(city: str, topic: str | None = None, top_k: int = 5) -> dict` returning `{"markdown": …, "guides": rows, "city": …, "topic": …, "topic_matched": …, "snapshot_date": …, "source": "小红书采集快照"}`. No hits → `{"markdown": "", "guides": []}` so the host reports EMPTY. A missing snapshot propagates as a tool error, which the host turns into ERROR. The docstring is the model-facing description: what the tool is, what the parameters mean.
- `skills/guide-search/SKILL.md`: when to use (城市介绍、怎么玩、拍照/美食/避雷等攻略类问题), the parameters, answer with attribution (标题 + 作者) and do not reproduce a note in full, say the notes are a 2026-11-01 snapshot, empty result → say so and do not retry.
- `README.md` like `poi-search`'s.

The model sees the tool as `guide_search__search_guides`. No host change is needed for the renderer.

## 4. Tests

- `tests/test_knowledge_search.py`: a fixture CSV in `tmp_path` (three cities; one thin note; one note whose topic word is only in its tags; one with it only in the body). Cover: city filter and normalization (北京市 → 北京), unsupported city → empty, thin notes excluded, topic ranking and `topic_matched` true/false/None, `top_k` clamp, digest ≤ 2000 chars with title, author and link for every note, missing snapshot → `FileNotFoundError`. Against the real snapshot (skip when unavailable): 成都 returns its 5 usable notes, each with author and url.
- `tests/test_guide_search_plugin.py`: the registry loads with no errors; `guide_search__search_guides` is in `tools_for("main")` and `tools_for("research")` and not in `tools_for("transport")`; `PluginHost.call(..., mount="main")` on the real snapshot returns OK with a `markdown` artifact whose `data["markdown"]` is non-empty and `provenance["demo"]` is false; unknown city → EMPTY with no artifact; missing snapshot → ERROR (not EMPTY); `mount="transport"` → DENIED.
- Update the tests that enumerate built-ins or assert exact tool sets: `tests/test_agent_host.py` (`test_builtin_packages_validate_cleanly` takes one mount per package; the research set near line 370 is an exact equality) and `tests/test_step2_agent.py` (near line 123, exact research tool set).
- Run the whole suite and report. Nothing that was green before may go red when the snapshot is configured.

## 5. Docs

`docs/AGENT_CONTRACTS.md`: one row for the new knowledge entry point in the knowledge-layer table, and a sentence that `destinations.py` now reads the configured path.

## Constraints

- Interpreter: this worktree has no `.venv`. Run from the worktree root with the main checkout's interpreter: `/Users/xiaoxin/Developer/TripFlow/.venv/bin/python -m pytest …`. No new dependencies are needed (`pyyaml` and `python-dotenv` are declared); if one turns out to be, stop and report instead of installing.
- Real snapshot: `/Users/xiaoxin/Developer/TripFlow/data/xhs_travel_dataset`, read-only, passed through `TRIPFLOW_XHS_DIR`. Never copy, move, symlink or commit it; do not touch the images.
- The user edits this tree while you work. Re-read a file before editing it. Touch only the files this plan names, plus the tests that enumerate built-ins. Do not commit, stage, stash, reset, checkout or reformat anything. `config/models.yaml` is the user's and is read-only.
- No real model calls, no Tianyi or Ctrip calls. These tests need no database; if you run DB-backed tests, set `TRIPFLOW_MYSQL_DSN` to the test DSN first (pattern in `tests/test_auth_contract.py`) and never write to the dev database `tripflow`.
- Out of scope: a `guide-list` renderer or any frontend change; the planner's Chroma path beyond its default directory; images and OCR; anything under `src/agent/`; the interrupt/replan work.

## Acceptance (report evidence for each)

1. `tests/test_rag_store.py tests/test_xhs_parser.py tests/test_dest_gate.py tests/test_agent_host.py tests/test_step2_agent.py tests/test_plugin_defaults.py` plus the two new files, run twice: without `TRIPFLOW_XHS_DIR` (the 31 snapshot failures are now explicit skips with a reason) and with it (all green). Give counts for both, and the full-suite result with the snapshot set.
2. The tool's output for 成都: number of notes, digest length, first lines of the digest. And the host status for 东京 (supported city, no XHS notes), 火星 (unknown) and a missing snapshot.
3. The startup error text with the snapshot missing and no flag, and that it starts with `TRIPFLOW_ALLOW_MISSING_XHS=1`.
4. Files changed, and anything left open or done differently from this plan.

## Deliverable

Code in place, uncommitted. Report in your `worker_done`.
