# TripFlow M0 产品边界清点（机酒/预算假设）

> **文档定位**：M0 工作项 ③ 的交付物——清点 `TravelStage`、`plan_tasks()`、`SEARCH_BRANCHES`、validation codes 中的机酒/预算假设，标出**兼容**与**待退役**。
>
> **创建日期**：2026-11-04
> **依据**：[TripFlow_MultiAgent_Travel_Planning_Roadmap.md](../roadmaps/TripFlow_MultiAgent_Travel_Planning_Roadmap.md) §6.2、§10
> **性质**：清点与分类，**不含代码改动**。
>
> **产品边界（新路线）**：不提供机票/酒店搜索、预订、价格或预算规划；已预订机酒仅作为用户提供的行程约束。已存在的 Mock 机酒数据只可用于历史兼容测试，不得作为面向用户的真实推荐，MVP 规划不依赖它们。

---

## 0. 结论速览

| 分类 | 对象 | 处置 |
|---|---|---|
| **待退役** | `TravelStage.BOOKING`（"准备订机酒，还在比价"） | 新路线无此阶段；改为由锁定项表达"已订/未订" |
| **待退役** | flights / hotels 检索分支（图节点、provider、mock 数据） | 主流程移除；保留为历史兼容测试入口 |
| **待退役** | `budget_cny` 全链路（解析、提示词、校验、前端、API） | 移出产品目标；schema 兼容保留、不再对用户宣称 |
| **已重定义** | `SEARCH_BRANCHES`（来源核验的证据源集合） | 改为**按数据类别**定义并移入 `src/retrieval.py`；机酒移出证据集合但保留类别映射。见 §3.1 |
| **可复用** | 阶段路由骨架、fan-out/fan-in 并发闸门、超时与失败隔离、`TaskOutcome` 五态、失败分流、来源核验、eval 骨架 | 新路线 §6.1 明确继续使用 |
| **需扩展** | `TravelState` → `TripBrief`、`ParsedConstraint`/`DayPlan`/`PlanItem` → 多城市模型、会话暂停/恢复 | M1/M3/M4 |
| **违反新边界（已修）** | planner 在机酒分支 `EMPTY` 时仍写出虚构航班/酒店 | **不是数据缺口，是协议违反**——三层修复见 §5.1；两口径自身缺陷见 §5.2 |
| **违反新边界（已修）** | "不去东京了，改去大阪"被 `is_cancellation` 判为取消旅行，整轮静默丢弃 | **不是能力缺失，是误判**——判据改为"否定对象"，见 §5.5.1；独立于 M5 |
| **不可见（已修）** | 澄清路径在离线评估中无法回放（缺 `parse` marker） | 补登记 + 覆盖测试，见 §4.5.1 |
| **不可见（未修）** | 澄清内容写进日志、未走用户通道；用户只收到无信息量套话 | M1 目标；已加观测与报告列，见 §4.5.2 |

---

## 1. `TravelStage` 中的机酒假设

**定义**：`src/state/travel_state.py:30-34`

| 阶段 | 现值 | 新路线处置 |
|---|---|---|
| `EXPLORING` | 还在看去哪儿、什么季节 | 保留（对应"城市未确定"） |
| `RESEARCHING` | 已定目的地，在做攻略 | 保留 |
| `BOOKING` | **准备订机酒，还在比价** | **退役**——新 §6.2："不将 BOOKING 作为当前主产品阶段" |
| `BOOKED` | 机酒已订，开始排具体行程 | 保留语义，但收窄为"用户提供的锁定约束" |
| `UNKNOWN` | 无法判断 | 保留 |

**`BOOKING` 的全部落点（9 处，退役必须逐处处理）**：

- `src/state/travel_state.py:32` — 枚举定义
- `src/state/stage_router.py:30-35` — `_BOOKING_PATTERNS`（4 条正则：准备订 / 比价查 / 还没订 / 要不要订）
- `src/state/stage_router.py:110-112` — 路由分支，命中即返回 `BOOKING`，置信度 0.8
- `src/retrieval.py:86` — `plan_tasks()` 文档字符串中的阶段语义
- `tests/test_stage_router.py:51,121,122` — 3 处断言命中 `BOOKING`
- `tests/test_retrieval_parallel.py:88` — 断言 `BOOKING` 阶段产出 4 个任务

**关键设计张力**：`_BOOKING_PATTERNS` 里的 `(还没订|没订|未订)` 是**否定式**匹配——用户说"酒店还没订"被路由到 `BOOKING`（准备订）。新路线里这句话的含义是"住宿约束未知"，属于 §2.1 的"机酒未订或暂未提供"，应落到**状态字段**而非阶段。**退役 `BOOKING` 不是删除枚举值那么简单，是要把这 4 条正则的语义搬到 TripBrief 字段上。**

---

