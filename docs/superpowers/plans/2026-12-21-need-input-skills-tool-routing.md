# 缺参即 NEED_INPUT、Skill 渐进披露、工具 Top-K 路由、决策卡片改版

> For: Codex. Author: Claude (plan). Date: 2026-12-21.

本文件是实现方案，共 5 部分，按 1→2→3→4→5 的顺序做，每部分单独可验收。

用户提了 6 项需求。第 6 项（用户自定义远程插件在远端改动后如何保鲜）只需要方案，不在本次实现范围，见 `docs/superpowers/plans/2026-12-21-remote-plugin-drift.md`。

## 通用约束

- 只在当前 worktree `/Users/xiaoxin/orca/workspaces/TripFlow/trout`（分支 `xx-Jiangwen/feat-chat-polish-4`，起点 `d974c15`）工作。不要碰主检出 `/Users/xiaoxin/Developer/TripFlow` 和其他 worktree。共享的 stash 栈不要动，不要用裸 `git stash`。
- 不提交、不暂存、不推送。改完留在工作区等复审。之后如果被要求提交，提交信息和 PR 正文不能带任何署名行。
- 不改 `config/models.yaml`、`.env`；不打印密钥。不要启动、停止或重启共享服务（9200 的 ES、8000 的后端、5173 的前端、MySQL、Redis）。本机现在没有 ES 在跑，ES 相关代码只能用假客户端测。
- 后端测试在 worktree 根目录跑：`/Users/xiaoxin/Developer/TripFlow/.venv/bin/python -m pytest`。已验证它 import 的是当前 worktree 的 `src`。
- 前端：Node 在 `~/.local/node/bin`，先 `export PATH="$HOME/.local/node/bin:$PATH"`，再在 `frontend/` 里跑 `npm test` 和 `npx vue-tsc --noEmit && npx vite build`。
- 本 worktree 没有 `.env`，没有真实模型可调。不要求真实模型验证，单元测试和脚本化验证即可。
- 不要顺手重构无关代码，不改与本次无关的提示词措辞。

## 第 1 部分：去掉每轮 token 上限

### 现状

`src/agent/loop.py` 里 `AgentConfig.max_tokens_per_turn` 默认 40000。`run` 在每一步前估算「已用 + 下一次调用」是否超过上限，超过就强制一次不带工具的最终回答，结束原因是 `token_budget`。`config/agents.yaml` 里三个 Agent 都已写成 0，但机制、默认值、trace outcome、前端提示都还在。

### 改法

彻底删除，不是改成 0：

1. `src/agent/loop.py`
   - 删掉 `AgentConfig.max_tokens_per_turn` 字段。
   - `run` 里删掉 `local_token_estimate`、`token_forced` 整段判断、`prompt_estimate` / `provider_total` / `local_token_estimate +=`；`final_forced = step >= cfg.max_steps`；结束原因只留 `max_steps`。
   - `_llm_step` 里 `out["prompt_estimate"]` 和 `out["total_tokens"]` 随之无人使用，一并删掉。
   - `TurnTrace.tokens_used()`（`src/agent/trace.py`）如果全仓（含 tests、scripts、evals）没有别的引用，一并删掉。
2. `src/agent/trace.py`：`set_outcome` 的允许集合和 `set_outcome_from_reason` 的映射里删掉 `token_budget`。
3. `config/agents.yaml`：删掉三行 `max_tokens_per_turn: 0`。
4. `frontend/src/stores/chat.ts`：`done` 分支里删掉 `token_budget` 和它的提示文案。`frontend/src/stores/chat.test.ts` 删掉对应断言。
5. `tests/test_token_governance.py`：删掉 `_UsageLLM`、`_CapHost`、`token_api_db` 夹具、`test_cap_forces_tool_free_final_answer_and_one_trace_row`，以及因此不再使用的 import。

一轮仍然由 `max_steps` 和 `turn_deadline_s` 兜底，这两条不动。`docs/superpowers/plans/2026-12-14-token-governance.md` 是历史文档，不改。

### 验收

