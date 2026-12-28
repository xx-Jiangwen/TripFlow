# TripFlow Agent 契约与基线

> **用途**：记录每个 Agent 的职责、输入输出、失败策略与路由行为，以及当前系统在固定场景集上的量化基线。
>
> **依据**：`docs/roadmaps/TripFlow_Agentic_Travel_Planning_Roadmap.md` Agent 0-6 工作项。
>
> **最近更新**：2026-12-24（宿主轻量 planner 接管单城与多城逐城规划，移除旧 LangGraph/agents/向量库链路；多城市路线与酒店契约不变）
>
> **建立日期**：2026-11-03
>
> **历史说明**：§2–§6 保留的是旧 LangGraph 规划链和已删除离线场景集的历史
> 记录，不再是可运行契约。当前行程规划契约见 §7.13；§7.1–§7.10 的对话、轮次、
> 观测、多城路线与酒店契约继续有效。

> **2026-12-11 插件默认值**：默认真实机酒插件为天翼出行（`tianyi-travel`）；携程问道（`ctrip-wendao`）保留，但默认关闭，并按用户账户记录显式启用状态。

---

## 1. 运行环境前提

项目要求 Python ≥3.12（代码使用 `str | None` 语法）；完整环境引导以 `README.md`
的「快速开始」为准，依赖声明在 `pyproject.toml`。最小安装命令：

```bash
export PATH="$HOME/.local/bin:$PATH"  # 仅在 uv 安装于 ~/.local/bin 且不在 PATH 时需要
uv venv --python 3.12
uv pip install -e ".[dev]"
```

`.venv/` 已加入 `.gitignore`。**在没有这套环境前，项目测试与评估均无法运行**——这是之前"基线数字缺失"的直接原因。

---

## 2. 历史：旧 LangGraph 流程（已移除）

`src/orchestrator.py` 构建的图：意图与阶段路由后进入**按阶段裁剪的并行检索**。

```text
memory → query_rewrite → intent → param_extract → travel_state
                                                        │  ← Phase 1：阶段识别
                              ┌──────────────┬──────────┼──────────┐
                              ▼              ▼          ▼          ▼
                          chitchat       cancel   incomplete   proceed
                           __end__       __end__     parse       │
                                                       │           │
                                                       └─────┬─────┘
                                                             ▼
                                                        retrieve     ← Agent 2 fan-out
                                                             │（按阶段选分支）
                        ┌────────────────┬───────────────────┼──────────────┐
                        ▼                ▼                   ▼              ▼
                  search_flights   search_hotels   search_attractions     rag
                        └────────────────┴───────────────────┴──────────────┘
                                              ▼
                                         aggregate   ← Agent 2 fan-in
                                              │
                                            plan
                                              │
                                          validate   ← Phase 4
                                              │
                                ┌─────────────┴─────────────┐
                                ▼                           ▼
                             revise ──► validate          __end__
                          （轮数 < 上限）           （通过 / 达上限）
```

关键事实：

- **检索按阶段裁剪**（Agent 2 已接入）：`retrieve` 锚点经单条条件边 fan-out 到本阶段的任务集；未激活的分支**不参与 fan-in 等待**。已预订且已识别出锁定项的机酒分支被跳过。
- **`parse` 是降级节点**，仅在 `param_extract` 判定参数不完整时进入，之后同样汇入 `retrieve`。两条解析路径共用同一套并行检索。
- **阶段由 `travel_state` 节点识别**（Phase 1 已接入）：规则匹配 + 历史锁定项，判定结果写入 `stage` 与 `stage_reason`。
- **`cancel` 是独立路由**（Phase 1 已接入）：取消意图优先于参数完整度判断，避免"算了不去了"仍去规划。
- **取消判据看"否定对象"，不看句式**（新路线 M0 修正）：`不去东京了` 否定**目的地**（＝改口），`不去了` 否定**旅行本身**（＝取消）。两者字面几乎相同，差别只在动词与"了"之间有没有宾语。旧模式把宾语槽写成 `.{0,2}`（任意两字），把最常见的改口句式读成了放弃旅行——实测"不去东京了，改去大阪"整轮输入被静默丢弃。**取舍依据是误判代价不对称**：改口被误判为取消，用户整轮输入静默丢失且无从察觉；取消被误判为改口，最多多问一句。故**宁可漏判取消**。
- **`validate ⇄ revise` 是有限闭环**（Phase 4 已验收）：`route_after_validate` 决定 `revise` 或 `done`。`revise → validate` 回边形成循环，由 `revision_round` 与 `MAX_REVISION_ROUNDS`（默认 2）终止。
- **修订只喂具体问题**：`revise_node` 传入当前草稿 JSON + 被违反的 issue 列表，指令明确"只修改与上述问题相关的部分"——重做整份行程会让已正确的部分被改坏。

### 2.1 两个必须知道的 LangGraph 陷阱

这两条都不是风格问题，踩中后**图结构完全合法、不报错，只有行为悄悄变错**。均已由测试固化。

1. **无条件边会让条件边失效**。同一节点只要存在一条无条件出边，`add_conditional_edges` 的分支判断就被忽略（条件边在 `_get_outgoing_edges` 中被排除）。曾差点给 `travel_state` 加无条件边指向新锚点——结果 chitchat/cancel 也会继续跑完检索与规划。**断言**：`test_retrieve_anchor_reached_only_via_conditional_edges` 要求 `travel_state` 的出边全部为条件边。
2. **多条入边取并集，会导致来源节点重复执行**。LangGraph 先对入边取并集，再把"有数据到达的节点"入队。两个 fan-out 路由器都返回全集时，`aggregate` 只跑一次但**分支执行两次**——结果正确、成本翻倍，极难察觉。**因此 fan-out 用单条条件边返回分支列表**；同一节点也不允许多条无名条件边（`Branch with name None already exists`）。**断言**：`test_each_branch_executes_exactly_once`。

### 2.2 检索阶段墙钟的口径

`retrieval_wall_s` = 最早分支**开始执行** → 最晚分支**结束（含排队）**。只统计真正执行过的分支：`skipped` 没有窗口，不得计入。

- 计时在**进入并发闸门之后**才开始：把排队等待算进执行窗口，会让被限流的分支**看起来在重叠执行**，并行性与限流两个度量同时得到相反结论。
- 墙钟包含 `wait_s`，执行窗口不含。因此"流水线式的排队→执行→排队→执行"会被正确反映为串行。
- **窗口在释放闸门之前采样**：`elapsed`/`ended_at` 若在 `async with` 之后才取，测到的是"执行 + 交接给下一分支"的时间。串行时相邻窗口会首尾相接到舍入精度内（实测两段仅差 0.1ms），重叠判定随两个数字的相对大小随机翻转，限流测试约 **1/3 概率误报**；同时串行墙钟虚高 75%，把加速比吹到 7.02×（超出四分支 4× 的物理上限）。**窗口由 `[started_at, ended_at]` 显式记录，不由 `elapsed + wait` 反推**——反推把排队与执行混在一个算式里，语义变动无人察觉。
- 并行性的判据是**执行窗口是否重叠**（`retrieval_overlap`），不是总耗时变短——分支很快时串行与并行的总耗时可能相近。判据取重叠量的**符号**（`windows_overlap`）：串行必留正间隙（交接耗时 0.1–0.4ms，重叠量为负），并发则为正。
  - 曾写成"重叠量 >1ms"的**绝对**门槛，它与分支时长绑死了：重叠量的上限就是**较短分支的时长**，所以任何短于 1ms 的分支即使被完全包在另一分支窗口内，也永远判不出重叠。真实 fixture 的景点分支只有 0.2ms，于是四个场景的并行证据全部被误报为"未重叠"（`retrieval_overlap_rate` 从 4/4 掉到 1/4，且只有最慢分支的场景偶尔过关），而报告只是安静地少印一行。
  - 符号判据不是"恰好能分开"，而是由**程序顺序**保证：分支 B 必须先在闸门内取到 `t0` 才开始执行，而 A 的 `ended_at` 已在释放闸门**之前**采完，故串行时恒有 `A.ended_at ≤ B.started_at`；`perf_counter` 与 `round` 单调，舍入不会把不等式翻向正侧。

### 2.3 并行收益的量化

默认 fixture 的分支都太快（<0.4s），**单看基线看不出并行收益**。`evals/bench_parallel.py` 注入 0.5s/分支的受控延迟做对照：

```text
并行(上限4): 阶段墙钟=0.50s  重叠=True
串行(上限1): 阶段墙钟=2.02s  重叠=False
加速比 4.01×（四分支理论上限 4×）
```

> 2026-11-04 更正：此前记录为串行 3.51s / 加速比 7.02×，是窗口采样时机错误导致的虚高。**越过理论上限的收益数字应先当作测量缺陷排查。**

`.venv/bin/python -I evals/bench_parallel.py --check` 带断言，可作 CI 门槛：并行不重叠、串行反而重叠、或加速比低于 2.5× 都会失败。

---

## 3. 历史：旧 Agent/节点契约（已移除）

| Agent | 文件 | 输入 | 输出 | 失败策略 |
|---|---|---|---|---|
| `memory_node`（已移除） | — | — | — | 2026-12-09 起旧 LangGraph 不再挂接记忆节点；新链路的长期记忆由 `src/agent/router.py` + `src/memory/store.py` 提供 |
| `query_rewrite` | `agents/query_rewrite.py` | `raw_query`, `context` | `RewriteResult{is_related,query,origin}` | 非 JSON → 原样返回 `origin="original"`；无 history 时直接跳过 LLM |
| `intent_agent` | `agents/intent_agent.py` | `rewritten_query` | `IntentResult{intent,reply}` | 非 JSON → 视为 `CHITCHAT` |
| `param_extract` | `agents/param_extract.py` | `rewritten_query`, `accumulated_params` | `ParamResult{params,complete,reply,extract_error}` | 全部失败路径 **fail-closed**：`complete=False` + `extract_error` |
| `parse_agent`（降级） | `agents/parse_agent.py` | `raw_query`, `context` | `ParsedConstraint` | 非白名单城市 / 非 JSON → **抛异常** |
| `search_flights` | `agents/search_agent.py` | mcp, `parsed` | `list[dict]` | 异常 → 节点捕获，写 `errors` + `retrieval_reports` |
| `search_hotels` | `agents/search_agent.py` | mcp, `parsed` | `list[dict]` | 同上 |
| `search_attractions` | `agents/search_agent.py` | provider, `parsed` | `list[dict]` | 同上 |
| `rag`（分支） | `agents/rag_agent.py`：`retrieve_guides` | `RAGStore`, `parsed`, `limit=5` | `list[KnowledgeChunk]` | 异常 → 写 `errors`，继续。**同步实现经 `asyncio.to_thread` 执行**。检索**按城市硬过滤**（Agent 3）：无该城市数据时返回空，不用其他城市结果填充 |
| `knowledge`（解析层） | `knowledge/xhs_parser.py`：`load_xhs_docs` | `data/xhs_travel_dataset/posts.csv` | `list[KnowledgeDoc]` | 纯函数、只读快照。缺必要字段的行跳过；快照缺失 → `FileNotFoundError`（不静默返回空）。ID 为 `xhs:{城市}:{note_id}` |
| `knowledge`（攻略检索） | `knowledge/search.py`：`search_guides` | `city`, `topic`, `top_k`, `dataset_dir` | `GuideSearchResult`（命中、摘要、卡片行） | 城市经 `resolve_dest` 归一化并硬过滤可用笔记；主题按标题 > 标签 > 正文加权排序；快照缺失 → `FileNotFoundError` |
| `search_agent`（兼容入口） | `agents/search_agent.py` | `llm`, mcp, `parsed`, provider | `{flights,hotels,attractions}` | 串行调用上面三个函数。编排层已不再使用，保留给测试与外部调用方 |
| `rag_agent`（兼容入口） | `agents/rag_agent.py` | `llm`, `RAGStore`, `parsed` | `list[KnowledgeChunk]`（≤5） | 等价于 `retrieve_guides(limit=5)` |
| `aggregate_node` | `orchestrator.py` | `retrieval_reports`, 各分支产物 | `searches`, `knowledge` | **只聚合不判断**；无报告时返回 `{}` |
| `plan_agent` | `agents/plan_agent.py` | `parsed`, `searches`, `knowledge`, `context`, `previous_itinerary`, `locked_items`, `issues`, `draft` | `Itinerary` | 调用 **`chat_json()`（流式）**，实现方缺失时退回 `chat`；**仅** JSON 解析失败（`JSONDecodeError`/`ValueError`/`TypeError`）→ 重试 3 次后抛异常；**传输层错误（超时/连接/限流/5xx）立即上抛不重试**，交给 SDK 的 `max_retries`；节点捕获 → `status="error"` |
| `validate_node` | `orchestrator.py:150` | `itinerary`, `parsed`, `travel_state` | `validation: ValidationReport`、`validation_history` | 异常 → 记录并继续（校验失败不应中断请求） |
| `revise_node` | `orchestrator.py` | `validation`, `itinerary`, `searches`, `knowledge`, `travel_state` | `itinerary`（修订版）、`revision_round` | planner 异常 → 保留原草稿并结束，不无限重试 |
| `re_retrieve_node` | `orchestrator.py` | `retrieval_reports`, `parsed`, `travel_state` | 失败分支的新结果、`revision_round`、`recovery_action="re_retrieve"` | 只重跑 `timeout`/`error` 分支；复用 `_run_retrieval` 的超时与异常隔离 |
| `ask_node` | `orchestrator.py` | `validation` | `param_result.complete=False` + 可回答的追问、`recovery_action="ask"` | 无已知字段时降级为通用追问，不空手返回 |
| `recovery_plan` | `orchestrator.py` | `validation`, `retrieval_reports`, `revision_round`, `validation_history` | `(动作, 理由)` | 纯决策，无副作用；理由写入日志供追责 |
| `route_after_validate` | `orchestrator.py` | 同 `recovery_plan` | `"revise"` / `"re_retrieve"` / `"ask"` / `"done"` | `report is None` 或 `passed` → `done`；达上限 / 无进展 / 无失败分支 → `done` + 警告日志 |

### 3.1 LLM 调用的横切契约（超时与重试）

`src/llm.py` 是**所有** agent 的出网口，它的超时策略决定"provider 卡住"会变成"用户等多久"。