## 2. `plan_tasks()` 中的机酒假设

**定义**：`src/retrieval.py:76-98`，任务清单由 `_base_tasks()`（`src/retrieval.py:57-63`）固定产出 4 项：

| 任务节点 | data_kind | 现状理由 | 新路线处置 |
|---|---|---|---|
| `search_flights` | flights | 查询到达日航班价格 | **退役**（保留兼容入口） |
| `search_hotels` | hotels | 查询住宿价格与位置 | **退役**（保留兼容入口） |
| `search_attractions` | attractions | 按兴趣查询景点 | **保留**，扩展为**按城市**分支 |
| `rag` | knowledge | 检索攻略知识 | **保留**，扩展为**按城市**分支 |

**锁定项覆盖表** `_LOCK_COVERS`（`src/retrieval.py:42-46`）：`flight→search_flights`、`hotel→search_hotels`、`train→search_flights`。

这个映射是**新路线里最值得保留的既有设计**：它已经把"用户已确认的预订"表达为"不必再检索"的约束，正是 §2.1"已订机酒仅作为用户提供的行程约束"所需。退役机酒检索后，`_LOCK_COVERS` 一栏作废，但**同样的机制要用于城市路线**（用户确认的城市不进候选推荐）。

**可复用的结构**：`plan_tasks()` 是纯决策、无 IO、返回固定顺序，新 §M3 要求"纯任务规划器根据已确认城市、兴趣与计划范围产生城市级 RAG/POI 任务"——只需替换 `_base_tasks()` 的产出维度（城市 → 任务），**调度、并发、失败隔离全部不动**。

---

## 3. `SEARCH_BRANCHES` 与 validation codes

### 3.1 `SEARCH_BRANCHES` —— 退役的隐性成本最高处（**已处置**，2026-11-05）

**原定义**：`src/validation/checks.py:42`

```python
SEARCH_BRANCHES = ("search_flights", "search_hotels", "search_attractions")
```

它**不是**任务清单的副本，而是**来源核验的证据源集合**：`check_provenance` 用它判断行程里 `search:*` 条目是否有真实检索证据。设计意图是把 `rag` 排除在外，防止"一篇攻略让编造的 `search:*` 自证"。

**原退役影响**：三项里两项退役后，证据源只剩 `search_attractions` 一项。**不能简单把机酒删掉**，否则证据源过窄，且新路线会新增 OSM/POI 之外的城市级来源，需要重新定义"什么算搜索证据"。

**实际处置**（按本审计的建议执行）：常量改为**按数据类别**定义，落在**任务定义的所在地** `src/retrieval.py`，而不是校验器里：

```python
# src/retrieval.py
DATA_KIND_ATTRACTIONS = "attractions"
_KIND_BY_NODE = {NODE_FLIGHTS: DATA_KIND_FLIGHTS, ..., NODE_RAG: DATA_KIND_KNOWLEDGE}
SEARCH_EVIDENCE_KINDS: frozenset[str] = frozenset({DATA_KIND_ATTRACTIONS})

def is_search_evidence(report) -> bool:   # 类别白名单 + 状态 ok + n_results > 0
    ...
```

`checks.py` 只保留 `SEARCH_BRANCHES = SEARCH_EVIDENCE_KINDS` 这一层别名（名字被文档与测试引用，避免外部引用静默指向一个已不存在的概念）。

**四点值得记录**：

1. **策略与任务定义合并**：改一次任务清单不再需要改校验器——这正是本审计 §3.1 指出的成本。校验器只调用 `is_search_evidence()`。
2. **机酒两项移出证据集合，但不删类别映射**：图上分支尚未摘除，若把类别从映射里删掉，其报告退化成"类别不明"，而"类别不明"与"不是证据"在行为上无法区分——退役过程中的回归会因此看不见。**未登记 ≠ 已登记但不作证**，两者必须区别对待。
3. **已知代价（刻意保留的宽判）**：证据源只剩一个类别，一个城市的 POI 命中会为行程里所有 `search:*` 条目作证，跨城市时尤其宽松。收紧成"逐条核对 src 与结果一致性"需要在 `TaskReport` 里留存结果详情，而当前报告只存条数。**等 M1 引入城市级来源后连同"逐条核对"一起做**，而不是现在把集合收紧到判定不稳的程度。
4. **基线未受影响**：重定义后老基线六项指标全部不变（4 场景 / 50% / 阶段 100% / 锁定 100% / 修订 1-of-2 / 重叠 4-of-4），新场景集 3/5 不变。成都场景仍正确地判出 `unverified_provenance`（其 `search_attractions` 为 `empty(0)`），说明收紧没有把该抓的放过去。

### 3.2 validation codes 中的机酒/预算假设

现行 23 个 issue code（`src/validation/checks.py`）中与机酒/预算相关的 4 个：