- `grep -rn "token_budget\|max_tokens_per_turn" src config frontend/src tests evals scripts` 没有结果。
- 后端全量测试通过；`max_steps` 相关测试仍然通过；`trace.set_outcome("token_budget")` 抛 `ValueError`。

## 第 2 部分：缺必填参数提升为一等 NEED_INPUT

### 现状

`src/plugin_host/runtime.py` 的 `_validate_args` 把所有 schema 违规都变成 `ERROR(bad_arguments)`，模型可以在同一轮里换着残缺参数重试，靠 `max_steps` 兜底。缺必填参数是只有用户能补的事，应该由宿主暂停本轮并询问用户。

### 改法

**`src/plugin_host/runtime.py`**

1. 新增 `missing_required(schema, args) -> list[str]`：schema 的 `required` 里，参数中缺失、值为 `None`、或值为只含空白字符的字符串的键，按 `required` 原顺序返回。schema 或 args 不是 dict 时返回 `[]`。
2. 新增 `_need_input_outcome(entry, missing, duration_ms) -> ToolOutcome`：
   - 每个缺失字段的展示名：取该字段 `properties[name].description` 的第一段（按 `，；。,;` 切第一段，去首尾空白，超过 24 字截断加 `…`）；没有 description 就用字段名本身。
   - `question = f"「{entry.display_name}」还需要补充：{'、'.join(labels)}。"`
   - `options`：第一个缺失字段的 `enum` 里是 str/int/float 的值，转字符串、去重、最多 6 个；没有 enum 就是 `[]`。
   - `field`：第一个缺失字段名。
   - 结果用 `failure(ToolStatus.DENIED, question, code="need_input", duration_ms=...)`，再设 `extra["need_input"] = {"question", "options", "field"}`。
3. `PluginHost.call`：在 `call_args` 算好（宿主隐藏参数已弹出）之后、`confirm` 闸门和 `_validate_args` **之前**检查 `missing_required`，命中就返回上面的 outcome。此时不调用任何 server。理由：参数不全的写操作让用户确认没有意义。
4. 新增 `PluginHost.missing_required_args(name, args, *, mount) -> list[str]`：工具不存在或不在该 mount 时返回 `[]`。
5. 其他 schema 违规（类型不对、多余约束等）仍然是 `ERROR(bad_arguments)`，模型可以自己修正后重试。
6. 更新模块 docstring 里的检查顺序。

**`src/agent/loop.py`**

1. 新增 `AgentRunner._lacks_required_args(name, arguments) -> bool`：用 `getattr(self.host, "missing_required_args", None)`，宿主没有这个方法、参数不是合法 JSON、或检查抛异常时都返回 `False`。它只用来决定要不要显示这一步，宿主执行时还会再查一遍。
2. `run_tool_calls` 里，对 `_lacks_required_args` 为真的调用**不**发 `tool_call` 事件。recorder 的行和 `tool_result` 照常产生，宿主执行到它时暂停本轮。
3. `_run_llm_delegate` 必须把子 Agent 的暂停传上来：子 runner 被宿主暂停时会 yield 一个 `ev.NEED_INPUT`。现在这段事件被原样塞进 `emitted`，而子 runner 的 `recorder.full_text` 是空的，`parse_report("")` 得到 PARTIAL，父 Agent 会继续跑。改成：捕获子 runner 的 `ev.NEED_INPUT`，**不**放进 `emitted`，用它构造 `SubAgentReport(status="NEED_INPUT", summary=question, need_input={question, options, field})` 再走 `_delegate_outcome`。这样父 Agent 在这一批工具调用结束后暂停，并且整轮只发一次 `need_input`。

`run_tool_calls` 末尾已有「outcome 带 `need_input` 就 `immediate` 并结束本轮」的逻辑，不用改。`transport_missing_input` 那道前置守卫也不动。

### 测试

`tests/test_agent_host.py`：