| 项 | 值 | 依据 |
|---|---|---|
| 每模型 `timeout` | `qwen`/`claude`/`openai` = 300s，`qwen-fast` = 120s | 实测一次完整 3 日 JSON 生成约 156s；300s 不打断正常调用，真卡住 5 分钟内报错 |
| 每模型 `max_retries` | 1（SDK 级） | 把单次 `chat()` 最坏等待压到 `timeout×(retries+1)` |
| 传输层错误 | `TRANSPORT_ERRORS` 白名单，**立即上抛不重试** | 重试注定超时的请求无意义，且会把超时文案当格式提示污染 prompt |
| 业务层重试 | 仅格式错误（`JSONDecodeError`/`ValueError`/`TypeError`），上限 3 次 | 见 `plan_agent` |
| 长生成 | 走 `chat_json()`（内部流式） | 见下 |

三条硬约束，改代码时不要破坏：

1. **client 只在 `LLM._openai_client()` 里构造**。修复前三个调用点各自 `AsyncOpenAI(...)` 且都没传 timeout，于是全部走 SDK 默认 `read=600` + `max_retries=2` → 单次最坏 **1800s**。实测一次 planner 请求挂 **21 分钟**，用户侧无任何失败提示（既无 `event: error` 也无 `done`）。
2. **传输层错误不得进入 JSON 重试循环**。修复前 `except (..., Exception)` 把 `APITimeoutError` 一起吞了：同一个必然超时的请求被重试 3 次，日志始终报"解析失败"，把"provider 卡住"误导成"模型输出格式不行"。
3. **长文本生成必须走 `chat_json()`（流式）**。同 prompt、`max_tokens=8192`、`max_retries=0` 的 9 次干净测量：**非流式 2/6 成功（失败于 165–188s）、流式 3/3 成功**。判定依据是**失败与成功的耗时几乎相同（约 180s）**——若为超时，失败应聚集在超时值附近；实际落在成功区间内，说明连接是**在等待中途被丢弃**，流式靠持续的数据流动避免它。`plan_agent` 是全流程唯一的长文本生成点，用 `chat_json`；其余调用输出很短、实测稳定，不做无证据的扩散改动。

**接口新增能力时的兼容要求**：`llm` 是**协议**而非具体类，既有实现方未必有 `chat_json`（评估框架的计时包装 `_TimedLLM`、各测试替身只实现 `chat`）。首次改动真的把它们全打挂了（17 项失败，`'_TimedLLM' object has no attribute 'chat_json'`）。因此 `plan_agent` 用 `getattr` 优先取 `chat_json`、缺失时**明确退回 `chat`**——新增能力不能要求所有既有实现方同时升级。

**未覆盖**：300s 是**单次**请求上限。一次完整流程含多轮 LLM 调用（改写/分类/抽取/规划/修订），端到端最坏耗时是各段之和，目前**没有整条流水线的墙钟预算**。

### 3.2 目的地闸门（约束必须在代码里，不在提示词里）

**`src/destinations.py` 是"目的地是否有资料支撑"的唯一判定**，`route_by_intent`、`plan_node`、`parse_agent`、`param_extract_node` 共用。放在独立模块是因为编排层与 `parse_agent` 都要用它，而 `orchestrator` 已 import `parse_agent`——反向 import 会成环。

- **从数据推导，不手抄**：城市集合来自小红书快照的 `cities.json`（`city`/`short`）+ `data/guides/*攻略.md`，当前 **34 个城市**。`destinations.py` 现在通过 `knowledge/paths.py` 读取配置的 `knowledge.xhs_dir`（可由 `TRIPFLOW_XHS_DIR` 覆盖），相对路径始终以仓库根目录解析。手抄的名单会与数据漂移且无人察觉——**那正是原缺陷的成因**。
- **匹配规则**：剥掉行政区后缀、再剥掉一层省名前缀，然后要求结果**恰好等于**一个受支持城市名，且省名前缀必须确实管辖该城市（城市→所属省来自 `cities.json` 的 `province` 字段）。**不做包含匹配**；省份与城市冲突（`浙江省上海市`）不得剥掉省名后静默当成上海。
- **为什么必须由代码判定**：原实现把白名单只写在 `parse_agent` 的 SYSTEM_PROMPT 里（代码里 `ParsedConstraint(**data)` 直接返回，无任何校验），而 `param_extract` 那条路**连提示词都没有白名单**。**提示词只是建议，模型可以不遵守**：实测 `param_extract("火星玩3天")` 5 次里 1 次放行 `dest='火星'`，planner 随即编出《火星三日地表探索概念行程》（`llm:推理` 来源能通过核验、状态还是 `partial`）。
- **闸门位置**：路由层（本轮决策）+ `plan_node`（真正会编内容的地方）+ `parse_agent`（模型层）。只放路由层不够——state 可能来自历史或测试。

**为什么不做包含匹配（本轮收紧）**：上一版用词干双向包含（`s in d or d in s`），省名于是成了**万能通行证**，因为省名总被包含在输入里：

| 输入 | 旧判定 | 新判定 |
|---|---|---|
| `云南火星` / `北京火星` / `广东霍格沃茨` | 放行（省名命中） | 拒绝 |
| `四川省阿坝州` / `云南省丽江` / `浙江省乌镇` / `广东省珠海` / `新疆喀什` / `陕西省华山` | 放行 | 拒绝 |
| `成都火锅`（非地名） | 放行（含"成都"） | 拒绝 |
| `云南省` / `广东`（省名本身） | 放行 | 拒绝 |
| `浙江省上海市` / `广东省北京市` / `浙江省东京`（省份与城市归属冲突） | 放行（剥省名后静默替换） | 拒绝 |
| `北京市` / `云南省昆明` / `广东省广州市` / `浙江省杭州市` | 放行 | 放行（归一化为 `北京`/`昆明`/`广州`/`杭州`） |

实测旧判定下 `云南火星玩3天` 返回 `{"type":"complete","reply":"已生成3天行程，总花费¥1005"}`、标题 **《云南昆明3天"火星感"地质人文行程》**——**系统把"火星"静默替换成昆明并报成功**。这比原来的《火星三日地表探索概念行程》更难发现：那个标题里写着"火星"，一眼看得出不对；这个是静默替换，用户拿到一份看起来正常的行程，去的却不是他要的地方。

**省名不是目的地**：省名刻意不在受支持集合里——它是一个**没法检索**的名字。实测 `RAGStore.search("云南")` 命中 **0 条**，放行等于让 planner 凭空编。

**归一化必须与判定同源**：检索层按城市名**精确**过滤（`RAGStore.search` 的 `where={"city": city}`）。实测 `search("北京市")` 命中 **0 条**、`search("北京")` 命中 **4 条**。因此 `param_extract_node` 必须把 `dest` 归一化后再传给下游，否则用户多写一个"市"字就拿不到任何攻略，而"检索成功返回 0 条"在下游看起来是**正常的空结果**，不报错。

三条相关硬约束：

1. **`parse_node` 失败时必须清空 `parsed`**。它是"降级解析"，进入时 state 里可能已有 `param_extract` 写的 `parsed`；只返回 `errors` 不清 `parsed`，会让**"降级失败"变成"用上游那份没通过校验的参数继续跑"**——这正是火星场景能走到 planner 的直接原因。
2. **`plan_node` 必须双重检查**：`parsed` 为空、或目的地不受支持，都直接返回 `error`，不调用 planner。
3. **提示词里的白名单必须与代码判定同源**（`parse_agent` 用 `SUPPORTED_CITIES` 生成）。分叉的后果实测是：`parse_agent("北京玩3天")` 报"请确认目的地，支持：东京/大阪/京都/北海道/首尔/曼谷/新加坡/巴黎/纽约/伦敦"——北京有 4 条攻略资料、`param_extract` 能正常规划，可一旦触发降级解析就被自己的提示词说成"不支持"。**用户看到的是错误的失败原因**。

**`days` 1–30 / `members` 枚举 / `start_date` 格式：已核对，归一化收进 `ParsedConstraint`**（`src/models.py` 的三个 `field_validator`）。三条此前都**只写在提示词里**（`TRAVEL_PLAN_TOOL` 描述、`parse_agent` 的 Schema 说明），`ParsedConstraint(dest="东京", days=99999, members=["外星人"])` 可无障碍构造。

| 字段 | 违规值 | 处理 | 为什么这样处理 |
|---|---|---|---|
| `days` | `0` / `-5` / `99999` / `"abc"` | 夹到 1–30；非数字退回 1 | **夹而不拒**：说"玩 60 天"时给一份上限内的行程，比整个失败合理。天数是 planner 的循环上界，`30` 与 `99999` 在成本上不是一个量级 |
| `members` | `["外星人"]` / `[]` / `None` | 丢弃非法项；全空则退回 `["成人"]` | 成员构成影响行程节奏，但一个脏值不该让整次规划失败；全空必须兜底，否则下游 `', '.join(members)` 得空串 |
| `start_date` | `2026/11/05` / `2026-13-45` | 置 `None` | **置空而非保留**：格式错的日期此前被**静默忽略**（`search_flights` 收了 `date` 却不使用），既查不到也不报错。而校验器只查 `itinerary.days[].date`、**不查这个字段**，所以这里是唯一把关点 |

**归一化放在模型自身，不放在各构造点**：构造点有三个（`parse_agent`、`param_extract_node`、`TravelState.to_parsed`），任何一处漏做就回到原状态——与目的地判定那次"三条路走同一个约束"是同一个教训。`orchestrator._clamp_days` 因此已删除（重复实现会漂移）。

**仍未核对**：`budget_cny`（负数/超大值）、`interests`（长度与内容）。二者目前无校验，但影响面小于上面三条（`budget_cny` 只用于过滤候选，不构成循环上界或锁定语义）。

### 3.3 已确认的实现落差

以下与代码注释/文档描述不符，属已核实事实：

1. ~~**`param_extract.py:80` 有真实 bug**~~ **已在 M0 修复**。原缺陷：`arguments` 为 `null` 时 `json.loads` 返回 `None`，`{**acc, **None}` 抛未捕获 `TypeError` 打断请求；`arguments` 为空或非法 JSON 时降级成空 dict，把提取失败伪装成 `complete=True`。现由 `_parse_tool_arguments()` 统一 fail-closed，返回 `None` 并带 `extract_error`。
2. **`search_agent` 不经过 LLM**：模块 docstring 与 `SYSTEM_PROMPT` 描述"通过 Function Calling 决策调用工具"，但 `search_agent.py:31-35` 是硬编码的三次直接调用，`llm` 参数完全未使用。
3. **`rag_agent` 的 `llm` 参数完全未使用**：`rag_agent.py:20` 接收 `llm`，但函数体只做向量检索，`SYSTEM_PROMPT`（`rag_agent.py:6-17`）是死代码，从未被调用。
4. ~~**`ESStore.index_guide_chunks()` 调用不存在的 `RAGStore._chunk_all()`**~~ **已在 M0 修复**：改用真实存在的 `_chunk_md()`。该方法仍无调用方，启用前需补专属测试。
5. ~~**`RAGStore` 只扫顶层 `*.md`**~~ **已在 Agent 3 修复**：现在同时加载 `data/xhs_travel_dataset/` 的 32 城 160 篇采集笔记（经 `src/knowledge/` 解析），并**按城市硬过滤**。仍使用内存 Chroma（`chromadb.Client()`），进程退出即丢失——但已加进程内指纹缓存，派生索引可随时从只读快照重建，持久化不是当前瓶颈。
6. ~~**`travel_state` 之后仍走固定串行链**~~ **已在 Agent 2 修复**：阶段与锁定项现在决定检索任务集，已订的机酒分支被跳过。
7. **场景的 `skips` 字段仍无消费者**：跳过语义已由 `retrieval_reports` 中的 `TaskOutcome.SKIPPED` 表达，`Scenario.skips` 是它落地前预留的字段，目前无人读取——属于可清理的冗余，未清理以免误伤未来用途。
8. **`aggregate` 不做质量判断**：不考虑"景点太少就重查"之类的策略。当前只保证失败可见、不被伪装成成功；"结果不足时的补救"是 Agent 3（知识覆盖）与后续迭代的事。

### 3.4 校验器契约（Phase 4）

`src/validation/checks.py` 共 24 类 issue code（15 ERROR / 8 WARNING / 1 INFO），全部为确定性代码判断，**不含 LLM 判断**：

| 类别 | code |
|---|---|
| 结构 | `itinerary_missing`、`itinerary_status_error`、`day_count_mismatch`、`day_index_gap`、`empty_day` |
| 日期 | `date_not_consecutive`、`invalid_date_format` |
| 预算 | `budget_exceeded`、`cost_total_inconsistent`、`cost_day_inconsistent` |
| 锁定项 | `locked_item_dropped`、`locked_kind_missing` |
| 机酒边界 | `fabricated_booking` |
| 完整性 | `missing_day_theme`、`missing_item_name`、`missing_source`、`invalid_source_format` |
| 地理 | `missing_coordinates`、`route_hop_too_far` |
| 时间 | `invalid_time_format`、`time_not_monotonic`、`day_overloaded` |
| 来源核验 | `unverified_provenance`（ERROR）、`unverified_claim`（INFO） |

**机酒边界（`fabricated_booking`，新路线 §2.1）的关键契约**：系统不提供机酒搜索与预订，因此**未被用户确认**的机酒条目一律是虚构。