| code | 现行 remedy | 新路线处置 |
|---|---|---|
| `budget_exceeded` | REVISE | **退役**（预算移出产品目标） |
| `cost_total_inconsistent` | REVISE | **保留**——账目自洽与"是否给预算"无关（`checks.py:127` 已显式说明） |
| `cost_day_inconsistent` | REVISE | **保留**，同上 |
| `missing_coordinates` | RETRIEVE | 保留 |

**关键区分**：`check_budget()`（`src/validation/checks.py:124`）里混着两类检查——**账目自洽性**（逐日之和 = 总额，与预算无关）和**预算约束**（`total > budget_cny`）。退役预算只需删掉后者（`checks.py:152-162`，实测该区间正是 `if not budget_cny: return` 与 `budget_exceeded` 分支），**前者正是多城市行程更需要的检查**（跨城分段累加易出错）。把这个函数整体删掉会连累有用的部分。

**其余 19 个 code 与机酒/预算无关**，且新 §M5 要求的检查（城市顺序、停留覆盖、移动日负载、行程项城市归属）都是**新增**，不是替换。

### 3.3 分流转嫁新路线

`REMEDY_BY_CODE`（`src/validation/issues.py:58-93`）覆盖 21 类 code，机制（`REVISE/REASK/RETRIEVE` + 优先级 + 无进展即停）在新路线 §M5 里被**原样要求**："将 `REVISE/REASK/RETRIEVE/DONE` 的有限预算与'无进展即停'机制扩展到城市路线和多城市研究。"

唯一要动的是 `budget_exceeded` 那一行登记——**机制本身零改动**。

---

## 4. 预算假设的完整落点（43 处 / 12 个测试文件）

| 层 | 位置 | 处置 |
|---|---|---|
| 数据契约 | `src/models.py:47` `ParsedConstraint.budget_cny` | 兼容保留，新流程不再填写 |
| 参数抽取 | `src/agents/param_extract.py:23-25`（taxonomy 字段） | 从**面向用户的抽取目录**移除 |
| 规划提示词 | `src/agents/plan_agent.py:43,143` | 移除"不得超过总预算"约束与预算行 |
| 校验 | `src/validation/checks.py:124-162` | 只删 `budget_exceeded` 分支（见 §3.2） |
| 节点计时/日志 | `src/orchestrator.py:59,356,432,549,695,739` | 移除预算展示与"改预算"改口正则 |
| CLI / 进度文案 | `src/cli.py:55`、`src/progress.py:27` | 改示例与阶段文案 |
| 前端 | `ItineraryCard.vue:18,185`（`budget-tag`）、`InputPanel.vue:156`（"全网多渠道比价"） | 移除预算标签与比价文案 |
| API | `src/api.py:89,97,105,164,190`（`accumulated_params`） | 协议重构时一并处理（见 §6） |
| 记忆 | `src/memory/models.py:11,33`（`budget_pref_cny` / `budget_cny`） | 兼容保留，不参与新流程 |
| 领域常量 | `src/config_limits.py:3` | 注意：这里的"预算"是**调用预算**（并发上限），与产品预算无关，**不改** |

**`src/config_limits.py` 需要特别标注**：它的"预算"指 LLM/Provider 调用预算，是成本控制，与新路线移除的产品预算**同名不同义**。清点时若按关键词批量替换，会误伤成本闸门。

---

## 4.5 需求澄清路径：两个此前完全不可见的缺口

建立新场景集时，用一句真实输入（"我想去日本玩"，城市与天数均未提）跑了一遍，
暴露出两个性质不同的问题。它们都不是"还没做"，而是**做了却看不见**。

### 4.5.1 评估侧：澄清路径无法回放（已修）

`evals/harness/llm_stub.py` 的 `_AGENT_MARKERS` 只登记了 4 个 agent，
**缺旧解析器 `parse_agent`**。而 `route_by_intent`（`src/orchestrator.py:775`）
在参数不完整时返回 `incomplete`，路由目标是 `parse` 节点——也就是**任何
"参数不全"的场景，在离线回放里都会直接抛 `KeyError: 无法从 system prompt
识别 agent`**。

后果：需求澄清是新路线的核心能力，而它的降级路径**根本没有被评估覆盖**。
此前 4 个旧场景全部提供完整参数，所以这个缺口从未显形。已补登记，并加测试
断言"所有会调 LLM 的 agent 都已登记"。

### 4.5.2 产品侧：澄清内容走错通道，用户收到一句无信息量的套话（未修，M1 目标）

实测"我想去日本玩"的完整行为：