- 改 `test_runtime_status_mapping`：`real__flights` 传 `{}` 现在是 `DENIED` / `error_code == "need_input"`，`extra["need_input"] == {"question": "「测试插件 · flights」还需要补充：dest。", "options": [], "field": "dest"}`，content 里有「不要重试」。传 `{"dest": 3}` 仍是 `bad_arguments`。（这个 question 串我已经实际跑出来核对过。）
- 新增：空串 `{"dest": "  "}`、`{"dest": None}` 也是 need_input。
- 新增：必填字段带 `enum` 和 description 时，options 和展示名正确。
- 新增：`confirm: true` 的工具缺必填参数时先问参数，不出 `confirm_required`，并且 server 没被调用（用 `call_fn` 计数）。
- 新增：`missing_required_args` 对内置工具名、不存在的工具、不在 mount 的工具返回 `[]`。
- 新增（子 Agent 路径）：主 Agent 委派 research，子 Agent 调 `side__flights` 传 `{}`。断言：事件里恰好一个 `need_input`；最后一个事件是 `("done", {"reason": "need_input"})`；子 LLM 只被调用一次；没有 `side__flights` 的 `tool_call` 事件；delegate 的 tool 行状态是 `DENIED`，content 里有 `NEED_INPUT`。
- 新增（主 Agent 直接调插件工具）：同样的断言，走主 mount。
- 新增：类型错误仍可由模型修正后重试成功。

`tests/test_agent_api.py`：参照 `test_need_input_is_persisted_and_next_message_resumes`，加一个插件缺参导致暂停的用例，断言 `pending_need_input` 落库、下一条消息能继续。

### 验收

- 缺参时：server 调用次数为 0；本轮以 `need_input` 结束；前端收到一张 need_input 卡片。
- 其它 schema 违规行为不变。

## 第 3 部分：Skill 渐进披露

### 现状

`build_system_prompt` 把每个已挂载插件的 SKILL.md 正文全部拼进 system prompt（`registry.skills_for` 返回 `(插件显示名, description, body)`）。插件多了以后 system prompt 线性膨胀。

### 改法

**常驻目录只放 name + description，正文按需加载。**

1. `src/plugin_host/manifest.py`
   - `Skill` 增加 `root: Path | None = None` 和 `resources: tuple[str, ...] = ()`。
   - `_load_skills` 填 `root=folder`；`resources` 是技能目录下除 `SKILL.md` 外的文件：递归、相对 POSIX 路径排序、只收常规文件、扩展名限 `.md .txt .json .yaml .yml .csv .py .sh .sql`、跳过任意一段以 `.` 开头的路径、单文件不超过 256 KB、最多 50 个。读不了的文件跳过，不让 manifest 失败。

2. `src/plugin_host/registry.py`
   - 新增 `SkillEntry(plugin, plugin_display_name, name, description, body, root, resources)`。
   - `PluginRegistry.skills_for(mount)` 和 `PluginHost.skills_for_async(mount, user_id)`（`src/plugin_host/runtime.py`）都改为返回 `list[SkillEntry]`，鉴权过滤逻辑不变。

3. `src/agent/loop.py` 的 `build_system_prompt(skills, delegated=None, preloaded=())`
   - 目录区每个技能一行：`- {name}（{plugin_display_name}）：{description}`，description 压成单行、截到 300 字。
   - 目录区末尾固定一句：需要完整说明时调用 `load_skill(name)`；说明里引用的模板、脚本、参考文档用 `load_skill(name, resource)` 读取。
   - 只有 `preloaded` 里的技能才在下面带正文，格式 `## {name}（{plugin_display_name}）\n{body}`。
   - 段落仍以 `src/agent/transcript.py` 的 `SKILLS_MARKER`（`"\n\n已安装的能力说明："`）开头，token 归因不变。