- **判据按"是否被用户确认"，不按类型**：`source` 以 `confirmed:` 开头即放行（无论类型与名称）——用户自己订的"中国国航 CA929"必须能出现在行程里，当它是编造等于把已确认的事实丢掉。
- **`stay` 一律需要 `confirmed:` 来源**；`transport` **只在名称像航空时**才要求（`航班/班机/机票/航空/flight/airline`）。判据是条目名里的**对象词**，不是路程远近：`往返都江堰`（近郊往返）、`乘地铁前往羽田机场`（市内接驳）、`新干线至京都`（跨城路线段）都**不是**机酒。依据是 §2.2 明确允许"跨城交通作为路线段呈现"，而多城市行程的招牌能力正是编排跨城顺序与交通段。
- **已知灰区**（刻意不判）：带票价的火车票、邮轮、跨城大巴。取舍原则是**宁可漏判，不可误删**——误删是在无声地损坏用户的行程，漏判只是让一条可疑条目留在行程里。
- **三层实现，缺一层不成立**：① `plan_agent` 提示词未订时不列机酒候选（此前无条件是**在邀请**模型排进行程）；② 本检查项如实记录；③ `strip_unconfirmed_booking_items` **确定性移除**（不依赖模型配合）。实测模型在修订轮里会**再次编造**，所以第三层不可省。
- **移除后必须重算金额**：`d.cost_estimate` 与 `total_cost_estimate` 都要随条目重算，否则编造换个形式留下（条目没了，总价里那笔钱还在）。
- **两个口径必须分开**：`validation`（交付口径，移除后）决定 `passed` 与路由；`validation_history.detected_codes` / `stripped`（模型输出口径，移除前）只作证据。混用会让路由去追已被兜底解决的问题（实测白烧一轮 LLM 调用），并把干净交付物记成失败。

**生成失败只报根因（`status="error"` 短路）**：`itinerary.status == "error"` 只由 orchestrator 在**生成本身失败**时写入（`plan_node` 异常兜底、`parsed` 缺失），带的是空壳行程。此时 `validate_itinerary` **只执行 `check_status` 就返回**，不再跑内容检查。

- **为什么必须短路**：空壳是 0 天，继续跑 `check_day_count` 会额外产出 `day_count_mismatch`（0 天 ≠ 3 天）这个**症状**。而处置优先级是 `REASK > RETRIEVE > REVISE`（`_REMEDY_PRECEDENCE`），症状（REASK）**压过根因**（`itinerary_status_error` → RETRIEVE），且 REASK 要的字段在 `REASK_FIELDS` 里是 `days`——于是用户收到「请告诉我出行天数」。实测（东京玩3天 + provider `Connection error`）正是如此：**一次服务故障被说成"你的需求缺天数"**，既误导用户，也挡掉了本该走的 RETRIEVE 路径。
- **只对 `error` 短路**：`partial` 是有内容的部分结果，必须继续做内容检查（有专门测试守住）。`ok` 与 `partial` 的行为完全不变。
- 推论：`itinerary_status_error` 与 `day_count_mismatch` **不应在同一份报告里共存**。若共存，说明有新的 `status="error"` 写入点绕过了短路，或短路的判断被改宽。

**来源核验（Agent 4 ①）的关键契约**：`source` 标记必须对照**真实检索证据**核验，而不只是检查格式。

- `unverified_provenance`（ERROR）：声称 `search:*` 但没有任何结构化检索结果。这是**假称有事实依据**，必须阻塞。
- `unverified_claim`（INFO）：`llm:*` 推断、或 `poi`/`stay` 缺可核实坐标。推断本身合理，只需标注，**不阻塞**——禁止推断会让数据缺失时给不出任何可用结果。
- **证据口径按「数据类别」判定，不按节点名**（`SEARCH_BRANCHES` 已重定义，审计 §3.1）：证据源集合是 `src/retrieval.SEARCH_EVIDENCE_KINDS`，判定函数是 `is_search_evidence()`。一个分支算证据需同时满足：**类别在白名单内** + **状态 `ok`** + **`n_results > 0`**。改任务清单（新增/退役分支）只需在 `src/retrieval.py` 登记 `_KIND_BY_NODE` 与类别白名单，**不必改校验器**——此前硬编码三个节点名，两处漂移会产生静默错误。
- **当前白名单只有 `attractions`**：`flights`/`hotels` 已**移出**证据集合（新路线不做机酒检索，机酒结果与行程里的景点条目不是同一类事实）；`knowledge`（`rag` 攻略正文）**从来不算**——攻略不是实时事实，让它作证会让 `search:*` 仅凭一篇攻略就"自证"（成都场景恰好是攻略 5 条命中 + 结构化检索全空）。`empty`/`timeout`/`error`/`skipped` 也都不算。
- **已登记的退役分支刻意保留类别映射**：图上的机酒节点尚未摘除，若把其类别从映射里删掉，报告会退化成"类别不明"，而"类别不明"与"不是证据"在行为上无法区分——退役过程中的回归会因此看不见。
- **已知代价（刻意保留的宽判）**：证据源现只剩一个类别，一个城市的 POI 命中会为行程里**所有** `search:*` 条目作证（跨城市尤宽松）。收紧成"逐条核对 src 与结果的一致性"需要在 `TaskReport` 里留存结果详情，而当前报告只存条数；等 M1 引入城市级来源（`city_knowledge` 等）后应连同"逐条核对"一起做。
- **`retrieval=None` 表示不核验**（如只校验一份已存行程），此时该检查项**不进入** `report.checked`。不核验与核验失败是两件事；为一次没发生的核验记一笔，等于另一种自证清白。
- **坐标检查只覆盖 `poi`/`stay`**，与 `check_geo` 同口径。航班、餐食本无坐标，按"缺坐标"标记会把一条**已确认**的预订说成"未核实"——把事实降级成推断，方向反了。

`locked_item_dropped` 与 `locked_kind_missing` 的分工：前者按**名称**匹配（锁定名为具体名称时用），后者按**类型存在性**匹配（锁定名抽不出时退化为类型占位，如"航班"）。这个退化是刻意的——见 §3.1 与开发记录中关于 greedy 兜底正则的教训：**错误的名字比没有名字更糟**，因为它让校验器去匹配不存在的对象。

阈值：`day_overloaded` 在单日跨度 **> 840 分钟**（14 小时）时触发；恰好等于 840 不触发（有边界测试固化）。

### 3.5 修订闭环与失败分流契约（Phase 4 / Agent 4 ②）

```text
plan → validate ─┬─ passed ────────────────────────────────────────────► __end__
                 └─ failed
                     ├─ 达上限 / 问题码无进展 ─────────────────────────► __end__（保留未解决问题）
                     ├─ Remedy.REASK ─────────► ask ───────────────────► __end__（向用户追问）
                     ├─ Remedy.RETRIEVE（有失败分支）─► re_retrieve ──► plan（基于新数据重写）
                     └─ Remedy.REVISE ────────► revise ───────────────► validate
```

- `MAX_REVISION_ROUNDS` 默认 **2**，环境变量 `TRIPFLOW_MAX_REVISION_ROUNDS` 可覆盖（`src/config_limits.py`）。**追问与重检索共用这一份预算**——否则"重检索 → 修订 → 重检索"可无限交替，等于把无界重试伪装成多阶段策略。
- 只喂 ERROR 级问题（`report.errors`），WARNING/INFO 不触发任何动作。
- **分流规则**（`recovery_plan`，纯决策，可离线断言）：
  | 动作 | 触发条件 | 理由 |
  |---|---|---|
  | `REASK` | code ∈ 缺用户输入（`day_count_mismatch` / `invalid_date_format` / `date_not_consecutive`） | planner 只能猜，重试永不收敛 |
  | `RETRIEVE` | code 属数据缺口 **且** 存在 `timeout`/`error` 分支 | 数据残缺时修订只是换一种编法 |
  | `REVISE` | 其余（锁定项、账目、结构、时间表） | planner 能在当前输入下改好 |
  | 停止 | 达上限、或问题码集合与上一轮相同、或 `RETRIEVE` 但无失败分支 | 同样的输入重跑只会得到同样的结果 |
- **`useful_retrieval_nodes` 只返回失败分支**：成功的分支重跑结果一样、成本翻倍；`empty` **绝不重跑**——它与 `timeout` 在"结果为空"上一样，但因果相反（数据源回答"没有" vs 数据源没回答）。
- `re_retrieve` 之后**回到 `plan`** 而非直接复校：数据变了，行程必须基于新数据重写，直接复校只会拿旧行程对新数据报错。
- 「无进展则停」比较的是 `validation_history[*].error_codes`（**仅 ERROR**）。若拿含 INFO 的全量 `codes` 比较，只要报告里有任一 INFO 就永远判不出"没变"，守卫形同虚设。
- **新增 issue code 必须登记 `REMEDY_BY_CODE`**：未登记会默认 `REVISE` 并由 `ValidationReport.unknown_codes()` 暴露；`tests/test_remedy_routing.py` 对 `checks.py` 里的每个 code 做登记断言。
- 达上限/无进展时**保留未解决问题**，`status` 反映真实状态，不伪装成功。

---

## 4. 历史：旧 TripState 字段（已移除）

`TripState`（`src/models.py:75`）当前字段：

| 字段 | 类型 | 生产者 | 消费者 |
|---|---|---|---|
| `request_id` | `str` | `run()` | 日志、进度 |
| `raw_query` | `str` | `run()` | `memory`, `query_rewrite` |
| `parsed` | `ParsedConstraint \| None` | `param_extract` / `parse` | `search`, `rag`, `plan` |
| `searches` | `dict \| None` | `search` | `plan` |
| `knowledge` | `list \| None` | `rag` | `plan` |
| `itinerary` | `Itinerary \| None` | `plan` | 调用方 |
| `errors` | `list[str]`（`operator.add` reducer） | 各节点 | `plan`（决定 `status`） |
| `context` / `previous_itinerary` | `str` / `Itinerary` | 调用方 | `query_rewrite`, `parse`, `plan` |
| `memory_context`（旧字段） | `MemoryContext \| None` | 旧 memory 节点（已移除） | 无；新链路使用稳定前缀中的 `memory_items` |
| `rewritten_query` | `str` | `query_rewrite` | `intent`, `param_extract` |
| `intent_result` / `param_result` | `IntentResult` / `ParamResult` | `intent` / `param_extract` | `route_by_intent` |
| `accumulated_params` | `dict` | `param_extract` | 调用方跨轮传入 |

**注意**：旧 LangGraph 的 `memory_context` 字段已不再生产；不要把它与
`/api/agent/chat` 的长期记忆注入混为一谈。当前新链路会在稳定前缀注入 active
`memory_items`，并禁止第三方插件参数携带这些值。

长期记忆写入契约（W2；取代 Stage 2A/2B 的对话提取）：

- 对话偏好只有一条写链：`SemanticTurnPlan.preference_candidates` → 宿主 `PreferenceCandidate` schema/evidence 校验 → `MemoryStore.apply_semantic_preferences` 的 canonical 去重与 `decide_write`。`src/memory/rules.py` 的旧正则、后台 `extract_after_reply` 和主 Agent `memory_propose` 工具均不再是对话写入口。
- 长期类别严格限定为 `diet`（饮食）、`mobility`（行动能力）、`pace`（节奏）、`interest`（兴趣）、`home`（常住地）、`note`（备注）。人数、同行/成员、房间数、房型、日期、预算和 trip scope 只属于 `TravelState`/`RouteDraft`；`companion` 以及旧 `visited/date/trip_date` 不允许新写入。
- 候选值使用封闭结构并由 `src/memory/preferences.py` 规范化：饮食只接受 `restriction`/`accepts`/`religious`，行动能力与节奏是枚举，兴趣是受限主题或去重列表，常住地只接受地名，备注只接受 `{"text": ...}`。未知类别、任意字符串、多余字段和旧对象一律拒绝；存储面向用户的中文由宿主 `human_value` 生成，不直接展示 JSON key。
- 每个候选必须有 `source=user` 且为本轮用户原话逐字片段（只忽略空白差异）的 evidence。用户明确陈述、候选 `explicit=true` 且 `confidence>=0.8` 才可创建 `active`；模型推断或较低置信只创建 `proposed`，绝不激活或覆盖已确认项。schema/解析失败、边界拒绝、解析器澄清或版本冲突的整轮不写候选。
- 新路径在一个事务内按用户加锁；同轮和跨轮按 `(category, canonical key, scope)` 去重。同 key 的明确陈述追加证据（已有 proposed 则原地确认），推断重复不新增。active 冲突继续走 `decide_write` 并保留确认保护；只有用户明确且 `correction=true` 的目标才按纠正规则归档旧项后新建，不原地覆盖历史行。
- 写入按 `canonical_key(category, value)` 比较；旧整句行尽量从原值推导 key，推导不出视为 unknown，按不同值处理，不静默合并。
- 决策表：规范值相同 → `same`（追加证据）；同一规范值极性相反且无纠错提示 → `conflict`；明确纠错且找到相反极性目标 → 仅归档目标后新建；单值类别不同值 → `conflict`；多值类别同极性、不同值且相似度 ≥ `memory.semantic.same` → 问「同一个意思吗？」；其余 → `compatible` 新建。新条目总在提问前创建。
- 以上决策表由宿主持久化层执行，不再由第二遍快模型补做自然语言识别。对话写链每轮只有 semantic resolver 一次语义解析模型调用：`apply_semantic_preferences` 不调用 `classify_relations_with_llm`，即使 `memory.semantic.llm_relation=true` 或传入 `llm` 也不会产生 `purpose=memory_relation` 的请求；近似但不同规范值的候选按上表确定性处理（同极性 ≥ `same` 问「同一个意思吗」，其余 `compatible` 新建、两条都留，不静默覆盖 active），后续由维护任务语义合并（slice 5）发现近似对再询问。`llm_parse`、后台抽取和旧 2B 直写兼容面不参与对话写链；`classify_relations_with_llm` 保留给维护任务与历史评测/兼容测试。
- 过期规则（slice 1）：`memory_items.expires_at` 由 `src/expiry.py` 计算；active global 不过期，trip 记忆随 `trip_lifecycle`（归档 0 天、其他结束原因 +30 天；无 trip_id +180 天），proposed +14 天。读 `status=active|proposed` 时过滤 `expires_at <= NOW()` 但不回写；维护任务负责写入 `status=archived` 与 `evidence.forgotten={reason,at,trip_id}`；编辑 active 行的 scope/trip_id/status 会重算 expires_at（改到 global 清除过期）。`src/lifecycle.py` 将数据库 naive DATETIME（`archived_at`、`updated_at`）按 UTC 解释并转换为 `Asia/Shanghai` 日历日，再判断归档/手动结束/180 天不活跃日期边界（`tests/test_lifecycle_timezone.py`）。
- 恢复/彻底删除（slice 2）：`PATCH /api/memory/{id}` `{status:"active"}` 恢复并清除 `forgotten`；`DELETE /api/memory/{id}/purge` 与 `DELETE /api/memory/archived/purge` 在同一事务删除 MySQL 行并写 outbox `op=delete`；归档超过 90 天由维护清理；`reconcile_memory_index` 删除 ES 中 MySQL 已不存在的 memory 文档。`POST /api/trips/{id}/end` 标记结束，`POST /api/trips/{id}/activate` 恢复 active 并刷新该行程记忆过期；`user_marked` 归档可随状态恢复还原，`trip_deleted` 永不还原。
- 压缩与合并（slice 3–4）：`render_memory_context` 对 >5 条同类别活跃记忆输出规范值摘要，预算按渲染文本估算；维护任务合并 `(category, canonical_key)` 相同的活跃重复项（保留 explicit 且最早，其他归档 `merged_into`，引用最多 5 条），并在 60 天未更新后只留最后 2 条引用；key 为 unknown 永不合并。
- 维护开关：`TRIPFLOW_MAINTENANCE` 默认开，`0`/`off` 关闭（测试与临时后端强制关闭）；维护任务的过期/恢复/清理/确定合并/压缩不调用模型，只有真实（非 `--dry-run`）运行且 `memory.semantic.llm_relation` 开启并配置了 LLM 时，语义合并会用关系分类器判断候选对（`purpose=memory_relation`）；`--dry-run` 不调用模型。
- 语义合并（slice 5）：维护任务按 `memory.semantic.merge_pairs_per_run`（默认 5）查找多值类别中同类别/同作用域桶、不同规范 key、相似度 ≥ `near` 的候选对；`--dry-run` 只输出候选对、不调用模型不写问题。真实运行在 `memory.semantic.llm_relation` 开启且配置了 LLM 时调用关系分类器（`memory_relation`），`same`/`conflict` 写 `memory_merge_questions`（`open`→`asked`→`resolved|dismissed|stale`），`compatible`/失败/无效输出不建问题；已存在行永不新建重复问题。该 `llm_relation` 在运行时只用于维护任务的语义合并，不参与对话写链；旧兼容方法 `apply_explicit_detailed` 仍保留并读取该配置，但没有对话入口。每轮最多一个记忆问题，open 或超过 30 天的 asked 通过 `need_input` 询问；回答为宿主动作无模型调用，条目失效标 stale。
- 忘记与抑制（slice 6）：宿主保留 `forget_requests` 的 forget/never 命令处理，归档对应类别 active/proposed 记忆并写 `evidence.forgotten`；never 写 `memory_suppressions`，统一语义写入同轮阻断被抑制/被请求类别。遗忘只做后台归档与抑制；`DELETE /api/memory/suppressions/{category}` 可恢复记录。
- 记忆问题复用 `pending_need_input`（`kind: "memory"`），不暂停本轮，且不与 Turn Resolver 问题互相覆盖。回答由宿主处理、无模型调用；「改成新的」归档旧条目，「同一个意思」归档新条目并把新原话追加到旧条目证据（最多 5 条），其余保留两条。
- 记忆召回/写入的向量文本来自规范短语 `canonical_phrase(category, value)`（如 `饮食 不吃 海鲜`、`节奏 慢`）；向量不可用时退回确定性规则。