| 环节 | 实际发生 |
|---|---|
| 意图识别 | `travel` ✅ |
| 参数提取 | `complete=False`，`reply=''`（缺 `dest`/`days`）✅ 自知信息不足 |
| 路由 | `incomplete` → **降级到旧解析器 `parse`**（见下：绕过了已有的 `ask` 节点） |
| 旧解析器 | 按白名单拒绝"日本"（白名单有东京/大阪/京都…，**无"日本"**），返回 `ask="请确认目的地，支持：…"` |
| 编排层返回 | `param_result.reply = ''`，行程 `status='error'` |
| 澄清文本去向 | 被写进 `state.errors` 日志 |
| **用户实际看到** | **`api.py:90` 的兜底套话**：「还需要一些信息，请继续~」 |

**必须区分两个层次**，否则会把缺陷写错：

- **编排层**（`orch.run`，也是离线 harness 观测的层）返回 **空 reply**；
- **API 层**（`src/api.py:90`、流式路径 `:190`）有一句兜底
  `param.reply or "还需要一些信息，请继续~"`。

所以真实用户**不是**看到空白，而是看到一句**既不说是缺城市还是缺天数、也不给任何
可选项**的套话。真正有用的那句"请确认目的地，支持：东京/大阪/…"被留在了日志里。

- 成因一：`param_extract` 三处 `reply=result.content or ""`（`param_extract.py:113,125,139`）。
  真实模型调用工具时 `content` 常为 `null`，于是 reply 为空——**契约上不保证有兜底**。
- 成因二（更重要）：**`ask_node` 已经存在且已接线，带完整的 `_FIELD_LABELS` 模板追问，
  但 `incomplete` 分支根本不经过它**——它走的是旧解析器 `parse`。已有的澄清能力被
  一条旧路由绕过了。

**为何此前没被发现**：harness 从不记录用户可见输出。所有内部指标（阶段识别、检索状态、
校验、调用数）都正常，报告里全是绿色；而被记录下来的 `reply` 字段本身是空串，
"日志里有澄清、用户手里没有"这件事没有任何观测点。已新增 `user_reply` /
`param_complete` / `failed_asking` 观测，报告汇总表加入"用户回复"列——
**该追问却没问的场景现在直接印成 `空!`**。

**M1 的最小落点**：把 `route_by_intent` 的 `incomplete` 目标从 `parse` 改为（扩展后的）
`ask`，并让 `param_extract` 在缺必填字段时填充面向用户的追问，而不是依赖 API 兜底。

### 4.5.3 一条被上游不变量挡住的耦合（M1 改路由前必须知道）

`parse_node` 失败时只返回 `{"errors": [...]}`，**不清空已有的 `parsed`**
（`src/orchestrator.py:65-68`）。若参数已由 `param_extract` 填好、路由仍把流程交给
`parse`，则该节点抛异常后下游照常跑完并产出行程——**一次解析失败被降级成"成功"**。

**实测可达性**：当前图里 `param_extract_node` 在 `complete=False` 时**主动**返回
`{"parsed": None}`（`orchestrator.py:689-700`），而 `route_by_intent` 只在
`complete=False` 时才路由到 `parse`，因此自然输入下这条路径**不可达**。

把它当作活跃缺陷会写错归因；把它当作不存在则会踩坑：它是一个**靠上游不变量才成立**
的耦合，而 M1 正要同时改这两处（路由目标 + `param_extract` 的追问填充）。改完必须
复验"节点报错时不产出看似成功的行程"。`RunResult.failed_nodes` 就是这条的观测点——
只断言 `days_actual` 抓不到（行程确实生成了）。

---

## 5. 一处实证的协议违反（非数据缺口）

成都场景（`unbooked-chengdu-4d`）实测：机酒三分支全部返回 `EMPTY`，但 planner 仍产出了：

```
D1-D3  stay      春熙路酒店    src=search:mcp    ← 酒店分支 EMPTY(0)，无任何数据
D4     transport 返程航班      src=llm:推理       ← 编造的航班
```

- 行程状态 `status: ok`，`item_sources = {search: 9, llm: 3, rag: 1}`。
- 校验器已抓出 `unverified_provenance`（成都场景 9 条 `search:*` 无真实检索证据）。

**定性随路线变更而改变**：

| | 旧路线 | 新路线 |
|---|---|---|
| 成都机酒全空 | **数据覆盖缺口**——补 `data/mock/` 分城市数据即可 | **协议违反**——新 §2.1 明令"不虚构航班、酒店或报价" |
| 修复方向 | 补数据 | 改 planner：机酒未订时**不得生成** stay/transport 条目，应标为待用户确认 |
| 归因 | 数据问题 | Agent 行为问题（M4：未订保持未知） |

**这条改变了 M0 的失败项归属**：`unbooked-chengdu-4d` 不必等 mock 数据补齐，新路线下直接要求"不生成"即可通过。反过来，**补齐 mock 数据在新路线下是错误方向**——那些数据"不得作为面向用户的真实推荐"。