4. 新增内置工具 `load_skill`
   - schema 放 `src/agent/builtin_tools.py`：`name`（必填字符串）、`resource`（可选字符串）。
   - `_execute` 里处理，只在当前 mount 有技能时才暴露这个工具；它是内置工具，不参与第 4 部分的路由。
   - 行为：
     - 技能名不存在：`ERROR`，`code="not_found"`，消息里列出可用技能名。
     - 带 `resource`：必须精确命中 `entry.resources` 之一，然后读 `entry.root / resource` 的文本；不命中是 `ERROR` / `not_found`，消息里列出可用资源路径。`../` 之类的路径因为不在白名单里自然被拒。
     - 不带 `resource`：返回正文；该技能有资源时在末尾追加一行，列出资源路径。
     - 正文和资源都截到 12000 字（`AgentConfig` 加 `skill_body_max_chars: int = 12000`）。
     - 同一轮内同一个 `(name, resource)` 只读一次：第二次返回 `OK`，内容是「本轮已读取过，请直接依据已有内容」，状态是 `OK` 不是错误。计数放 `_TurnCallState`（主 Agent 和子 Agent 共享）。
     - content 以 `[SKILL] {name}（{plugin_display_name}）完整说明：` 开头。

5. 宿主按本轮意图预载（技能跟着工具走）
   - `AgentRunner.run` 开头：先做第 4 部分的工具选择，再算出要预载的技能，然后把技能段落追加到第一条 system message（如果里面已有 `SKILLS_MARKER` 段落就替换掉）。
   - `src/agent/router.py` 改成 `build_system_prompt([], delegated)`，`_run_llm_delegate` 改成 `build_system_prompt([])`，技能段落统一由 runner 注入。
   - 预载规则（确定性，不调模型）：
     - 技能所属插件在本轮选中的工具里至少有一个：候选，按该插件工具在相关性排名里最靠前的位置排序。
     - 插件在该 mount 上没有工具：用技能自身文本（name + description + 插件显示名）和本轮查询做词法匹配，有命中才是候选，按匹配分排序。
     - 候选按上面的顺序取前 `skill_top_k` 个（见第 4 部分配置，默认 2）。
   - 路由关闭时不做预载，全部只留目录。

### 测试

- 目录里没有正文；`preloaded` 命中时才有正文。
- 更新 `tests/test_token_governance.py::test_skill_body_is_attributed_separately_from_system_prompt`：预载正文的 token 仍归到 `skills`。
- `load_skill`：首次返回正文、二次返回短提示、未知技能名、读取资源、未知资源、`../` 被拒、没有技能的 mount 不暴露这个工具。
- 预载：子 Agent 的 system prompt 里，插件有被选中工具的技能带正文；插件工具全被路由掉的技能只有目录行。
- 端到端：同一 mount 两个插件，目录两行，只有一个带正文。

### 验收

- 任何 mount 的 system prompt 里都不会出现未预载技能的正文。
- 模型仍能通过 `load_skill` 拿到任何技能的正文和资源。

## 第 4 部分：插件工具按本轮意图选 Top-K

### 现状

`_tools_for` 把该 mount 上所有插件工具的 schema 都给模型；`fit_prompt_to_budget` 只在超预算时才丢工具。用户自定义插件可以挂到 main / transport / research，装多了以后每轮都全量塞。

### 改法

新增 `src/plugin_host/tool_router.py`：

1. `RoutingConfig`（从 `config/config.yaml` 的 `tools.routing` 读，环境变量可覆盖）：
   - `enabled: bool = True`；`TRIPFLOW_TOOL_ROUTING=0|off` 关闭。
   - `top_k: int = 8`；`TRIPFLOW_TOOL_TOP_K` 覆盖。
   - `skill_top_k: int = 2`。
   - `vector: bool = True`；`TRIPFLOW_TOOL_ROUTING_VECTOR=0` 关闭向量通道。
   - `index: str = "tool_catalog"`，实际索引名加 `memory.es_index_prefix` 前缀（和 `src/memory/search.py::index_names()` 同一来源）。
   - `timeout_s: float = 2.0`、`cooldown_s: float = 60.0`、`query_max_chars: int = 600`。

2. 词法检索（始终可用，无外部依赖）：
   - `tokenize(text)`：中文按连续汉字切二元组（单个汉字就是它自己），英文数字按 `[a-z0-9]+` 小写切词。
   - `bm25_rank(query, docs: Mapping[str, str]) -> list[(name, score)]`：k1=1.2，b=0.75，按 `(-score, name)` 排序。
   - `rrf_fuse(rankings: list[list[str]], k=60) -> list[str]`。
   - `tool_text(entry)`：display_name、description、plugin 名、input_schema 的属性名和属性 description 拼成一段。