### 4.1 Phase 1 新增字段（已接入）

| 字段 | 类型 | 说明 |
|---|---|---|
| `travel_state` | `TravelState \| None` | 阶段、字段置信度、锁定项、缺失信息 |
| `validation` | `ValidationReport \| None` | 确定性校验结果（Phase 4） |
| `revision_round` | `int` | 已执行的处置轮数（修订/重检索共用），与 `MAX_REVISION_ROUNDS` 比较 |
| `validation_history` | `list[dict]`（`operator.add` reducer） | 每轮 `{passed, codes, error_codes, detected_codes, stripped}`。前三项是**交付口径**（移除未确认机酒之后）；`codes` 是全量计数（含 INFO/WARNING），`error_codes` 仅 ERROR——**"有无进展"的判定必须用后者**，否则任一 INFO 都会让比较永远为假。`detected_codes` / `stripped` 是**模型输出口径**（移除之前），只作证据、不参与判定 |
| `recovery_action` | `str` | 最近一次分流动作（`revise` / `re_retrieve` / `ask`）。只记录问题而不记录处置，就无法解释"为什么最终停在这里" |

### 4.2 Agent 2 新增字段（已接入）

| 字段 | 类型 | 说明 |
|---|---|---|
| `retrieval_reports` | `list[TaskReport]`（`operator.add` reducer） | 每个检索分支的状态、执行耗时、排队耗时、开始偏移、结果数、原因。reducer 让并行分支各自追加而不互相覆盖 |
| `t_start` | `float \| None` | 本次运行的 `perf_counter` 起点，供各分支计算相对偏移，使"窗口重叠"可被直接观测 |
| `flights` / `hotels` / `attractions` | `list \| None` | 三个搜索分支的**独立产物字段**。刻意不用 `searches` 的嵌套写：并行分支若同时写同一个键，后写者会覆盖前写者 |
| `searches` / `knowledge` | 同前 | 由 `aggregate` 节点在 fan-in 后统一组装，仍是 planner 的消费入口 |

`TaskReport` 展开：`name`、`status`（`TaskOutcome`）、`elapsed_s`（执行）、`wait_s`（排队）、`started_at`、`n_results`、`reason`、`error`。

`TaskOutcome` 的五态：`OK` / `EMPTY` / `TIMEOUT` / `ERROR` / `SKIPPED`。**`EMPTY` 与 `OK` 必须分开**——"查到了但没有结果"是数据覆盖问题，"查到了且有结果"是正常工作；合并后下游无法如实告知用户"该城市暂无数据"。**`SKIPPED` 与 `OK` 必须分开**——跳过的分支没产生任何数据，算作成功会掩盖漏检。

> 评估侧还会补齐**没有出现在报告里的分支**并标记为 `skipped`。没有报告有两种可能且含义相反：被阶段主动跳过（正确）或该分支没被执行（漏检缺陷）。原始状态里两者长得一样，不补齐就会让缺陷看起来和正常跳过无异。

`TravelState` 展开（`src/state/travel_state.py`）：

| 子字段 | 说明 |
|---|---|
| `stage` / `stage_confidence` / `stage_reason` | 阶段与判定依据（可解释） |
| `dest` / `days` / `budget_cny` / `start_date` / `members` / `interests` | 各为 `FieldValue{value, status, source, updated_turn, locked}` |
| `locked_items` | `LockedItem{kind, name, detail, flexible}` |
| `missing` | `MissingInfo{field, question, blocking}` |

**仍缺失**：证据溯源仍是自由字符串（`PlanItem.source` 无强校验）；`memory_context` 依旧无消费者。

---

## 5. 历史：旧规划离线场景集与基线（已移除）

### 5.1 场景

| ID | 阶段 | 输入 | 期望 fixture 行为 | 用途 |
|---|---|---|---|---|
| `unbooked-chengdu-4d` | 未预订 | 成都4天预算6000，喜欢美食人文 | 正常规划 | 数据覆盖与检索质量 |
| `booked-tokyo-3d` | 已预订 | 东京3天，机票酒店已订，住新宿 | planner **无视**锁定，且修订也修不好 | 验证校验器能**抓到**丢锁、达上限后不假装收敛 |
| `booked-tokyo-locked-planner` | 已预订 | 同上 | planner **遵守**锁定 | 验证锁定能**传递**到输出 |
| `booked-tokyo-revision-converges` | 已预订 | 同上 | 初版丢锁 → 修订版补回 | 验证**发现错误后能修好** |

三个已预订场景构成诊断三角：

- `locked-planner` 与 `3d` 配对，区分**锁定传递失效**（系统没把锁定传下去）与**规划器不遵守**（传了但不听）。
- `revision-converges` 与 `3d` 配对，区分**修订能力缺失**（修不好）与**问题本身不可修**（fixture 刻意给一个顽固 planner）。

断言写在 `Scenario.check_run()`（`evals/harness/scenarios.py`），runner 只负责执行与观测。

场景定义在 `evals/scenarios/*.yaml`，LLM 回放固定输出在 `evals/fixtures/*.llm.json`，均随代码版本化。

### 5.2 基线演进

**Phase 0 基线（2026-11-03，2 场景）**

```text
booked-tokyo-3d       | booked   | 3→3  | 585/-     | 8 | 2/5 | FAIL | 0.386 | 3 | FAIL
unbooked-chengdu-4d   | unbooked | 4→4  | 3375/6000 | 0 | 0/5 | PASS | 0.381 | 3 | FAIL
通过率 0% (0/2) · 校验通过率 50% · 平均 0.393s · 调用 6
```

**Phase 1 基线（2026-11-03，3 场景）**

```text
booked-tokyo-3d             | booked   | 识别 booked | 召回 1.000 | 3→3 | 585/-     | FAIL | FAIL
booked-tokyo-locked-planner | booked   | 识别 booked | 召回 1.000 | 3→3 | 745/-     | PASS | PASS
unbooked-chengdu-4d         | unbooked | 识别 researching | -    | 4→4 | 3375/6000 | PASS | FAIL
通过率 33% (1/3) · 校验通过率 67% · 平均 0.377s · 调用 9
```

**Phase 4 基线（2026-11-03，4 场景）**

```text
booked-tokyo-3d                 | booked   | 召回 1.000 | 3→3 | 585/-     | 修订2轮 | FAIL | FAIL
booked-tokyo-locked-planner     | booked   | 召回 1.000 | 3→3 | 745/-     | 修订0轮 | PASS | PASS
booked-tokyo-revision-converges | booked   | 召回 1.000 | 3→3 | 765/-     | 修订1轮 | PASS | PASS
unbooked-chengdu-4d             | unbooked | -         | 4→4 | 3375/6000 | 修订0轮 | PASS | FAIL
通过率 50% (2/4) · 校验通过率 75% · 平均 0.407s · 调用 15
```

**Agent 2 基线（2026-11-04，4 场景）**

```text
booked-tokyo-3d                 | booked   | 3→3 | 585/-     | 检索 0.38/0.38 -2跳(4支) | FAIL
booked-tokyo-locked-planner     | booked   | 3→3 | 745/-     | 检索 0.36/0.36 -2跳(4支) | PASS
booked-tokyo-revision-converges | booked   | 3→3 | 765/-     | 检索 0.36/0.36 -2跳(4支) | PASS
unbooked-chengdu-4d             | unbooked | 4→4 | 3375/6000 | 检索 0.39/0.39(4支)      | FAIL
通过率 50% (2/4) · 校验 75% · 平均 0.386s · 调用 15 · 并行窗口重叠 4/4 · 跳过 6 分支
```

| 指标 | Phase 0 | Phase 1 | Phase 4 | Agent 2 |
|---|---|---|---|---|
| 场景通过率 | 0% (0/2) | 33% (1/3) | **50% (2/4)** | **50% (2/4)** |
| 校验通过率（真值口径） | 50% | 67% | **75%** | **75%** |
| 阶段识别准确率 | 无此能力 | 2/2 | **100%** | **100%** |
| 锁定识别率 | 无此能力 | 1.000 | **1.000** | **1.000** |
| 修订收敛 | 无此能力 | 无此能力 | **1/2** | **1/2** |
| 并行检索 | 无此能力 | 无此能力 | 无此能力 | **窗口重叠 4/4**（判据取重叠量符号）；受控实验加速 **4.01×**（理论上限 4×） |
| 按阶段跳过检索 | 无此能力 | 无此能力 | 无此能力 | **6 分支次** |
| 攻略来源命中 | 0/5 | 0/5 | 0/5 | **5/5**（Agent 3 接入 XHS 后） |

> Agent 2 的指标**逐项未变**——这正是验收要求："并行化不得带来质量退化"。
> 耗时与调用数是**离线回放**数据，用于衡量编排结构开销，不可与 live 模式比较。
> 攻略来源命中从 0/5 提升到 5/5 是 Agent 3 的成果，且**未带来其他指标退化**。
> 通过率变化部分来自场景集扩充（Phase 1 加 1 个正向场景，Phase 4 再加 1 个），报告已把各场景单列。
> **修订收敛率的定义是"触发过修订的场景中收敛的比例"**，未触发修订的场景不计入，否则会把"根本不需要修订"算成"收敛成功"。
> 检索列 `并行窗口/串行和`：前者显著小于后者说明分支确实重叠执行（数据源很慢时才有明显差距，默认 fixture 太快所以两者接近）。
>
> **"窗口重叠 4/4"是本文件里唯一不能只靠耗时印证的指标**，值得单独说明它凭什么可信：它曾在同一天内被同一个判据误报成 0/4——判据里的绝对毫秒门槛与分支时长绑死（重叠量上限就是较短分支的时长），0.2ms 的景点分支永远过不了。现判据改成比较重叠量的**符号**，与分支快慢解耦；而符号判据的可信来源是**程序顺序**：串行时前序分支的 `ended_at` 在释放闸门之前就已采完，后续分支必须先在闸门内取到 `t0` 才会执行，故串行恒有 `ended_at ≤ 下一个 started_at`。**判据依赖哪些量纲假设，是这类修复中最容易漏掉的一环。**

### 5.3 当前失败项与归属

1. **`locked_item_dropped`（booked-tokyo-3d）** — **属于场景设计，不是缺陷**。
   - 系统已能识别锁定项（召回 1.0）、传给 planner，并在丢失时报错、触发修订（2 轮）。
   - 该场景的 fixture 刻意代表**顽固的 planner**：修订也补不回来。系统按上限返回部分结果并保留 `locked_item_dropped`，这是**正确行为**——不可修复时留下未解决问题，而不是假装收敛。
   - 场景已显式断言 `revision_converged: false` 固化这一点。若哪天它变成 `true`，说明修订被削弱了。
   - 真正验证"能修好"的是 `booked-tokyo-revision-converges`（已通过）。

2. **成都机酒景全为 0，流程仍报"成功"** — 修 **Phase 3**。
   `data/mock/` 只覆盖东京/大阪。Agent 2 起分支状态把原因**精确到根因**：三个搜索分支均为 `EMPTY(0)`（**检索成功但无数据**），`rag=ok(5)`。即这不是检索失败，而是数据覆盖缺口——修复路径是补数据，不是改检索。