### 5.1 修复实现（已完成）

判据的选择经过一次收窄，记下来因为它直接决定新路线能否成立：

| 方案 | 后果 |
|---|---|
| 禁掉全部 `stay` + `transport` | 误伤——`transport` 同时装着"返程航班"（编造）与"往返都江堰"（成都实测的真实条目，合法近郊往返） |
| 禁掉全部 `stay` | 漏掉编造的机票；且把用户**已订**的酒店一并禁掉 |
| **按"是否被用户确认"判定**（采用） | `stay` 一律需要 `confirmed:` 来源；`transport` **只在像航空时**才要求 |

`transport` 的判据最终收窄到**只有航空**（`航班/班机/机票/航空/flight/airline`）。理由直接引用路线 §2.1/§2.2：§2.1 禁的是"不虚构航班、酒店或报价"，只点名航班与酒店；§2.2 紧接着**明确允许**"跨城交通可以作为路线段及待核实事项呈现"。多城市行程的招牌能力就是编排跨城顺序与交通段——把铁路/轮渡一并禁掉会删掉 MVP 的核心内容。**已知灰区**（刻意不判）：带票价的火车票、邮轮、跨城大巴，它们介于"路线段"与"预订对象"之间。取舍原则是**宁可漏判，不可误删**：误删是在无声地损坏用户的行程，漏判只是让一条可疑条目留在行程里。

修复分三层，缺一层都不成立：

| 层 | 位置 | 作用 |
|---|---|---|
| 提示词 | `src/agents/plan_agent.py` | 未订机酒时**不再把机酒候选列进「搜索结果」**（那是在邀请模型排进行程），改为标注"未预订、保持未知" |
| 校验 | `src/validation/checks.py` `check_booking_boundary` | `fabricated_booking`（ERROR）如实记录模型编造了什么 |
| 兜底 | `strip_unconfirmed_booking_items` | **确定性**移除，不依赖模型配合 |

**为什么必须有第三层**：只靠提示词不成立——实测模型在修订轮里**再次编造**同样的机酒，说明"再修一轮"对它无效。只报不删同样不成立：用户最终拿到的仍是那份编造了机酒、状态却是 `ok` 的行程（修订轮数用尽后照发），缺陷被记录下来但用户仍被误导。

### 5.2 两个口径必须分开（修复中发现的自身缺陷）

首个版本把"移除后"的行程与"移除前"的校验报告混用，`state.validation` 存的因此是**一份已不存在的行程**，引出两个后果：

1. 路由去追一个已被兜底解决的问题：检出 `fabricated_booking` → 判 `REVISE` → 模型再次编造 → 再移除 → 无进展守卫中止。白烧一次 LLM 调用，而这一轮注定不会更好。
2. 一份干净的交付物被记成失败（`passed=False`），评估报告据此误报"口径发散：疑似锁定项识别不全"——把修复动作误读成了锁定项没识别出来。

改法：`validate_node` 同时算两份，**交付口径**（移除后）决定 `passed` 与路由，**模型输出口径**（移除前）只作证据写进 `validation_history.detected_codes` / `stripped`。`revise_node` 同样处理（否则缺陷从首轮蔓延到每一轮）。

**实测效果**：`japan-unbooked-no-fabrication` 在 `stay×2 + transport×1` 被移除后，`validation_passed=True`、**修订轮数 1 → 0**、条目只剩 `poi×3`、总价随条目重算为 ¥0（首轮曾漏算，总价仍显示含编造酒店的 ¥5400，等于让编造换个形式留下来）。证据未丢：`detected_codes` 完整记录三项。

**反向验证**：把 `strip_unconfirmed_booking_items` 换成空操作，该场景立即失败（`stay×2 + transport×1` 到达用户、`fabricated_booking` 报 ERROR、三条场景断言同时失败）——证明兜底是真正生效的那一层。

### 5.2.1 修好之后观测不到（报告可见性）

两口径分离修完后，场景变成"全绿 + 无 error + 无 issue"，于是**被详情段按'干净就跳过'的规则筛掉**——报告上只剩一个 PASS，读起来像这个场景什么都没测出来。而它测的恰恰是"模型会编造机酒"。这与本清点反复出现的主题同源：**修得越彻底，越容易把证据一起修掉**。

同样被这次修改暴露的还有一处误标：`user_reply` 观测的是**澄清通道**，而行程是另一条用户可见通道。信息齐全、行程已生成时澄清回复为空是正常的，但详情段会印上"⚠ 空回复"，让一个 PASS 场景读起来像缺陷。两处都已修并各配反向验证过的测试。

### 5.3 旧基线的连带变化（指标不变，构成变了）