3. ES 向量目录 `ElasticToolCatalog`（可用时才有）：
   - mapping 照 `src/memory/search.py::mapping_for` 的写法：`zh_analyzer` 自定义分析器优先 IK，建索引失败退回 `cjk`；`dynamic: strict`；字段 `scope` / `mount` / `kind` / `name` / `plugin` / `hash` 为 keyword，`display_name` / `text` 为 text，`embedding` 为 `dense_vector`（维度取 `embedding_config()["dimensions"]`，cosine，`index: true`）。
   - 文档 `_id = f"{scope}|{kind}|{name}"`。scope：内置插件是 `global`，用户插件是 `f"user:{user_id}"`。
   - `sync(scope, docs)`：先按 `id:hash` 算指纹，和进程内上次同步的指纹一样就整段跳过；否则 `indices.exists` → 不存在就建；`mget` 现有文档，只对 hash 变了、或能算向量但旧文档没有向量的文档重新 `index`（用 `embed_with_trace` 分批嵌入，每批不超过 10；嵌入失败就先不带向量写入）；然后 `indices.refresh`；最后 `delete_by_query` 删掉该 scope 里已不存在的文档。
   - `search(scopes, mount, query, k) -> list[str]`：用 `get_embedding_provider()` 嵌入查询；没有 provider 或嵌入失败抛 `CatalogUnavailable`；`es.search(index=..., knn={field, query_vector, k, num_candidates: max(2k, 50), filter: bool filter[term mount, terms scope]}, size=k)`，按命中顺序返回 name。整段包在 `asyncio.wait_for(..., timeout_s)` 里，任何异常都转成 `CatalogUnavailable`。客户端懒创建 `AsyncElasticsearch(os.getenv("ES_URL", "http://localhost:9200"), request_timeout=timeout_s)`；外部传进来的客户端不归它关。

4. `ToolRouter.select(entries, *, mount, user_id, query, pinned=(), registry=None) -> ToolSelection`：
   - 未启用、查询为空、或 `len(entries) <= top_k`：全部返回，排名就是注册表顺序。
   - 否则：词法排名一定有；向量通道在 `vector` 开启、有 catalog、不在冷却期时尝试，失败（`CatalogUnavailable` 或任何异常）就只用词法，并进入 `cooldown_s` 冷却，每次状态变化只记一条 warning。
   - 同步范围：给了 `registry` 就用它全部 entries 里的内置 / 用户工具分别同步两个 scope；没给就只同步传入的 entries。
   - `ranked = rrf_fuse([词法, 向量])`；选中 = `pinned ∩ names` ∪ `ranked[:top_k]`。
   - 返回 `ToolSelection(entries=按注册表顺序的选中项, ranked=全部名字按相关性, selected=选中的名字)`。
   - 任何异常都不能往外抛，最坏情况是返回全部 entries。

5. `AgentRunner` 接入：
   - 构造函数加 `tool_router: Any = None`；为 `None` 时懒取进程级默认 router（按配置）。子 runner 继承。
   - `run` 里：查询文本 = `context["routing_query"]` → `context["rewritten"]` → `context["user_text"]` → 最后一条 user message，按 `query_max_chars` 截断；`pinned` = `messages` 里所有 `tool_calls[].function.name`。
   - 只路由插件工具；`artifact_get`、`history_search`、`memory_propose`、`load_skill`、delegate 照旧全给。
   - `_run_llm_delegate` 给子 runner 传 `context={**context, "routing_query": task + given_context 文本}`，让子 Agent 按委派任务选工具，而不是按用户原话。
   - 每个被路由的 runner 记一条 trace：`trace.record_tool("tool_router", "OK"|"SKIPPED"|"ERROR", 耗时ms, agent_name)`。

6. `config/config.yaml` 加：
   ```yaml
   tools:
     routing:
       enabled: true
       top_k: 8
       skill_top_k: 2
       vector: true
       index: tool_catalog
   ```