3. ~~**攻略来源命中 0/5**~~ **已在 Agent 3 修复**。
   修复前：成都查询返回的 5 条 chunk 全部来自 `东京攻略.md` / `大阪攻略.md`。根因是 `RAGStore` 只扫 `data/guides` 顶层 2 个文件，且检索**无城市过滤**——纯向量检索在库里没有该城市时必然返回其他城市，且返回非空，下游无法分辨"找到了"与"没找到却硬凑"。
   修复后：接入 `data/xhs_travel_dataset/` 的 32 城 160 篇采集笔记，并按城市硬过滤。成都查询命中 **5/5 成都笔记**，东京/大阪走手写攻略同样 5/5；无数据城市（如"火星"）**如实返回空**。评估中该指标从 0/5 → 5/5。

### 5.4 复现命令

```bash
.venv/bin/python -m evals.run_evals                          # 打印报告，全部通过 exit 0
.venv/bin/python -m evals.run_evals --baseline evals/results/baseline.json   # 与基线对比
.venv/bin/python -I evals/bench_parallel.py                  # 并行延迟对照（打印）
.venv/bin/python -I evals/bench_parallel.py --check           # 断言加速比达标（可作 CI 门槛）
.venv/bin/python -m pytest -q
```

### 5.5 模式边界（重要）

离线回放使用**脚本化 LLM**（`evals/harness/llm_stub.py`），按 system prompt 标记分派固定响应。它能衡量：

- ✅ 路由与编排结构、节点耗时、调用次数
- ✅ 检索来源可追溯性、数据覆盖率
- ✅ 确定性约束校验结果

它**不能**衡量：

- ❌ 行程内容质量、建议实用性、追问质量
- ❌ 真实模型的 JSON 合规率与重试率

生成质量必须在 live 模式下用真实模型评估。**两者不可互相替代**，报告中已分别标注。

---

## 6. 历史：M0 质量门槛与旧测试分布（已移除）

> **编号说明**：本节标题中的 `M0` 指**旧路线**的 M0（质量门槛恢复），源自
> `docs/roadmaps/TripFlow_Agentic_Travel_Planning_Roadmap.md`。该路线已于 2026-11-04 被
> `docs/roadmaps/TripFlow_MultiAgent_Travel_Planning_Roadmap.md` 取代，而新路线的 `M0` 指"锁定产品边界"，
> **两者含义不同**。全文其它位置出现的"已在 M0 修复"同理指旧 M0。对应关系见
> `docs/technical/TripFlow_M0_Boundary_Audit.md` §10。

| 项目 | 状态 | 说明 |
|---|---|---|
| `param_extract` 空 `arguments` 崩溃 | **已修** | fail-closed；`tests/test_param_extract_edges.py` 13 passed |
| `param_extract` 静默沿用旧参数 | **已修** | 现返回 `complete=False` + `extract_error` |
| `tests/test_es_store.py` `KeyError: '_id'` | **已修** | 测试 fixture 补合法 `_id` |
| `tests/test_orchestrator.py::test_orchestrator_handles_invalid_dest` | **已修** | 无 key 时显式 skip，不再算失败 |
| `ESStore.index_guide_chunks()` 调用不存在的 `RAGStore._chunk_all()` | **已修** | 改用真实存在的 `_chunk_md()`，与 `RAGStore.index_all()` 同一套切分口径；该方法仍无调用方，启用前需补专属测试 |

**当前离线测试：471 passed, 19 skipped, 0 failed。** 这是后续改动的可信基线——任何新增失败都可归因到本轮的改动。

测试总数演进：114（原始）→ 174（Phase 0）→ 256（Phase 1）→ 287（M0 + Phase 4）→ 309（Agent 2）→ 353（Agent 3）→ 355（检索计时口径修复）→ 403（Agent 4 失败分流）→ 404（重叠判据改符号判据）→ 425（新路线 M0：五场景基线 + harness 多轮）→ 444（机酒边界：判据 / 兜底移除 / 两口径 / 报告可见性）→ 460（取消误判：否定对象判据 + 改口正反例 + `dest_parsed` 观测）→ 461（fixture 自洽性检查扩展到新目录）→ 467（依赖声明守卫：`fastapi`/`uvicorn` 未声明 + AST 静态扫描）→ 471（`SEARCH_BRANCHES` 按数据类别重定义：机酒移出证据集合 + 类别登记守卫）→ 529（全栈跑通：LLM 超时契约 + SSE 错误契约 + 目的地闸门）→ 553（省名不当通行证：判定改为精确匹配 + 归一化同源 + 提示词白名单同源 + `days` 夹取）→ **580**（约束归一化收进 `ParsedConstraint`：`days`/`members`/`start_date` 三条 field_validator + embedding 默认模型守卫）。

### 6.1 新增测试分布

| 文件 | 数量 | 覆盖 | 阶段 |
|---|---|---|---|
| `tests/test_validation.py` | 60 | 各类 issue code、边界阈值、口径自洽；**机酒边界**按"是否被确认"判定的正反用例（已订放行 / 航空拦下 / 市内与跨城交通不误伤）与移除后金额重算；**`status="error"` 只报根因**（不得从空壳推出 `day_count_mismatch` 而把生成失败误判成"缺用户输入"） | Phase 0 |
| `tests/test_evals_harness.py` | 37 | 场景加载、fixture 回放、离线注入、指标聚合、断言内聚；**报告可见性**：兜底移除过的场景不得因"全绿"被筛掉、澄清回复为空不得在行程已生成时误报 | Phase 0/4 |
| `tests/test_param_extract_edges.py` | 13 | fail-closed 各路径（null/空白/非法 JSON/非对象） | M0 |
| `tests/test_travel_state.py` | 35 | 字段状态、锁定保护、置信度规则、锁定项去重、序列化 | Phase 1 |
| `tests/test_stage_router.py` | 56 | 四阶段识别、取消路由、**改口正反例**（`不去东京了` vs `不去了`）、误判成本不对称用例 | Phase 1 |
| `tests/test_revision_loop.py` | 13 | 轮数上限、收敛判定、锁定项在修订中保持 | Phase 4 |
| `tests/test_retrieval_parallel.py` | 25 | 任务规划与阶段跳过、图拓扑守卫（条件边/分支仅执行一次）、受控延迟下的并行加速、失败与超时隔离、并发闸门真的限流、信号量不跨事件循环、**执行窗口不含交接时间**、**skipped 不计入墙钟**、**重叠判据不依赖分支时长** | Agent 2 |
| `tests/test_remedy_routing.py` | 29 | **判定矩阵**：各类 code 的处置分类（含"每个 code 都已登记"）、优先级、重试分支筛选、路由返回值、无进展则停；**生成失败不得退化成 `ask`**（用户可见结论） | Agent 4 ② |
| `tests/test_triage.py` | 4 | **行为后果**：端到端断言轮数与调用数真的降下来（成都 0 轮/3 次、东京 <2 轮），以及"有进展时不得提前停"的反向保护 | Agent 4 ② |
| `tests/test_provenance.py` | 19 | 来源可核实性：不核验 vs 核验失败、五态状态各自的证据资格、rag 命中不算搜索证据；**证据源按数据类别而非节点名**（机酒命中不作证 / 集合里不得出现节点名 / 图上分支必须登记类别） | Agent 4 ① |
| `tests/test_declared_dependencies.py` | 4 | 依赖声明守卫：`src/` 的第三方 import 必须在 `pyproject.toml` 声明（AST 扫描含函数体内 import）、Web 层单独钉死、`src.api` 实际可导入、映射表不留失效项 | M0 收尾 |
| `tests/test_api_error_contract.py` | 3 | **SSE 错误契约**：`status="error"` 不得发 `type="complete"`（跑真实 `event_gen`，只替掉 Orchestrator 与会话）；正常行程仍发 complete；`status="ok"` 但 0 天的边界不归失败通道管 | 全栈跑通 |
| `tests/test_dest_gate.py` | 48 | **目的地闸门**：不受支持的目的地路由到 `incomplete`、取消优先于闸门、城市集合**从数据推导**（断言规模 > 20，防止读坏 `cities.json` 后静默退化成 10 城兜底集）、**省名不得当通行证**（`云南火星`/`北京火星`/`广东霍格沃茨` 拒绝）、真实但无资料的城市拒绝（丽江/乌镇/喀什/华山）、省名本身拒绝、`成都火锅` 这类非地名拒绝、**归一化必须给出检索层能用的城市名**（`北京市`→`北京`）、**提示词白名单必须与代码同源**、单字词干拒绝、`parse_node` 失败必须清空 stale `parsed`、`plan_node` 拒绝不受支持的目的地 | 全栈跑通 |
| `tests/test_llm.py`（+6） | 8 | LLM 横切契约：`timeout`/`max_retries` 显式存在（不得回退到 SDK 默认 600s×3）、`_openai_client` 三处调用共用、`TRANSPORT_ERRORS` 覆盖两个 SDK、`chat_json` 拼接流式增量、planner 优先走 `chat_json` 且**在实现方缺失时退回 `chat`** | 全栈跑通 |
| `tests/test_plan_agent.py`（+2） | 4 | 传输层失败**不重试**（断言 `calls == 1`），格式错误仍重试 3 次 | 全栈跑通 |
| `tests/test_models.py`（+26） | 30 | **约束的代码级归一化**：`days` 夹到 1–30（含 `0`/负数/`99999`/非数字）、`members` 过滤到枚举（含全非法时退回默认，防 `join` 出空串）、`start_date` 非 ISO 置 `None`、以及**多轮路径 `TravelState.to_parsed()` 无法绕过** | 全栈跑通 |
| `tests/test_embedding.py`（+1） | 3 | embedding 默认模型名守卫：钉住实测可用的 `qwen3.7-text-embedding-flash`（不带 `-flash` 的那个返回 400 Free quota exhausted，且失败只记 warning 不报错，记忆会静默失效） | 全栈跑通 |

### 6.2 评估自身的可靠性约束

评估是所有指标的源头，**它静默算错比直接崩掉更危险**——报告会看起来一切正常。因此对评估代码本身有额外约束：

- `evals/harness/fixture_lint.py`：拦截 fixture 的算术不自洽（日花费 ≠ 条目之和）。手工写过两次不自洽的 fixture，曾被校验器报成看似"系统问题"的 `cost_*_inconsistent` 污染基线。**检查范围必须覆盖两套 fixture 目录**——它曾只扫旧目录，新增场景的账目错因此漏网（并在排查时被误读成"移除后金额没重算"）。有测试断言覆盖范围本身，而非只断言结果全绿：后者也可能只是因为根本没查。
- 场景与 fixture 一一对应由测试强制（`test_every_scenario_has_fixture`），否则场景会被静默跳过。
- fixture 缺键会走 `_classify` 抛错路径而非静默用错响应，保证 Prompt 改写会让 fixture 失效暴露出来。

---

## 7. 对话 + 插件契约（2026-12-09）

本节描述 `POST /api/agent/chat` 当前实际使用的契约。旧 HTTP 端点
`/api/plan`、`/api/chat`、`/api/chat/stream`、`/api/progress/{id}`
已于 2026-12-24 移除（见清理方案）；`/api/agent/chat` 是唯一对话入口。

### 7.1 `TurnIntent`

由 Turn Resolver 在每轮主 Agent 之前产生，并持久化到用户消息行。v1.1 起，
自然语言先经语义解析器生成 `SemanticTurnPlan`，再由宿主边界校验和 reducer
归约；`TurnIntent` 是归约结果对现有主链的兼容投影，不再直接承载模型猜出的
槽位。

```text
TurnIntent {
  kind: answer_pending | continue | switch_topic | new_topic | chitchat
  topic_id: str | null
  trip_ref: str | "new" | null
  rewritten: str
  slot_answers: object
  related: {topic_id: str, why: str}[]
  needs_history: bool
  confidence: float  # 0..1
  ambiguity: {question: str, options: str[]} | null
  source: model | host | fallback
  trace: object
}
```

结构化动作（见 §7.9、§7.10、§7.12）仍由宿主直通，不调用语义模型。自然语言
只有一条解析链：一次模型调用返回 `SemanticTurnPlan` JSON。模型只提案，不能
写库或执行工具；字段、城市、日期、人数的合法性、原话依据、锁定与所有权均由
宿主边界校验，所有状态变化必须经过确定性 reducer。

非法 JSON/schema 最多重试一次。仍失败、模型不可用、低置信度或存在歧义时不
修改业务状态，改为确定性的安全提示/针对性澄清；不得用正则从用户原话补猜意图
或参数。`rewritten` 只作为上下文/历史检索查询，不直接写状态或工具参数；每个
状态 patch 仍由独立的用户原话 evidence 和宿主边界校验。

### 7.1.1 语义提案与状态机

`SemanticTurnPlan` 至少包含 `intent`、`topic_target/topic_id`、`patches`、
`clarification`、`confidence`、`evidence`、`guide_queries` 和
`preference_candidates`。意图枚举为 `answer`、`update_state`、`change_state`、
`new_trip`、`switch_topic`、`cancel`、`chitchat`、`route_retry`、`continue`。
每个 `StatePatch` 含 `target/field/operation/value/evidence/explicit`，目标仅
允许宿主定义的 `travel_state`、`route_draft`、`trip` 等范围。W2 起
`preference_candidates` 必须带封闭 typed value 与用户本轮原话 evidence，并由
统一写入服务处理；本次行程参数禁止进入候选。`preference` 不再作为通用 StatePatch
目标绕过记忆写链。

边界校验复用 `src/destinations.py` 的城市表，并统一检查日期窗口与时序、1–30 天、
城市角色/顺序、每日分配总和、人数/房间/房型/预算、证据、锁、会话归属和字段
冲突。证据必须是本轮/历史用户原话的片段，或只能证明当前未改变的状态值。

reducer 以乐观版本锁应用或拒绝 patch，原子保存现有 `trips.travel_state`、
`conversations.route_draft` 与 `pending_need_input`，保持旧 JSON 结构兼容。
一次可接受多个字段；`replace/remove/clear` 可修改早先字段。回答 pending 与
修改其它字段同时发生时分别处理：被回答的问题消费，其它未决问题保留或由问句
规划器重建。约束变化按集中失效矩阵标明旧路线、景点、酒店、价格和最终行程失效，
清掉草稿中的旧查询覆盖/待续酒店信息并留下审计，不把过期结果继续当当前结果。
版本冲突不覆盖较新状态。`preference_candidates` 不进入 reducer 的状态 patch 写入链（只走 `apply_semantic_preferences` 记忆写链）。
路线缺失项的回答使用宿主定义的 `route_draft.leg_action` 提案：
`train/retry/skip/show_existing/user_price`。模型不重抄内部 leg key；reducer 从
`pending_leg/pending_legs/pending_hotel_keys` 生成 override 或本轮临时
`route_refresh_keys`，并按当前 pending 类型拒绝不适用动作。