`unbooked-chengdu-4d` 的条目构成从 `{poi:6, meal:2, stay:3, transport:2}` 变为 `{poi:6, meal:2, transport:1}`：3 条编造 `stay` 与编造的「返程航班」被移除，「往返都江堰」**保留**。旧基线四项聚合指标逐字不变（4 场景、50%、阶段 100%、锁定召回 100%、重叠 4/4），因为它本就因 `unverified_provenance` 判 FAIL——**修复不改变它的成败，只去掉其中的虚构内容**。三个 `booked-tokyo-*` 场景的 `stay`/`transport` 全部保留，因其带 `confirmed:` 来源——这正好反向验证了判据优先看来源、没有把用户已订的机酒误杀。

---

## 5.5 一处实证的取消误判（多轮场景发现的第二条协议违反）

建立第五个场景（`japan-change-mind`，用户中途改口）时实测到：用户说
**"不去东京了，改去大阪"**，系统的行为是——

| 环节 | 实际发生 |
|---|---|
| 意图识别 | `travel` ✅ |
| 参数提取 | `dest=大阪, days=3`，`complete=True` ✅ **改口被正确理解了** |
| 路由 | `is_cancellation` 匹配 `(不\|别)(去\|玩\|规划).{0,2}了` → "不去东京了" → 判为**取消旅行** |
| 结果 | `route_by_intent` 返回 `"cancel"` → 直接 `__end__` |
| 用户得到 | 无行程、**无回复**、`errors` 为空。整轮输入被静默丢弃 |

**用户想换城市，系统以为他想放弃。** 已提取的 `dest=大阪` 随之丢弃。

- 位置：`src/state/stage_router.py:56-61`（`_CANCEL_PATTERNS`）。
- 为什么这不是边角：`(不|别)(去|玩|规划).{0,2}了` 的否定对象可以是**某个具体
  城市/日期/景点**，而取消判据把它一律读成"否定整个旅行"。"改去/换成"是
  最常见的改口句式，恰好落在模式内。
- 为什么此前没被发现：既有取消测试（`tests/test_stage_router.py:81-85`）用的
  都是纯终止句（"算了不去了""取消这次旅行"），**没有一条含替代对象**。
  `test_non_cancellation_not_flagged` 里的"酒店不变，第二天少排两个景点"
  也不含"不去…了"句式。
- **与 M5 的关系**：这不是 M5 "局部修改"能力的一部分——M5 要求的是"改口后
  只改受影响的部分"，而当前连"改口"都没被识别为修改。要等 M5 才能工作的话，
  场景会一直红着；正确的判据是**先把它认作修改**，再谈改得准不准。
- 反向验证：把 `is_cancellation` 改为恒假，`japan-change-mind` 立即翻绿
  （两轮跑完、`days=3`）——说明该场景测的正是这一个错误。

### 5.5.1 修复实现（已完成）

判据从"**出现了『不…了』这个句式**"改为"**否定对象是什么**"：

| 输入 | 否定对象 | 判定 |
|---|---|---|
| 不去了 / 不去玩了 / 不玩了 / 不旅游了 | **旅行本身**（去/玩/旅游） | 取消 |
| 不去东京了 / 不去日本了 / 别去京都了 | **某个目的地** | 改口，不是取消 |

两者字面几乎相同，差别只在动词与"了"之间**有没有宾语**。旧模式把宾语槽写成 `.{0,2}`（"可有可无、任意两字"），所以把最常见的改口句式读成了放弃旅行。修法是把宾语槽收紧到**裸动词**（玩/旅游/旅行/规划/出行），城市名、日期、景点不再被吞进"取消"。

**取舍依据是误判代价不对称**（已固化为测试）：把改口误判为取消，用户整轮输入被**静默丢弃**且无从察觉；把取消误判为改口，最多多问一句。因此判据收紧到只认"否定旅行本身"，**宁可漏判取消**。

实测：`japan-change-mind` 从 FAIL 翻绿（`days=3`、`cancelled=False`、`dest_parsed=大阪`）。反向验证：还原旧正则 → 该场景立刻失败，而 `test_stage_router.py` 原有 40 项**全部照旧通过**——说明改动是外科式的，没有连带放松既有取消识别。

**顺带补上的观测缺口**：`RunResult` 原只有 `dest`（**场景声明的真值**），没有"系统实际解析出什么"。用它断言改口，只能证明 fixture 写对了，证明不了系统改口成功。新增 `dest_parsed` 补上这一层——多轮场景要靠它观测"改口有没有落到目的地这一层"。

### 5.5.2 fixture 自洽性检查的覆盖漏洞（修改中暴露）

改完取消判据后手动跑了一次 `lint_all()`，发现新集 fixture 里有一条**算术不自洽**：

```
japan-unbooked-no-fabrication: day 1/2/3 条目花费之和 1200/1200/600 ≠ 当日花费 1800/1800/1800
```