7. 如果有 `tests/conftest.py`，在里面 `os.environ.setdefault("TRIPFLOW_TOOL_ROUTING_VECTOR", "0")`，让测试套件不碰 ES。

### 测试

新增 `tests/test_tool_router.py`：

- `tokenize` / `bm25_rank` 基本行为；并写一个用例说明「飞机」和「机票」词法不匹配（这是要有向量通道的原因）。
- 工具数不超过 K 时全部返回，且不碰 catalog。
- 超过 K 时，航班查询保留航班工具、丢掉酒店和天气。
- pinned 的工具零分也保留。
- 查询为空时全部返回。
- catalog 不可用时只用词法，只有一条 warning，冷却期内不再调用 catalog。
- 假 ES + 假 embedding provider：sync 建索引（断言 `dense_vector` 和 `dynamic: strict`）、写文档；search 发出的请求带 `knn` 和 mount / scope 过滤；描述变更会重新索引；工具被移除会从索引删掉；另一个用户的 scope 查不到。
- catalog 抛意外异常时返回全部工具。
- `AgentRunner`：真实内置注册表的 transport mount（11 个工具），查询「东京有什么航班」时 `flight_hotel_mock__search_flights` 在暴露的工具里，schema 数不超过 K；现有 `test_e2e_flights_and_pois_with_builtin_plugins` 仍然通过。

### 验收

- ES 不可用、embedding 没配、router 抛异常时，行为和现在完全一致（全部工具），且每轮不多出超过 2 秒的等待。
- 超过 K 个工具时，模型只看到 K 个（或 K + pinned）插件工具 schema。
- 追踪里能看到 `tool_router` 的 span。

## 第 5 部分：需要用户决策的弹窗改版

参考图在 `/private/tmp/claude-501/-Users-xiaoxin-orca-workspaces-TripFlow-trout/6f7ae66a-3bf4-450f-97f0-8edb3730bfcd/images/2.png`，实现前先打开看。画面要点：

- 深色圆角卡片。顶栏：左边一个问号圆圈图标 + 问题文字，右边一个 `×`；顶栏下面一条分隔线。
- 选项是带编号的整行卡片：左边是数字徽标（选中后变成对勾方框），右边第一行是加粗标题，标题后面可以跟一个绿色胶囊标签，第二行是灰色说明文字。选中的那一行边框更亮。
- 选项下面是带对话气泡图标的输入行，占位文字是「Type your answer」。
- 右下角一个白色胶囊按钮「Submit ↵」。

### 改法

1. 新增 `frontend/src/components/chat/DecisionCard.vue`，`MessageList.vue` 里 `need_input` 和 `confirm` 两种卡片都换成它（`auth`、`undo` 不动）。

2. 组件接口：
   - props：`question`、`options: { value: string; label: string; description?: string }[]`、`recommendedIndex`（默认 0，传 -1 表示没有推荐）、`freeText`（默认 true）、`placeholder`（默认「输入你的回答」）、`detail?: string`、`submitLabel`（默认「提交」）。
   - emits：`answer(value: string)`、`dismiss`。

3. 交互：
   - 初始选中推荐项。点选项只选中，不提交。
   - 输入框里一旦有字就清掉选中；清空输入框后恢复选中推荐项。
   - 「提交」在有选中项或输入框有内容时可用；输入框里按 Enter 提交；输入框为空时按数字键 1–9 选中对应选项。
   - 提交值：输入框有内容就用输入框内容（trim），否则用选中项的 `value`。发一次之后组件自己禁用，防重复提交。
   - `×` 发 `dismiss`。
   - 无障碍：选项容器 `role="radiogroup"`，选项 `role="radio"` 带 `aria-checked`；`×` 和提交按钮有 `aria-label`。

4. 样式只用 `frontend/src/styles/tokens.css` 里的主题变量，亮暗两套都要成立（暗色下应该接近参考图）：
   - 图标用 `@lucide/vue` 的 `CircleQuestionMark`、`X`、`Check`、`MessageSquare`、`CornerDownLeft`（已确认这五个在 1.79.0 里存在）。
   - 推荐标签文案「推荐」，绿色胶囊（`--app-brand` 底、`--app-text-inverse` 字）。
   - 选中行边框用 `--app-border-solid` 或更亮一档，背景略亮。
   - 提交按钮：`--app-bg-strong` 底、`--app-text-inverse` 字、胶囊圆角，高 32px。