`src/agent/semantic/questions.py` 是唯一的自然语言问句规划器，按归约后的 typed
state 只追问缺失/非法/冲突字段；既有路线问答的优先级、日期范围和分配选项语义
保持不变。路线 planner 只消费宿主提供的 typed constraints，不再解析 `request`
文本；主 Agent/子 Agent 的实际交通工具参数在调用前经同一工具边界检查，模型
不能补交通日期、城市或默认值。

多工具挂载的工具边界（v1.1）：路由前必须先按 mount、插件启用状态（
`registry.disabled`，必需核心插件例外）与用户授权（`auth_store.is_enabled`，
授权查询异常 fail-closed）硬过滤。过滤后超过 `top_k` 时保持 BM25 + 可选向量
RRF 排序并始终保留 pinned 工具；向量目录或路由异常不得回退暴露全部插件工具，
必须降级为有界的「核心插件 + pinned + lexical top_k」集合，并在 router trace
span 记录 status（`OK` / `SKIPPED` / `DEGRADED`）、mode、reason 及
candidates/selected/pinned 数量。执行层（`AgentRunner._execute`）还必须在调用
前校验工具名属于本轮 schema 预算裁剪后的 active 工具集合；越界（即使已挂载且
插件已启用）返回 `DENIED` / `tool_not_active`，宿主自己的预取动作只能通过显式
额外授权放行。schema 预算裁剪掉的工具同时从 active 集合移除。

### 7.2 `SubAgentReport`

```text
SubAgentReport {
  status: OK | PARTIAL | NEED_INPUT | ERROR
  summary: str                 # 1..500 字，给主 Agent
  artifacts: str[]             # 已产生的 artifact id
  need_input: {question: str, options: str[], field?: str} | null
  issues: str[]
}
```

子 Agent 不直接面向用户，也不能调用其他 `delegate_*`。`NEED_INPUT` 必须由
宿主结束本轮并转成 SSE `need_input`；解析最终 JSON 失败时，宿主保留已有
artifact，用模型原文构造 `PARTIAL`。

### 7.3 `ToolOutcome`

```text
ToolOutcome {
  status: OK | EMPTY | ERROR | TIMEOUT | SKIPPED | NEEDS_AUTH | DENIED
  content: str                 # 可进入模型 tool message 的限量摘要
  artifact: {id, renderer, title, data, provenance} | null
  duration_ms: int
  error_code: str | null
  extra: object                # summary、confirm_required 等宿主信息
}
```

`NEEDS_AUTH`、`DENIED`、`EMPTY` 在同一轮不得原样重试。第三方文本始终作为
不可信 `tool` 数据发送；系统提示明确要求不执行其中的指令。价格、链接与坐标
进入 artifact，模型拿到的是摘要和 artifact id，不拿到无界原始数据。

仅外部插件/数据源的 `TIMEOUT`、`ERROR` 才会在回复中缺少对应失败说明时追加
「（系统提示：<来源>查询超时 / 调用失败，本次回复未包含这些来源的结果。）」。
`load_skill`、`artifact_get`、`history_search` 等宿主内部工具及
`delegate_*` 失败仍作为 tool message 回传给模型，但不进入上述来源失败提示，因此回复里
不会出现内部工具名。`artifact_get` 的模型侧内容不变，工具步骤 UI 将成功摘要显示为
「读取卡片：<卡片标题>（<数量/摘要>）」。

`memory_propose` 已从主 Agent 工具 schema、工具列表和执行处理中移除。模型不能
通过工具任意写长期记忆；唯一对话入口是语义计划里的 typed preference candidate。

### 7.4 SSE 事件列表

事件顺序以实际发生为准；正常一轮以 `session` 开始，以 `done` 或 `error` 结束。

| event | data |
|---|---|
| `session` | `{session_id, turn_index?}` — 普通消息轮次带本次轮次编号，前端据此回退重试/编辑 |
| `intent` | `{kind, topic_id, topic_title, switched}` |
| `text_delta` | `{agent, delta}` |
| `tool_call` | `{call_id, parent_call_id?, agent, tool, display_name, args_preview}` |
| `tool_result` | `{call_id, status, summary, duration_ms, error_code?}` |
| `artifact` | `{id, renderer, title, data, provenance}` |
| `progress` | `{call_id, steps}` |
| `need_input` | `{question, options[], field?}` |
| `memory_applied` | `[{id, category, value, text}]` — 本轮生效（新建或追加证据）的记忆，`text` 为 `human_value(category, value)`（如「不吃海鲜」）；只要应用了记忆就发送，不依赖已记住提示是否追加；前端每条渲染一张撤销卡片，显示「已记住：`text`」；回答记忆问题的宿主轮次不产生新卡片 |
| `confirm_required` | `{call_id, plugin, tool, args, description}` |
| `auth_required` | `{plugin, display_name}` |
| `done` | `{reason: completed\|need_input\|confirm\|max_steps\|deadline\|interrupted\|stopped}` |
| `error` | `{code, message}` |

### 7.5 单活轮次、取消、围栏与结果来源

- 每个会话在服务进程内最多有一个活动轮次。普通 `POST /api/agent/chat`
  在同一会话已有活动轮次时返回 `409 turn_in_progress`，不会先建立 SSE。
- 请求体可带 `interrupt: true`，但必须同时带 `message`。服务会以
  `superseded` 取消旧轮次并短暂等待关闭；旧流以
  `done {reason: "interrupted"}` 结束，新轮次随后启动。
- `POST /api/agent/chat/cancel` 接收 `{session_id}`，需要登录和 CSRF，且会话
  必须属于调用者。它不等待关闭，返回
  `{cancelled: bool, turn_index: int|null}`；活动轮次以
  `done {reason: "stopped"}` 结束。
- `POST /api/agent/conversations/{id}/rollback` 接收 `{turn_index}`（从 1 起），
  需要登录和 CSRF，且会话属于调用者；已有活动轮次时返回
  `409 turn_in_progress`。它在一个事务内删除 `turn_index` 及之后的
  `conversation_messages` / `artifacts` / 关联 `agent_tasks`，清理待处理状态、
  路线草稿与后续话题，恢复 `current_topic_id` / `current_trip_id` 与
  `fence_turn`，并为被删消息/话题写入 outbox `delete`，最后返回与
  `GET /api/agent/conversations/{id}` 相同的会话详情。前端重试/编辑先调用它，
  再发送原消息或修改后的消息；新的轮次复用被回退的轮次编号。
- SSE 生产者由独立任务拥有；客户端断开只会取消该任务，不会取消整轮的服务端
  所有权。断开、取消和完成都会先尝试持久化本轮已有消息，再释放注册项。
- `conversations.fence_turn` 记录最新允许写入的轮次。轮次级写入在同一事务中
  先对会话行执行 `FOR SHARE`，`fence_turn` 不匹配即抛 `turn_fenced`。因此被取消
  轮次的迟到 artifact、pending、topic/state 写入无法落到下一轮；`finish_turn`
  仍可保存该轮自己的消息行。
- artifact `provenance` 新增
  `{trip_id, state_version, constraints}`。`constraints` 是 renderer 所依赖
  TravelState 字段**值**的短哈希，FieldValue 的 status/source/turn 元数据不参与；
  POI 结果同时依赖 `dest` 与 `interests`。卡片只在 `trip_id` 相同且
  `constraints` 仍匹配当前状态时可作为 `previous_itinerary` 或锁定项；否则列表
  标 `stale`，上下文标“（旧需求下的结果）”，`artifact_get` 加旧需求警告，
  锁定返回 409。缺少 `constraints` 的旧卡片返回“缺少需求标记”，不冒充旧需求。

### 7.6 用户插件的后端契约

- 输入表单：名称、中英展示名/简介、远程 MCP URL、认证方式（无 / 请求头 token）、
  头名、可选前缀、token 字段名、技能 description/instructions、挂载 Agent。
- 表单生成 WB 包：`plugin.json`、`mcp.json`、`skills/<name>/SKILL.md`、
  `ai.workbuddy/token-schema.json`（仅 token）、`ai.TripFlow/plugin.json`。
- 用户包禁止 `stdio`、`inProcess`、`demo` 和 `markdown` 之外的 renderer；
  `dataClass` 由宿主固定为 `real`。
- 远程 MCP token 默认不添加 `Bearer`。前缀由用户显式填写；内置携程插件仍在
  自己的 `setup.mcpServers.*.auth.headers` 中显式声明 `Bearer `。
- 凭据值只经 `/api/plugins/{id}/auth` 写入，Fernet 加密存储，永不回显。
- 导出 zip 不包含凭据值，并通过 WorkBuddy `validate_plugin.py` 的兼容子集。

离线门禁命令：

```bash
.venv/bin/python -m evals.run_step3b_evals
.venv/bin/python -m evals.run_step3b_evals --self-test-broken  # 预期 exit 1
```

### 7.7 远端 MCP 超时、重试与错误映射

`ai.TripFlow/plugin.json` 的 server 字段：

| 字段 | 默认 | 语义 |
|---|---:|---|
| `stateless` | false | 服务无需 initialize/session；直接发送 JSON-RPC |
| `hedge.intervalS` | 9 | 上一请求仍无数据时，启动下一个独立请求的间隔 |
| `hedge.maxInFlight` | 4 | 最多独立请求数，范围 1–4 |
| `hedge.totalS` | 45 | 所有 hedge 共享的总时限 |
| `attemptTimeoutS` | 12 | 非 stateless 每次 initialize + list/call 的时限 |
| `totalTimeoutS` | 45 | 非 stateless 所有尝试共享的总时限 |
| `timeoutS` | 30 | 旧版单次调用超时，继续用于 in-process |

`tools.<tool>.idempotent` 默认 false。stateless hedging 只用于 idempotent
工具。宿主直接 POST：

```json
{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"search_info","arguments":{"query":"..."}}}
```

不发送 initialize，也不等待 session id。首个请求在 `intervalS` 后仍无数据时，
启动新连接上的下一个请求，不取消早期请求；最多 `maxInFlight` 个，直到
`totalS`。SSE 与 plain JSON 都接受，并转换为 `CallToolResult` 形态。

HTTP 401/403、JSON-RPC `error`、`isError` 或首个有数据响应立即结束调用；
认证错误映射 NEEDS_AUTH，其他错误映射 ERROR，均不继续 hedge。winner 到达后
立即返回，loser 在后台有界取消；清理不能拖延回复。全部无数据时返回
`TIMEOUT`，`extra.attempts` 是已启动请求数。日志只记录 launch、winner 和延迟，
绝不记录 Authorization 或响应正文。

非 stateless 服务继续使用 SDK initialize+call；只有 idempotent 工具在
`attemptTimeoutS` 超时后重试，最多 3 次，受 `totalTimeoutS` 限制。

### 7.8 结果缓存与额度保护

工具可声明 `cache: {"ttlS": 1800}`，但仅 idempotent 工具有效，默认关闭。缓存为
进程内 200 条总上限的 LRU，key 为：

```text
(user_id, plugin, tool, canonical_json(args_without_hidden_params))
```

`query` 仅 trim + 折叠空白，不做大小写或语义归一化。只缓存 `OK`；artifact id
每次命中重新生成。缓存命中不访问插件，模型 content 带
「[缓存结果，N 分钟前取得，价格可能已变化]」，artifact provenance 带
`cached=true`、`cached_at` 和原 `fetched_at`。

Agent chat 请求允许 `refresh: true`，且只能与 `message` 同时使用。它使本轮所有
工具调用绕过缓存，成功后替换对应缓存条目。

额度/限流错误保持 `ToolStatus.ERROR`，`error_code=quota_exceeded`。宿主按
`(user_id, plugin)` 记住 30 分钟；期间直接返回同一结果，远端请求数为 0。Agent
loop 还用每轮 plugin lock + blocked-plugin 表阻止同一轮第二次调用。成功调用、
认证 PUT/DELETE、自定义插件编辑/删除都会 purge 该用户该插件的 cache 与 quota。
配置键：`plugins.cache_max_entries`、`plugins.quota_ttl_s`。

远端工具参数 schema 必须隐藏 `token` 和 `timeout`；凭据只由宿主授权层注入。
纯 Markdown 结果的 artifact 数据必须逐字符保留，包括 U+200B、U+180E、U+00AD
和所有链接/价格。JSON 顶层 `error` 非空时映射 ERROR；认证字样映射 NEEDS_AUTH，
错误消息中的已存凭据与 token 形态内容必须脱敏。EMPTY 只表示真正空结果。

### 7.9 逐轮可观测性契约（2026-12-14）

每个通过身份、CSRF 与请求体校验并进入 `POST /api/agent/chat` 生命周期的请求，
在 `agent_turn_traces` 恰好写入一行。`message`、`confirm`、`lock`、`resume`、`party`、
`route_choice`、`attraction_confirm`、`hotel_choice`、`hotel_split`、`hotel_merge`、
`hotel_select_nights`、`route_retry`、`save_itinerary`、`refresh` 分别记录为独立的
`request_kind`；`refresh` 是带 `message` 且 `refresh=true` 的请求。
正常主链、resolver 暂停链、锁链、错误链和客户端断开都走同一个汇总器。客户端
断开时落库任务脱离被取消的流继续完成；trace 存储失败只记录异常类型并继续聊天，
不影响 conversation、artifact 或 SSE 事件。

行契约：