这正是 `evals/harness/fixture_lint.py` 存在的理由——它开篇就写"手工书写的 fixture 很容易出现算术不自洽，会让校验器报出 `cost_*_inconsistent`，看起来像系统的问题，曾两次污染基线"。**而这条规则从未覆盖新目录**：`lint_all()` 默认只扫 `evals/fixtures/`，`fixtures_multiagent/` 不在范围内。

后果在本次修复里实际发生过：`japan-unbooked-no-fabrication` 首轮检出过 `cost_day_inconsistent×3`，当时被当成"移除后金额没重算"的副作用去排查，而它**同时也**是这条 fixture 自带的账目错。两个原因叠在一起，排错方向被带偏过一次。

已修：`lint_all()` 默认扫**两套目录**（同名文件以目录名区分），fixture 账目按条目重算归正，并补测试断言**检查范围本身**（"结果全绿"也可能只是因为根本没查）。反向验证：退回只扫旧目录，该测试立刻失败。

---

## 6. 会话与 API 契约的现状（M1 输入）

| 现状 | 位置 | 新路线要求 |
|---|---|---|
| 不完整状态返回纯文本 `reply` + `accumulated_params` | `src/api.py:90-97`（同步）、`191-192`（流式） | `ClarificationQuestion` 结构化问答；文本作为 fallback |
| 累积参数留在进程内对象 | `src/chat_session.py:24-31`（`accumulated_params: dict = {}`） | 持久化 `TripBrief` + 待答问题 + 阶段，支持恢复 |
| 无图检查点 | `src/orchestrator.py` | 等待用户时持久化，从安全节点恢复（§5.3） |
| 前端仅渲染纯文本消息 | `frontend/src/components/ChatPanel.vue` | 选择题、路线候选、确认动作卡片 |

**新 §5.3 承认**："现有不完整流程完成一次 API 调用后，没有完整的图检查点可以精确恢复。"这与我在上一轮的评估一致——现有 `ask` 节点返回 `reply` 后流程即结束，**下一轮从零重新解析**，不是恢复。

---

## 7. 复用能力对照（新 §6.1 的落地确认）

| 能力 | 位置 | 复用方式 | 风险 |
|---|---|---|---|
| fan-out / fan-in 编排与并发闸门 | `src/orchestrator.py`、`src/config_limits.py` | 直接复用，任务维度换成城市 | 无 |
| `TaskOutcome` 五态（OK/EMPTY/TIMEOUT/ERROR/SKIPPED） | `src/models.py` | 直接复用 | 无 |
| 来源核验与失败分流 | `src/validation/` | 机制复用，code 表增补 | `SEARCH_BRANCHES` 需重定义（§3.1） |
| eval 骨架（场景集 + LLM 回放 + 报告） | `evals/` | 复用，场景集换新 | **旧 4 场景是旧链路基线，不可与新指标混用**（§M0） |
| 阶段路由（规则版） | `src/state/stage_router.py` | 复用骨架，`BOOKING` 退役 | 训练/测试断言需改（§1） |
| RAG / XHS / OSM | `src/rag_store.py`、`src/knowledge/`、`src/providers/` | 直接复用为城市级证据源 | 需按城市产出任务 |
| 检索计时与并行证据 | `evals/harness/runner.py`、`evals/bench_parallel.py` | 直接复用 | 无 |

**明确不可复用的**：`src/agents/search_agent.py` 的 `search_agent()`——新 §10.1 指出"工具决策提示词当前并不代表真实的 LLM 工具路由"。实测确认：该函数**声明了 `llm` 形参却从未使用**，函数体内没有任何 LLM 调用，只是三个检索函数的串行包装，且已不被 orchestrator 使用（仅测试与外部调用方在用）。

---

## 8. 测试爆炸半径

退役机酒会直接影响 **5 个测试文件、57 处**引用：

| 文件 | 机酒引用数 | 影响性质 |
|---|---|---|
| `tests/test_remedy_routing.py` | 15 | 用在构造 `retrieval_reports` 上——**改为用景点分支即可**，机制不变 |
| `tests/test_provenance.py` | 14 | 来源核验测试——**证据源重定义后需重写** |
| `tests/test_retrieval_parallel.py` | 14 | 并行/限流测试——**分支数从 4 变 2，阈值需重算** |
| `tests/test_mcp_server.py` | 6 | Mock MCP 自身测试——**可整体保留为兼容测试** |
| `tests/test_triage.py` | 4 | 端到端调用数断言——**数字会变** |

**注意**：`test_retrieval_parallel.py` 的 4 分支是并行加速比（4.01×）的物理基础。分支数降到 2 后**加速比上限变 2×**，`evals/bench_parallel.py` 的 `MIN_SPEEDUP = 2.5` 门槛会失效——这是退役机酒**容易被忽略的连带影响**。新路线要求在**城市维度**上并行（§M3：至少两个城市分支并行），届时应把 bench 改成"多城市分支"实验，而不是简单降低门槛。