5. `MessageList.vue` 的映射：
   - `need_input`：`options` 每项的 `value` 是原始选项字符串；`label` / `description` 按第一个全角竖线 `｜` 拆开，没有竖线就只有 `label`。**提交时必须发完整的原始字符串**，因为后端 resolver 用「选项字符串是否是用户消息的子串」来判断这是不是回答。
   - `confirm`：question 是「需要你确认」，`detail` 是「执行 {plugin} · {tool}」加参数（沿用现在 `<pre>` 的内容），选项是 `[{value: 'deny', label: '取消'}, {value: 'approve', label: '确认执行'}]`，`recommendedIndex: -1`，`freeText: false`。`answer` 转成 `emit('confirm', value === 'approve')`。
   - `need_input` 的 `×` → `emit('dismissNeedInput')`；`confirm` 的 `×` 等同「取消」。
   - 旧样式 `.interaction-card` / `.option-row` / `.free-answer` 和 `showExpiry` / `fieldLabel` 如果没人用了就删掉。

6. `frontend/src/App.vue`：
   - `answerNeedInput` 不变。
   - 新增 `dismissNeedInput()`：正在生成时直接返回；把 feed 里的 `need_input` 卡片去掉；然后 best-effort 调 `DELETE /api/agent/conversations/{id}/pending-need-input`，失败不提示。

7. 后端加关闭入口（`src/agent/router.py`，参照同文件里 `GET /conversations/{conversation_id}` 的依赖声明）：
   - `DELETE /api/agent/conversations/{conversation_id}/pending-need-input` → `{"cleared": bool}`。
   - `src/agent/store.py` 新增 `dismiss_pending_need_input(user_id, conversation_id) -> bool`：一个事务里 `SELECT pending_need_input ... FOR UPDATE`，没有就返回 `False`；有就置 `NULL` 并返回 `True`。这是轮次之外的用户动作，**不要**走 `_fence`（`_fence` 没有轮次会抛 `TurnFenced`）。记忆问题（`kind == "memory"`）存在同一列，一样清掉。不要动 `pending_confirm`。

### 测试

- 新增 `frontend/src/components/decisionCard.test.ts`（照 `messageGrouping.test.ts` 的挂载方式）：
  - 三个带 `｜` 说明的选项：渲染三个 `role="radio"`；第一个默认选中并带「推荐」；说明文字可见。
  - 点第二个再点提交 → `onNeedInput` 收到第二个选项的**完整**字符串。
  - 输入文字后提交 → 收到输入的文字；输入框里按 Enter 提交。
  - 输入框为空时按 `2` 选中第二项。
  - 点 `×` → `onDismissNeedInput` 被调用。
  - `confirm` 卡片：两个选项、没有输入行、没有「推荐」；选「确认执行」后提交 → `onConfirm(true)`。
- 后端：store 和 API 各一个用例（清掉成功、空的时候返回 `False`、不动 `pending_confirm`、别人的会话 404）。

### 验收

- 暗色主题下卡片结构和参考图一致：顶栏（图标 + 问题 + `×`）、编号选项（选中变对勾）、推荐标签、输入行、右下角提交按钮。
- 亮色主题下不出现看不清的文字或硬编码深色。
- 选项点一下不会立刻发送，提交发送一次。
- 关掉卡片后刷新会话，卡片不会重新出现。

## 总验收（逐条给证据）

1. 后端全量测试的通过数和跳过数（`pytest -q` 的末行）。
2. 前端 `npm test` 的文件数和用例数；`npx vue-tsc --noEmit && npx vite build` 通过。
3. `git diff --check` 无输出。
4. 每部分对应的测试名清单。
5. 改动文件清单，以及没做完或有疑问的地方。

## 交付

代码留在工作区，不提交。在回复里按上面的总验收逐条报告。