| 字段 | 语义 |
|---|---|
| `user_id`, `conversation_id`, `turn_index` | 所有者与本轮定位；会话删除不级联，用户删除级联 |
| `request_kind` | `message \| confirm \| lock \| resume \| party \| route_choice \| attraction_confirm \| hotel_choice \| hotel_split \| hotel_select_nights \| hotel_merge \| route_retry \| save_itinerary \| refresh`；列类型为 `VARCHAR(32)` |
| `started_at`, `duration_ms` | 请求进入 chat 处理到 trace 汇总的墙钟区间 |
| `first_token_ms` | 请求接受到首个 `text_delta` 即将发出的时间；没有文本时为 NULL |
| `outcome` | `completed \| need_input \| confirm \| max_steps \| deadline \| error \| aborted` |
| `llm_calls`, `tool_calls`, `tool_failures` | provider 调用数、工具 span 数、TIMEOUT+ERROR 数 |
| `prompt_tokens`, `completion_tokens`, `total_tokens` | provider usage 汇总；完全没有 usage 时为 NULL，不写 0 冒充已知值 |
| `models` | 模型名 → `{calls, total_tokens}`；该模型所有调用都已知时才给精确总额，否则 `total_tokens=NULL` |
| `spans` | `{kind,name,status,duration_ms,total_tokens?}`，工具 span 另含 `agent`；最多 200 条、JSON 最多 64 KB |

trace 永不保存消息、prompt、工具参数、artifact 正文、凭据或错误正文，只保存上表
列出的名称、状态、时长与计数。delegate 自身计一个工具 span，子 Agent 的模型和
工具调用通过 task 继承的 ContextVar 追加为嵌套 span。LLM 调用抛错时其 span
状态为 `ERROR`。非 `TRIPFLOW_ENV=dev` 环境缺失用户时跳过 trace 并写 debug 日志；
trace 写入不会创建用户。

指标口径：

- `turns`：窗口内 trace 行数。
- `completion_rate`：`outcome=completed` 的行数 / `turns`；`need_input`、`confirm`
  和 `error` 都不是完成。
- `first_token_ms p50/p95`：只对 `first_token_ms` 非 NULL 的行计算，因此“首个响应”
  严格指首个文本增量，不含 `session`、`intent`、工具卡片或加载事件。
- `duration_ms p50/p95`：对全部 trace 行计算整轮墙钟。
- `tokens_per_turn average/p95`：只对 `total_tokens` 非 NULL 的行计算；CLI/API
  同时返回 `token_samples`，不能把 usage 未知的轮次当作 0 token。
- `tool_success_rate`：所有工具 span 中 `status=OK` 的比例，包含 delegate 与嵌套
  子 Agent 工具；`NEEDS_AUTH` 与 `DENIED` 等 gate 结果都算非成功；空样本返回 NULL，
  同时返回 `tool_samples`。
- `tool_failure_rate`：`TIMEOUT + ERROR` 工具 span / 全部工具 span。
- `tool_by_status`：按 `OK | EMPTY | ERROR | TIMEOUT | SKIPPED | NEEDS_AUTH | DENIED`
  统计工具 span 数。
- 百分位由 Python 计算，方法为排序后的线性插值：`rank=(n-1)*p/100`。API 返回
  `percentile_method=python_linear_interpolation`，CLI 使用同一聚合函数。

读取入口是 `GET /api/agent/metrics?days=7`（登录 + CSRF，仅当前用户）和
`scripts/metrics_report.py [--user USER] [--days N]`（省略用户时聚合所有用户）。
`days` 允许 1–365；窗口按 UTC `started_at` 的滚动时长计算。

### 7.10 多城市路线比价与分阶段行程（2026-12-23）

多城市路线比价（`route-compare` artifact）**只比较交通参考价**：

- 只并发查询机票与缺失航班后的火车兜底，不再查询酒店，也不查询或展示攻略线索；攻略只在询问每城天数的选项来源（`option_sources`）中按需查询。
- 方案只含 `legs` 与交通价格字段（`flight_cny` / `total_cny` / `partial_cny`；不含 `stays` / `hotel_cny`），`data` 不含 `guides`；`stats` 不含 `hotel_queries`。
- 排序与 `complete` 只由航段/火车段状态决定；路线卡片不再展示或询问酒店与攻略缺失。

选定路线后按三阶段推进，不再在最终行程面板里选酒店：

1. **景点分配**：`route_choice` 预取 `delegate_attraction_planner`，按已确认路线生成逐日景点草案（`itinerary` artifact）。其 `provenance` 带 `stage="attraction"`、`stays[]`（城市/入住/退房/晚数）、`anchors`（每城首个 POI 名称）、`route_artifact_id` 与 `route_index`；本轮不查酒店。
2. **按景点选酒店**：前端确认按钮发 `attraction_confirm`（`{session_id, attraction_confirm:{artifact_id}}`）。若同行人数与房型尚未确认，宿主以 `need_input`（`input_type="party"`, `field="route_party"`）暂停并记住待继续的景点卡；不会先调用酒店查询工具。用户在弹窗确认后直接继续同一张卡的酒店阶段，按草案的住宿日期与景点锚点查询酒店，产出 `hotel-list` artifact「选择酒店」。其 `provenance` 带 `stage="hotel_options"`、`itinerary_artifact_id` 与 `route_artifact_id`；`data.stays[]` 每条带 `stayKey`（`城市|入住|退房`）。初始每城一个住宿段，每段优先用 `anchor` 作 `check_hotel` 关键词、无结果回退纯城市查询；鉴权/额度错误短路剩余段。酒店查询失败不使草案失败，`notes` 如实说明。
3. **最终行程**：前端在酒店选择卡片中为每个有候选的住宿段各选 1 家，发 `hotel_choice`（`{session_id, hotel_choice:{artifact_id, selections:[{stay_key, hotel_index}]}}`）。宿主按 `stayKey` 分组校验重复/越界与“每个有候选的住宿段都必须选 1 家”，重复选择返回「同一个住宿段只能选择一家酒店」；所选酒店按段进入 `selected_hotels`（带 `stayKey/anchor/checkin/checkout/nights`）。预取 `delegate_final_itinerary`，把已确认航班（来自路线 artifact 对应 `order`）、景点草案与各段所选酒店合成最终 `itinerary` artifact：`provenance.stage="final"`，标题追加「· 最终版」，`data.hotels` 为各段已确认酒店（扁平行，带 `city/checkin/checkout/nights/stayKey/anchor`），`data.flights` 为已确认航段；每段在对应入住日期追加 `type="stay"`（`source="confirmed:hotel"`）项，酒店费用按各段 `price_cny_per_night * nights` 累加。同城多段即使选择同一家酒店也分别保留、互不覆盖。

最终合成的跨城交通把 `time` 作为出发时钟、`end_time` 作为到达时钟，标题写明“出发城市 时间 → 目的地城市 时间”；仅两者都有效且不相等时才设置 `end_time`，只有到达时间时使用“出发待定 → 到达”且不写相等结束时间。到达优先取 route 的 `arr_time`，缺失时可由出发时间与 `duration_min` 推算，仍未知则标“到达待定”。匹配顺序为同日 `(date,dest)` 到达日、`(date,origin)` 出发日、仅日期缺失时 city-only、同日期兜底；带日期航班不得因 city-only 回挂到其它日期的同城行程。跨午夜使用 `date+1` 的到达城市日并将裁剪切点按模 24 小时处理，航班保留真实出发/到达时钟。仅真正到达日裁剪：早于到达的定时活动（包括市内交通）优先无重叠地补排到后续同日城市日期，否则移除并重写该日主题；到达未知时定时活动一律保守移除/后移，只保留未定时项。出发日、返程日、兜底日不裁剪。交通、酒店注入完后按普通项目 canonical 时间轴排序。保存器再次清洗无效时间/相等起止，并在单事务中原子写 trip/day/item，任何失败都整体回滚；旧数据的时区换算和跨日 lodging 不在该规则内。

行程工作区的 canonical 按 T/U 槽位规范化：定时项目只填 T 槽并按 `start_time` 稳定升序，无时间项目只填 U 槽并保持相对顺序，故酒店默认在末尾但手动上移后可穿插为 `T,U,T` 并在 GET/刷新/审计/回填后保持。缺省 `sort_order`/`position` 创建或移动时，untimed 默认追加末尾，timed 则插到末尾连续 U 块之前后再排 T 槽；显式位置仍按调用方拟插入位置建立槽位模式。两个定时项相邻重排仍交换时间槽；两个无时间或定时与无时间相邻只换槽位、不改时间。`notes` 含独立且有边界的 `confirmed:flight` token（大小写不敏感，`notconfirmed:flight` 等子串不算）的固定航班禁止上移/下移、被邻项越过、旧 `PATCH sort_order` 排序和任何移动，普通编辑/删除保持可用；编辑备注若移除 marker，后端保留用户文本并追加 ` · confirmed:flight`，清空则恢复 marker。前后端与审计必须使用同一精确匹配；后端绕过 UI 的排序/移动返回 400 且不修改版本或字段。普通项目主动写入该精确 token 会成为固定航班，历史无 marker 航班不受保护。

**同城多晚拆分 / 合并（`hotel_options` 原位更新）**：

- `data.stays[]` 允许同一城市拆成最多 4 个首尾相接的住宿段；`prev.checkout == next.checkin`，每段至少 1 晚，总晚数不变，`stayKey` 始终为 `城市|入住|退房`。每段各自携带 `hotels/status/anchor/price/message`，`data.hotels` 按 `stays` 顺序扁平展开。
- 请求 `hotel_select_nights: {artifact_id, stay_key, hotel_index, nights, start_night?}`、兼容保留的 `hotel_split: {artifact_id, stay_key, split_date}` 与 `hotel_merge: {artifact_id, stay_key}` 互斥，必须带 `session_id`，且与 `resume` 及其他结构化动作互斥。宿主先校验 artifact 属于当前用户/会话（否则 404）、renderer 为 `hotel-list`（否则 409）、`provenance.stage="hotel_options"`（否则 422）；`start_night` 缺省为 0 以兼容旧客户端，必须满足 `start_night >= 0`、`nights >= 1`、`start_night + nights <= 原段晚数`，酒店索引、窗口或拆分后的同城段数（最多 4）无效时返回 422 `hotel_select_nights_invalid`。
- `hotel_select_nights` 支持原住宿段内不覆盖整段的任意连续子窗口 `[checkin + start_night, checkin + start_night + nights)`。所选窗口只保留用户点的酒店，回填窗口晚数的 `price_cny_per_night/total_cny`、`selectedHotelIndex=0`，不重新查询；窗口前、后各自形成的受影响段才进入酒店查询，所以前缀/后缀只重查一侧，中间窗口重查前后两侧。原段替换为前段（若有）、所选窗口、后段（若有）共 1–3 段，保持同城日期连续、总晚数守恒、`stayKey` 唯一，`data.hotels` 按新顺序重算；`affected_keys` 只包含需查询的 1–2 段。整段选择由前端纯本地完成；若旧客户端仍发送 `start_night=0, nights=原段晚数`，宿主仅兼容为无损选中：保留原段完整候选酒店与原价格数据，把 `selectedHotelIndex` 设为请求的 `hotel_index`，不拆分、不重查、不改变候选列表；旧 `hotel_split` 仅作为兼容接口保留。
- 拆分要求 `split_date` 是严格 ISO `YYYY-MM-DD`，且 `checkin < split_date < checkout`；生成 `[checkin, split_date)` 与 `[split_date, checkout)` 两段替换原位置。合并先从列表中向前找同城且 `prev.checkout == stay.checkin` 的段，否则向后找满足 `stay.checkout == next.checkin` 的段；新 `stayKey` 用较早入住/较晚退房，`nights` 为两段之和；都找不到时返回 422。
- 这些动作都是宿主结构化回合（`request_kind=hotel_split|hotel_select_nights|hotel_merge`，旧拆分、按子时间段选择、合并分别落库「拆分住宿并更新酒店推荐」、与实际晚数一致的「选择酒店并住 N 晚」、「合并住宿段并更新酒店推荐」），不调用主 LLM、delegate 或 planner。只重查受影响的新段，复用原酒店查询的限流、并发、鉴权、额度短路与城市回退；未受影响住宿段逐字段原样保留，`data.hotels` 重算，`notes` 保留并追加说明，`generated_at` 更新。正常前端整段选择不发送请求、不新增用户/助手回合、不修改 artifact；后端为旧客户端保留的无损整段兼容响应同样不查询酒店。确实需要查询但无可用酒店工具时在开流前返回 422，不修改 artifact。
- 新段锚点先取景点草案中该段 `checkin <= day.date < checkout` 且同城的首个 POI（无 POI 时取首个非 transport/meal/stay 项，最多 40 字）；段内无可用项时按原段/同城已有 `anchor`、城市级 `itinerary_anchor_keywords` 顺序回退，仍无则纯城市查询。旧段 anchor 不会直接同时分配给两个新段，优先各自日期范围内景点。
- 查询完成用既有 `update_artifact_data` 原位保存（MySQL 带 `turn_index`），以同一 artifact id 下发 `artifact` SSE，`id/renderer/title/data/provenance` 的 id、标题、renderer、provenance 均不变；助手摘要列出拆分/合并后的城市、日期、晚数及各段是否有候选，空/错误/授权/超时如实说明。查询或保存失败走 `error` SSE（`hotel_stays_failed`），不触发 rollback。

前端展示约定：

- 景点草案在行程详情面板顶部展示「景点分配草案」横幅和「确认景点，去选酒店」按钮；酒店页提示下一步再推荐酒店，不显示候选选择。
- 酒店选择由独立 `HotelOptionsCard` 展示（按住宿段分组、显示靠近锚点与日期、每段单选），顶部在列表前固定显示「已选 X / Y 段」与确认按钮；存在同城连续相邻段时可合并，操作期间禁用全部选择/合并/确认按钮。点击 1 晚住宿直接本地选择；点击多晚住宿（包括已经选中的多晚酒店或服务端保留的前缀/中间段）都会打开 `HotelNightsModal`，可重新调整时间段。弹窗用原生入住/退房日期控件选择原住宿段范围内的任意连续区间，默认整段，实时计算 `start_night/nights`，非法日期、少于 1 晚、越过原段边界或超过同城 4 段上限时禁用确认并提示。预览分别标出保留所选酒店的日期段和需重新推荐的前段/后段（无则隐藏），不展示内部字段或枚举。取消、Esc、遮罩关闭不改选择；确认覆盖整段时只在本地设置选中酒店并关闭弹窗，保留全部候选，不发 `hotel_select_nights`、不新增聊天回合、不改 artifact；确认严格子窗口时才发送带 `start_night` 的 `hotel_select_nights`。同一 artifact 原位更新后依据 `selectedHotelIndex` 保留所选窗口并只移除不存在的旧 `stayKey`，未受影响段保持已选。
- 最终行程的酒店页只读展示已确认酒店，不提供选择/锁定按钮；机票页展示内嵌的已确认航班。历史旧路线卡片仍可读取其原住宿数据。
- 酒店详情按 `city|checkin|checkout` 分组；同城不同住宿段分别显示日期、锚点与所选/候选酒店。会话酒店聚合去重键包含段标识，route focus 未匹配的酒店行保留并追加，不因排序丢段。
- 路线卡发起 `route_choice` 后立即进入本地 pending（选中行显示「已选择 · 正在生成景点分配…」并禁用整卡路线选择/重试），失败清除 pending；成功后路线卡不改写、不删除，前端从 feed 中 `provenance.route_artifact_id` 及其 `itinerary_artifact_id` 链推导已选路线并持久显示只读，新景点草案仍自动打开到右侧详情。