---

## 9. 建议的退役顺序（供 M0 后续执行参考）

1. **先建新场景集，旧场景隔离保留**——新 §M0 要求"旧回归场景保持隔离可运行或有明确弃用说明"。先有对照才能证明退役没破坏质量设施。
   - **已完成**：五个场景全部落地（`evals/scenarios_multiagent/`），harness 支持多轮，旧集 4 场景指标逐字不变。
2. **再改 planner 不生成机酒**（§5）——这是唯一的行为正确性问题，且独立于 API/前端改造。
   - **已完成**：三层实现（提示词 / `fabricated_booking` 校验 / 确定性兜底移除），判据按"是否被用户确认"精确到航空，详见 §5.1。`japan-unbooked-no-fabrication` 翻绿（修订轮数 1 → 0），反向验证通过（关掉兜底即失败）。修复中发现的自身缺陷（两个口径混用）记于 §5.2，旧基线连带变化记于 §5.3。
3. **`SEARCH_BRANCHES` 重定义**（§3.1）——依赖新场景的证据源形态。
   - **已完成**：改为按**数据类别**定义并移入 `src/retrieval.py`（`SEARCH_EVIDENCE_KINDS` + `is_search_evidence()`），机酒移出证据集合但保留类别映射。详见 §3.1 的处置记录。反向验证通过（把 `flights`/`hotels` 加回证据集合即失败）。旧基线六项指标逐字不变，成都场景仍正确判出 `unverified_provenance`。**未做**的是审计建议的"逐条核对 src 与结果一致性"——需要在 `TaskReport` 里留存结果详情，留待 M1 引入城市级来源时一并做。
4. **顺带修取消误判**（§5.5）——一行正则的判据问题，与退役无关但会干扰多轮场景：改口被当成放弃。建议排在此处而不是等 M5——M5 要的是"改口后改得准"，当前连"改口"都没被认作修改。
   - **已完成**：判据从"出现『不…了』句式"改为"否定对象是什么"，详见 §5.5.1。`japan-change-mind` 翻绿，新场景集 **3/5**。反向验证通过（还原旧正则即失败，而既有 40 项取消测试照旧全过）。
5. **合同与文案**（`AGENT_CONTRACTS.md`、前端、CLI）——与前几步有引用关系，需同步。
6. **最后删机酒检索分支与 `BOOKING` 阶段**——测试改动最大，放在最后，以避免中途长期处于红色基线。

**不建议**先做第 6 步：它一次翻红 5 个测试文件，而前面的步骤能先建立新基线并修掉真实缺陷，让退役有回归护栏。

---

## 10. 与其它文档的关系

- 本文件是 [TripFlow_MultiAgent_Travel_Planning_Roadmap.md](../roadmaps/TripFlow_MultiAgent_Travel_Planning_Roadmap.md) 的 M0 工作项 ③ 交付物。
- 同批交付的 M0 工作项 ①：新场景集建立在 `evals/scenarios_multiagent/`（独立目录、独立入口 `evals/run_evals_multiagent.py`、独立报告），首个场景 `japan-first-visit-unplanned` 为**已声明的基线失败项**。配套发现见 §5（协议违反）与下节。
- **路线文档已由新文档取代**：`TripFlow_MultiAgent_Travel_Planning_Roadmap.md` 是当前有效的技术路线；`TripFlow_Agentic_Travel_Planning_Roadmap.md` 冻结为历史记录（保留其状态表与 dev log，不再更新）。
- **旧里程碑编号与新的同名不同义**，阅读历史记录时必须区分：

| 编号 | 旧含义（历史） | 新含义（现行） |
|---|---|---|
| M0 | 质量门槛恢复 | 锁定产品边界与评估基线 |
| M1 | 工作区数据根（Workspace 1） | 结构化需求收集与选择题 API |
| M2 | 可编辑持久行程（Workspace 2） | 城市候选研究与确认 |
| M3 | Agent 质量闭环 | 按城市并行研究与证据汇总 |
| M4 | 旅行资料夹（Workspace 3） | 多城市路线与逐日行程规划 |
| M5 | Agent 接入工作区 | 审查、定向修订与多轮修改 |
| M6 | 知识与运行质量 | 运行轨迹与 Multi-Agent 效果评估 |

  `docs/AGENT_CONTRACTS.md` 里"已在 M0 修复"指的是**旧 M0**（质量门槛），与新的 M0 无关；该文档的编号引用需随移交一并校正。
- 产品线（旅行/行程/资料夹持久化）仍以 `docs/product/TripFlow_Core_Travel_Product_Plan.md` 与 `docs/technical/TripFlow_Core_Travel_Workspace_Technical_Design.md` 为准，不受本清点影响。