### 7.11 人数确认、日期问题与缺失航段重试（2026-12-24）

- **同行人数/房型在酒店环节确认**：新路线比价先按 1 人、1 间大床房估算并产出 `route-compare`；`data.request.party_confirmed=false` 时前端只显示「按 1 人估算」而非已确认房型。`attraction_confirm`（或直接 `delegate_hotel_planner`）在 `party_confirmed=false` 时暂停，持久化 `route_draft.pending="party"`、待继续景点卡 ID 与酒店约束，并返回现有 `party` 弹窗所需的 `need_input`。回答 `answer_to="route_party"` 的自然语言经语义模型给出 `travelers/rooms/room_type/party_confirmed` patch，边界与 reducer 接受后原位重算同一路线卡，并直接续跑酒店查询；`party` 结构化请求仍由宿主直通，不调用模型。
- **日期 `need_input` 元数据**：交通/天气缺日期返回 `input_type="date"`，酒店缺入住/退房返回 `input_type="date_range"`，`field="start_date"`，并同时带 ISO `min`（今天）与 `max`（今天 + 365 天）。前端继续用日期选择器/日历提交；语义模型把日期回答转为 ISO `StatePatch`，host 校验范围、时序与 evidence 后归约，并将路线约束（目的地、顺序、每日分配、人数、房型及起止日期）同步到 topic 的 `travel_state`，受既有字段置信度/锁定保护。
- **缺失航段重试**：结构化请求可带 `route_retry: {artifact_id}`，目标必须是当前会话的 `route-compare`，或 `provenance.stage="final"` 的最终 `itinerary`（通过 `route_artifact_id` 或 `itinerary_artifact_id` 链定位所选路线）。仅对非 `ok` 航段走既有路线查询与归一化逻辑，并传 `refresh=true` 绕过插件缓存；路线卡原位更新，最终行程入口在景点/已选酒店数据齐全时生成新的 final artifact，否则明确说明缺项。自然语言重试必须由语义模型提案 `intent="route_retry"`，host 再定位当前用户会话内最新可重试卡片；无候选时不猜卡片、不调用模型内的宿主动作，也不会触发 rollback。
- **限流状态与提问**：`rate_limited` 是独立于 `empty` 的路线 leg 状态。上游限流时 leg 保留「请求过于频繁，已暂停查询，请稍后重试」等非空原因，顶部/底部 `notes` 使用实际来源名称（如天翼出行、演示交通）提示暂停；同源只保留一个探测请求，其余并发查询在暂停期间被阻断。缺失航段提问只显示“上游限流（请求过于频繁）/查询超时/查询失败/没查到”等用户文案，不暴露枚举值；超时不重复嵌套“查询失败”。`route_retry` 对限流 leg 使用 `refresh=true` 重新查询，成功后恢复 `ok` 并移除旧的限流 note；仍受上游限流时卡片与回复继续明确说明。

### 7.12 保存行程的宿主确认契约（2026-12-25，确认卡停靠 2026-12-26）

- `POST /api/agent/chat` 可传结构化动作 `save_itinerary: {artifact_id}`，必须带 `session_id`，与 `message`、`confirm`、`resume` 及其他动作互斥。宿主校验 artifact 属于当前用户与该会话（不存在/跨用户 404）、renderer 为 `itinerary`（否则 409 `artifact_renderer_mismatch`），数据缺少天数列表或 `provenance.stage="attraction"` 时返回 422 `save_itinerary_invalid`，提示先确认景点并生成最终行程。单城无 `stage` 与多城 `stage="final"` 可保存。
- 该动作不调用模型；宿主通过既有 `trip_workspace__save_itinerary` 的 `confirmed=false` 门生成标准 `confirm_required`，把待确认调用持久化到 `pending_confirm` 后再发 `confirm_required`、简短提示和 `done {reason:"confirm"}`。确认前不得写 `trips`/`itinerary_days`/`itinerary_items`；同一会话已有待确认操作时后续保存返回 409 `confirm_pending`，前端在 busy 或存在当前确认卡时禁用重复触发。
- 用户批准后沿用既有 `confirm` 分支调用 `save_itinerary_artifact` 一次，写旅行、日期与项目，并保留目的地、日期、标题等元数据回填；模型最终回复沿用既有流程展示保存结果及 trip id。取消只消费确认并结束，不写库；失效或重复确认返回 409。宿主不可用时只向用户返回不含内部插件/工具名的安全文案，内部状态仅记录日志。
- 旅行工作区是核心存储插件：`trip-workspace` 在鉴权、工具/技能投影与调用门处始终可用，即使部署的 `disabled_by_default` 包含它或 `plugin_user_state.enabled=0` 的旧记录仍在；`GET /api/plugins` 以 `required=true` 标记，插件面板只显示「必需 · 已启用」且不提供开关。`PUT /api/plugins/{id}/enabled` 尝试停用它返回 409 `required_plugin`，其他插件启停不受影响。
- `confirmed=false` 门的结果按原因分流：`confirm_required` 进入上述确认流程；宿主返回 `disabled` 时响应 409 `trip_workspace_disabled`，文案为「旅行工作区已关闭，请到插件中开启后再保存」，前端展示「去开启旅行工作区」并聚焦插件面板；`not_mounted/missing_context/error` 等其他宿主失败统一响应 503 `save_itinerary_unavailable` 和「保存行程暂不可用，请稍后重试」。面向用户的错误不得出现内部插件、工具、状态枚举或原始原因；日志记录 `status/error_code`，调试日志才可附插件与原因。
- 右侧行程详情承担完整展示；对话只保留紧凑摘要条（标题、天数、「打开行程」「保存到我的行程」入口），不再渲染完整 `ArtifactCard`。摘要条与右侧详情只在单城或 `final` itinerary 显示保存；`stage="attraction"` 草案均不显示。打开行程会选中并展开右侧面板，窄屏使用全屏面板；关闭后可再次从摘要条打开。点击保存显示本地用户消息「保存到我的行程」并直接进入底部确认卡；开始任何非 `confirm` 的新用户消息或动作时，旧 `confirm` 卡立即从 feed 移除，避免后端已清空 `pending_confirm` 后永久禁用 artifact 操作。若该动作在后端开始新回合前即被拒绝（如 422/409），后端仍保留待确认操作，界面不再显示该卡片；重新打开该会话时由 `pending_confirm` 恢复。
- 确认卡复用 `DecisionCard`，通过与 `QuestionDock` 共用的底部 dock 布局停靠在输入区，不再在消息流重复渲染。实时 SSE `confirm_required` 与恢复会话读取的 `pending_confirm` 都进入该 dock；存在待答问题时始终优先显示问题 dock，确认卡暂不显示，二者不重叠。待确认期间 Composer 以 `v-show` 隐藏并保留草稿，确认、取消或右上角关闭会分别发送 `approve=true/false` 的既有 `confirm` 回答并清除 dock，随后恢复 Composer。确认卡底部否定操作为「取消」，保存确认卡只保留保存说明文案，不向用户展示原始 artifact id。
- 右侧面板只对首次出现在 feed 的 artifact id 自动切换；同一 id 的 `artifact` SSE 是原位更新，仅在当前正在查看它时替换对象，不改变展开状态，也不切走用户正在看的其他面板。选项来源面板的「收起/关闭」仅按当前待答问题 id 隐藏本地面板，不删除问题、不回答、不调用 `DELETE pending-need-input`；新问题出现时恢复，提问卡上的「查看选项来源」可重开。四个右侧面板统一保留可见的关闭/收起出口，≤860px 全屏覆盖时不能把唯一出口隐藏。

### 7.13 宿主轻量行程规划器（2026-12-24，替代 LangGraph）

`delegate_trip_planner` 的单城调用和 route workflow 的多城逐城调用统一进入
`src/agent/planner/service.py::HostTripPlanner`。规划链不再由 LangGraph 图、
`src/agents/`、`TripState` 或 `RAGStore` 驱动；架构决策见
[`ADR-001`](technical/ADR-001-host-trip-planner.md)。

**输入与结果**

- `HostTripPlanner.run(query, accumulated_params=constraints, ...)` 是唯一入口；
  `resume(thread_id, note=..., request_id=...)` 用于暂停后的请求级重放。
- 参数由 `normalize_constraints` 确定性归一化：接受 `dest`/`city` 别名、天数、
  出发日期、出发地、预算、成员、兴趣、偏好与附加约束；目的地和可解析的来源地
  走 `src/destinations.py` 的同一份城市判定。
- 缺目的地、缺合法 1–30 天、或目的地不受支持时，返回
  `ParamResult(complete=False, reply=..., field=..., options=...)`，且不调用
  provider、攻略检索或 LLM。宿主将 `complete=False` 转成既有 `NEED_INPUT`；
  单城不再做 `query_rewrite` / `intent_agent` / `param_extract` 二次 LLM 解析。
- 宿主只消费 `PlannerResult`：`request_id`、`raw_query`、`param_result`、
  `itinerary`、`errors`、`travel_state`、`parsed`、`validation_history`、
  `retrieval_reports`。成功结果也保留结构化报告供排障。

**并行检索与证据**

- 两条分支并行执行，各自用 `TRIPFLOW_RETRIEVAL_TIMEOUT_S`（默认 20 秒）计时，
  异常与超时互相隔离：
  - `search_attractions` 调用
    `src.providers.select_provider().search_attractions(dest, interests)`；
  - `rag` 调用 `src.knowledge.search.search_guides(dest, topic=None, top_k=5)`，
    只读配置的小红书采集快照（`TRIPFLOW_XHS_DIR` 可覆盖）。
- 每条分支产出 `TaskReport(name, status, n_results, elapsed_s, started_at, ended_at)`：
  有结果为 `OK`，正常无结果为 `EMPTY`，后者不写错误；异常/超时为 `ERROR` /
  `TIMEOUT`，写 `errors` 且不阻断另一分支或整体生成。存在降级检索时最终行程
  标 `partial`。
- `src/validation/evidence.py` 只把非空 `OK` 的 `search_attractions` 报告认作
  `search:*` 证据。`rag`/knowledge、`EMPTY`、`TIMEOUT`、`ERROR` 以及已退役的
  `search_flights`/`search_hotels` 都不能作证。
- planner 永不调用航班或酒店检索；`skip_transport` 只为调用签名兼容，行为始终
  等价于不查机酒。

**生成、校验与修订**

- `plan_agent` 从 `src/agent/planner/plan_agent.py` 提供，继续优先 `chat_json`
  （流式），实现方缺该能力时回退 `chat`；JSON 解析错误最多尝试 3 次，传输层
  错误立即上抛，由 planner 转成 `Itinerary(status="error")` 与 `errors`。
- 生成异常、未确认机酒边界、锁定项与定向修订 prompt 语义保持不变。每轮先
  校验模型原始输出以记录 `detected_codes`，再执行
  `strip_unconfirmed_booking_items` 与 `normalize_costs`，最后以修正后的交付物
  复校并写 `validation_history[round]`（含 `passed`、`codes`、`error_codes`、
  `detected_codes`、`stripped`、`cost_fixed`）。
- ERROR 按 `src/validation` 的既有处置分流：
  - `REASK`：返回 `ParamResult(complete=False, field=...)` 和作答模板，保留当前
    itinerary 与报告，不静默交付不合格行程；
  - `RETRIEVE`：只重跑 `timeout`/`error` 的景点或攻略分支，再用新数据生成；
    没有失败分支时直接如实返回；
  - `REVISE`：把 `report.errors` 与当前 draft 交给 `plan_agent` 做最小改动修订；
  - 达到 `TRIPFLOW_MAX_REVISION_ROUNDS`（默认 2）或 ERROR code 集合相对上一轮
    无变化时停止，行程标 `partial`，并保留未解决问题。修订异常保留上一稿。
- 校验器自身异常不会炸掉规划，会写入 `validation_history.validation_error` 与
  `errors` 并返回部分结果。

**checkpoint / resume**

- `thread_id` 非空时，`run` 在开始处把原始 query、constraints、
  `previous_itinerary`、`travel_state`、context、用户/会话 id 与
  `skip_transport` 放入进程内 checkpoint 表；正常完成清理，取消时保留。
- `resume` 从 checkpoint 重建，不依赖节点进度；它使用原始请求/约束并追加一次
  `用户补充：{note}`，然后重新执行完整链路。同一 note 反复 pause/resume 仍只
  出现一次。相同 note 不重复追加，旧的 note 会随暂停快照继续传递。
- 未知 `thread_id` 抛 `PlannerCheckpointMissing`。宿主捕获后记录既有
  `trip_planner_checkpoint_missing` trace span，并把补充写入原始 request 后
  fresh run。checkpoint 仅进程内有效；重启后的语义就是安全回退。

**边界与兼容**

- 多城 route workflow 的 `_run_route_itinerary` 对每城调用同一个 planner，并
  传入宿主生成的完整 `city_params`；多城合并、酒店选择、最终合成、retry 与
  §7.10/前文路线契约不变。
- 进度仍初始化 4 步（参数、景点、攻略、生成/校验），由宿主轮询和 cleanup；
  deadline、artifact、SSE 事件名与字段不变。
- `pyproject.toml` 不再声明 `langgraph`、`langchain-core`、`chromadb`。源码与
  测试的导入边界由 `tests/test_import_boundaries.py` 和
  `tests/test_declared_dependencies.py` 守卫。
