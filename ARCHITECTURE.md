# TripFlow 技术架构文档

> 最后更新：2026-12-09 | 对应版本：v0.4（对话 + 插件化 Agent）

---

## 目录

1. [项目总览](#1-项目总览)
2. [目录结构](#2-目录结构)
3. [技术栈](#3-技术栈)
4. [系统架构](#4-系统架构)
5. [数据流](#5-数据流)
6. [Agent 架构](#6-agent-架构)
7. [对话、记忆与插件存储层](#7-对话记忆与插件存储层)
8. [数据模型](#8-数据模型)
9. [前端架构](#9-前端架构)
10. [API 契约](#10-api-契约)
11. [错误处理](#11-错误处理)
12. [配置与扩展](#12-配置与扩展)

---

## 1. 项目总览

TripFlow 是一个 **Multi-Agent 旅行规划系统**。用户用一句话描述需求（"东京玩3天预算5000"），系统自动完成意图解析 → 搜索比价 → 攻略检索 → 行程编排，输出结构化逐日行程。

**核心设计理念：**

- **Agent 协作**：4 个专精 Agent 通过 LangGraph 状态机编排，而非单一 LLM 调用
- **可解释性**：每个行程项携带 `source` 字段，标明来自搜索结果还是攻略知识
- **降级容错**：子 Agent 失败时写入错误列表继续执行，不整体崩溃
- **可插拔数据源**：MCP 协议标准化工具接口，替换真实 API 时编排层零改动

---

## 2. 目录结构

```
TripFlow/
├── CHANGELOG.md                    # 版本迭代记录
├── TripFlow_产品需求文档.md          # 产品需求文档
├── docs/
│   └── superpowers/
│       ├── specs/                  # 各阶段设计文档
│       │   ├── 2026-08-01-phase-0-cli-design.md
│       │   ├── 2026-08-02-phase-1-web-frontend.md
│       │   └── 2026-08-02-multi-turn-chat.md
│       └── plans/                  # 各阶段实施计划
│           ├── 2026-08-01-phase-0-cli.md
│           ├── 2026-08-02-phase-1-web-frontend.md
│           └── 2026-08-02-multi-turn-chat.md
│
├── config/
│   ├── config.yaml                 # 主配置（LLM、路径等）
│   └── models.yaml                 # 模型配置（Claude/Qwen 切换）
│
├── data/
│   ├── guides/                     # RAG 攻略语料（*.md）
│   │   ├── 东京攻略.md
│   │   └── 大阪攻略.md
│   └── mock/                       # Mock MCP 数据
│
├── src/                            # 后端 Python 源码
│   ├── __init__.py
│   ├── api.py                      # FastAPI 应用（HTTP 端点）
│   ├── chat_session.py             # 旧 /api/chat 的进程内兼容会话缓存
│   ├── cli.py                      # CLI 入口
│   ├── llm.py                      # LLM 调用封装层
│   ├── mcp_server.py               # Mock MCP Server
│   ├── models.py                   # Pydantic 数据模型
│   ├── orchestrator.py             # LangGraph 状态机编排
│   ├── rag_store.py                # RAG 攻略知识库
│   ├── agent/                      # 主 Agent、子 Agent、Resolver、会话记录
│   │   ├── loop.py                 # 工具循环、并发上限、确认闸门
│   │   ├── resolver.py             # 每轮话题归属、改写与槽位回答
│   │   ├── subagents.py            # SubAgentReport 与子 Agent 协议
│   │   ├── store.py                # MySQL 会话、话题、待确认与 artifact
│   │   └── transcript.py           # 五层上下文组装
│   ├── plugin_host/                # WorkBuddy 兼容插件宿主
│   │   ├── manifest.py             # WB 清单与 TripFlow 扩展校验
│   │   ├── registry.py             # 内置/用户插件发现并按 Agent 挂载
│   │   ├── runtime.py              # MCP in-process / streamable-http
│   │   ├── security.py             # SSRF 校验、IP 固定连接、重定向检查
│   │   ├── auth.py                 # 每用户加密凭据与启停状态
│   │   ├── user_plugins.py         # 表单生成 WB 包、版本与导出
│   │   └── outcome.py              # ToolOutcome、摘要与 artifact
│   ├── memory/                     # MySQL 事实 + ES 派生检索索引
│   │   ├── rules.py                # 确定性记忆类别与作用范围
│   │   ├── store.py                # memory_items、纠错与候选晋升
│   │   ├── search.py               # outbox worker 与三类 ES 索引
│   │   └── extraction.py           # 回复后的 proposed-only 抽取
│   ├── state/                      # TravelState、阶段与字段级更新
│   └── trips/                      # 旅行工作区 API 与 MySQL store
│   └── agents/
│       ├── __init__.py
│       ├── parse_agent.py          # 意图解析 Agent（ReAct）
│       ├── search_agent.py         # 搜索比价 Agent（MCP Client）
│       ├── rag_agent.py            # 知识 RAG Agent
│       └── plan_agent.py           # 行程规划 Agent（PlanAct）
│
├── tests/                          # 后端单元测试
│   ├── test_chat_session.py
│   ├── test_llm.py
│   ├── test_mcp_server.py
│   ├── test_models.py
│   ├── test_orchestrator.py
│   ├── test_parse_agent.py
│   ├── test_plan_agent.py
│   ├── test_rag_agent.py
│   ├── test_rag_store.py
│   └── test_search_agent.py
│
├── frontend/                       # Vue 3 前端工程
│   ├── package.json
│   ├── vite.config.ts              # 开发代理 /api → localhost:8000
│   ├── index.html
│   ├── tsconfig.json
│   └── src/
│       ├── main.ts                 # 入口
│       ├── App.vue                 # 主布局（首页/对话两种状态）
│       ├── style.css               # 全局样式
│       ├── types/
│       │   ├── itinerary.ts        # 行程数据类型
│       │   └── chat.ts             # 对话消息类型
│       └── components/
│           ├── InputPanel.vue      # 输入面板（landing/chat 两种模式）
│           ├── ItineraryCard.vue   # 逐日行程卡片
│           ├── PlanItemRow.vue     # 单项行程条目
│           ├── ItineraryMap.vue    # Leaflet 地图
│           ├── ExportButton.vue    # 导出 Markdown
│           └── ChatPanel.vue       # 对话气泡面板
│
├── pyproject.toml                  # Python 依赖
└── .env.example                    # 环境变量模板
```

---

## 3. 技术栈

### 后端

| 层 | 选型 | 版本 |
|----|------|------|
| 语言 | Python | 3.12+ |
| Web 框架 | FastAPI | 最新 |
| 编排框架 | LangGraph | 最新 |
| 向量库 | Chroma | 最新 |
| 数据模型 | Pydantic | v2 |
| 配置 | YAML + python-dotenv | — |
| 包管理 | pip / pyproject.toml | — |

### 前端

| 层 | 选型 | 版本 |
|----|------|------|
| 框架 | Vue 3 + TypeScript | — |
| 构建工具 | Vite | — |
| UI 组件库 | Element Plus | — |
| 地图 | Leaflet + vue-leaflet | — |
| HTTP 客户端 | Axios | — |

### LLM

| 属性 | 值 |
|------|-----|
| 默认模型 | Claude Sonnet 5 |
| 备选模型 | Qwen-max / GPT-4o |
| 切换方式 | 配置驱动（`models.yaml`），零代码改动 |
| 调用封装 | 统一 `LLM.chat(system, user) → str` 接口 |

---

## 4. 系统架构

```
┌─────────────────────────────────────────────────────────────────────┐
│                         用户 / 浏览器                               │
│  ┌─────────────┐  ┌──────────────┐  ┌────────────────────────────┐ │
│  │ InputPanel  │  │ ItineraryCard│  │ ChatPanel (多轮对话)       │ │
│  │ (首页大输入) │  │ (行程展示)    │  │ (气泡列表 + 输入框)        │ │
│  └──────┬──────┘  └──────┬───────┘  └─────────────┬──────────────┘ │
│         │                │                         │               │
│         └────────┬───────┴─────────────────────────┘               │
│                  │  Axios HTTP                                    │
└──────────────────┼─────────────────────────────────────────────────┘
                   │
                   ▼
┌─────────────────────────────────────────────────────────────────────┐
│                     FastAPI 网关 (src/api.py)                       │
│  ┌────────────────┐  ┌────────────────┐  ┌──────────────────────┐  │
│  │ POST /api/plan │  │ POST /api/chat │  │ GET /api/health     │  │
│  │ (单次请求)     │  │ (多轮对话)     │  │ (健康检查)           │  │
│  └────────┬───────┘  └───────┬────────┘  └──────────────────────┘  │
│           │                  │                                      │
│           │                  ▼                                      │
│           │     ┌──────────────────────┐                           │
│           │     │  ChatSession 管理器   │                           │
│           │     │  (内存级会话存储)      │                           │
│           │     └──────────────────────┘                           │
└───────────┼────────────────────────────────────────────────────────┘
            │
            ▼
┌─────────────────────────────────────────────────────────────────────┐
│                  Orchestrator (src/orchestrator.py)                 │
│                   LangGraph 状态机                                  │
│                                                                     │
│  ┌─────────────────────────────────────────────────────────────┐   │
│  │  TripState { request_id, raw_query, parsed, searches,       │   │
│  │              knowledge, itinerary, errors, context,         │   │
│  │              previous_itinerary }                           │   │
│  └─────────────────────────────────────────────────────────────┘   │
│                                                                     │
│   parse ──────────┬────────── search ────────┐                      │
│                    │                               │                │
│                    └────────── rag ────────────────┤                │
│                                                     │               │
│                                        plan  ◄──────┘               │
│                                                                     │
│  每个节点包 try/except，失败时写入 errors 继续执行                   │
└─────────────────────────────────────────────────────────────────────┘
            │
            ├───────────────────────┬──────────────────────┐
            ▼                       ▼                      ▼
┌───────────────────┐  ┌──────────────────┐  ┌──────────────────────┐
│  parse_agent      │  │  search_agent    │  │  rag_agent           │
│  (ReAct 范式)     │  │  (MCP Client)    │  │  (RAG 检索器)        │
│                   │  │                  │  │                      │
│  自然语言 →        │  │  调用 MCP Server  │  │  Chroma 向量库       │
│  ParsedConstraint │  │  搜索/比价        │  │  top-k 攻略检索      │
│  城市白名单校验    │  │                  │  │                      │
└───────────────────┘  └────────┬─────────┘  └──────────────────────┘
                                │
                                ▼
                    ┌──────────────────────┐
                    │  Mock MCP Server     │
                    │  (src/mcp_server.py) │
                    │                      │
                    │  search_flights      │
                    │  search_hotels       │
                    │  search_attractions  │
                    └──────────────────────┘

┌─────────────────────────────────────────────────────────────────────┐
│  plan_agent (PlanAct 范式)                                         │
│                                                                     │
│  输入: parsed + searches + knowledge + context + previous_itinerary │
│  输出: Itinerary (结构化逐日行程)                                   │
│  步骤: Plan(每日主题骨架) → Act(填充具体POI/交通/餐饮/住宿)        │
│  规则: 地理就近、预算约束、来源必填、热门景点避峰                    │
└─────────────────────────────────────────────────────────────────────┘
```

### 4.1 对话 + 插件层（当前新增链路）

旧 `/api/plan`、`/api/chat`、`/api/chat/stream` 保留兼容。新入口
`POST /api/agent/chat` 使用持久化会话、Turn Resolver 与工具调用循环：

```text
登录用户
  └─ POST /api/agent/chat (SSE, CSRF)
       ├─ TurnResolver：规则优先；确定话题、改写、槽位回答、是否需要历史检索
       ├─ 五层上下文：稳定前缀 / 当前状态 / 话题块 / 近期原文 / 本轮
       ├─ AgentRunner
       │    ├─ 主 Agent：直接插件工具、delegate_*、宿主 UI/记忆工具
       │    ├─ transport / research：有界 LLM 工具循环
       │    └─ trip_planner：适配现有 LangGraph Orchestrator
       └─ PluginHost
            ├─ Registry：内置包 + data/plugins/users/<principal>/<plugin>
            ├─ Runtime：in-process / streamable-http MCP
            ├─ ResultNormalizer：ToolOutcome + artifact
            └─ AuthStore：MySQL 中加密的每用户凭据
```

主 Agent 只看到可直接调用工具和能力说明，不看到其他 Agent 的全部工具。
子 Agent 不互相调用；它们只返回 `SubAgentReport`。写操作、`NEEDS_AUTH`、
`NEED_INPUT` 与确认动作由宿主代码暂停或结束本轮，不依赖模型自觉。

用户自定义插件只能生成远程 MCP 包。每次 HTTP 请求都会重新解析域名、拒绝
任何非公网解析结果，并连接到已验证 IP；HTTP `Host` 与 TLS SNI 仍使用原域名，
因此 DNS rebinding 不能把已校验连接改到私网。重定向目标执行同样的校验。

---

## 5. 数据流

### 5.1 单次请求流

```
用户输入 "东京玩3天预算5000"
       │
       ▼
POST /api/plan { raw_query: "..." }
       │
       ▼
Orchestrator.run(query)
       │
       ├── parse_node:     调用 parse_agent → 结构化解析
       │                    dest=东京, days=3, budget=5000
       │
       ├── search_node:    调用 search_agent → MockMCP 搜索
       │                    航班3条, 酒店3家, 景点8个
       │
       ├── rag_node:       调用 rag_agent → Chroma 检索
       │                    5 条相关攻略
       │
       └── plan_node:      调用 plan_agent → 聚合生成
                           Itinerary { 3天, 花费, POI, 来源 }
       │
       ▼
返回 Itinerary JSON → 前端渲染
```

### 5.2 多轮对话流

```
第一轮： "东京玩3天预算5000"
       │
       POST /api/chat { query, session_id: null }
       │
       ├── ChatSession 创建新会话 (sess_xxx)
       ├── 保存用户消息 → 构建上下文
       ├── Orchestrator.run(query, context, previous_itinerary)
       └── 保存行程 → 返回 { session_id, reply, itinerary, history }

       │
       ▼
第二轮： "第二天放慢点，少安排两个景点"
       │
       POST /api/chat { query, session_id: "sess_xxx" }
       │
       ├── ChatSession 读取已有会话
       ├── 保存用户消息 → 从历史推断 dest=东京
       ├── 构建上下文（最近5轮对话）
       ├── Orchestrator.run(query, context, previous_itinerary)
       │   ├── parse_agent 从上下文推断目的地
       │   └── plan_agent 参考上次行程调整
       └── 更新行程 → 返回新结果
```

### 5.3 多轮对话上下文

```
ChatSession 存储:
  session_id: "sess_fbef1414"
  messages: [
    { role: "user",     content: "东京玩3天预算5000" }
    { role: "assistant", content: "已生成3天行程，总花费¥4200" }
    { role: "user",     content: "第二天放慢点" }
    { role: "assistant", content: "已生成3天行程，总花费¥3800" }
  ]
  itinerary: Itinerary { ... }  ← 最新行程

get_context() → 最近5轮对话文本（10条消息，每条截断200字符）
```

---

## 6. Agent 架构

### 6.1 Agent 总览

| Agent | 文件 | 范式 | 职责 | 输入 | 输出 |
|-------|------|------|------|------|------|
| 意图解析 | `parse_agent.py` | ReAct | 自然语言 → 结构化约束 | `raw_query, context` | `ParsedConstraint` |
| 搜索比价 | `search_agent.py` | MCP Client | 调用工具搜索/比价 | `ParsedConstraint` | `{flights, hotels, attractions}` |
| 知识检索 | `rag_agent.py` | RAG | 检索攻略知识 | `ParsedConstraint` | `list[KnowledgeChunk]` |
| 行程规划 | `plan_agent.py` | PlanAct | 聚合生成行程 | `parsed, searches, knowledge, context, previous_itinerary` | `Itinerary` |

### 6.2 编排方式

使用 **LangGraph StateGraph**，节点并行：

```
      ┌──────────┐
      │  parse   │
      └────┬─────┘
           │
      ┌────┴─────┐
      │          │
   ┌──▼──┐  ┌───▼───┐
   │search│  │  rag  │  ← 并行执行
   └──┬──┘  └───┬───┘
      │          │
      └────┬─────┘
           │
      ┌────▼─────┐
      │   plan   │
      └──────────┘
```

- **降级策略**：每个节点包 `try/except`，失败时写入 `TripState.errors`，继续执行后续节点
- **plan 节点**检查 `errors` 列表，含错误时在 `itinerary.status` 标注 `"partial"`
- **parse 节点**失败则直接返回错误（后续节点依赖解析结果）

### 6.3 Agent 通信协议

所有 Agent 通过 **TripState** 共享状态，不直接互相调用：

```
TripState {
  request_id: str                  # 请求唯一标识
  raw_query: str                   # 原始用户输入
  parsed: ParsedConstraint | None  # parse_node 写入
  searches: dict | None           # search_node 写入
  knowledge: list | None          # rag_node 写入
  itinerary: Itinerary | None     # plan_node 写入
  errors: list[str]               # 各节点累积错误
  context: str | None             # 多轮对话上下文
  previous_itinerary: Itinerary | None  # 历史行程（用于多轮调整）
}
```

### 6.4 对话 Agent 契约

- `TurnIntent` 固定话题关系类别：`answer_pending | continue | switch_topic |
  new_topic | chitchat`。业务意图不预分类，由主 Agent 选择当前工具或
  `delegate_*` 表达。
- `SubAgentReport` 固定为 `{status, summary, artifacts, need_input, issues}`；
  `NEED_INPUT` 由宿主立即结束本轮，不由主 Agent 决定是否忽略。
- `ToolOutcome` 固定为 `{status, content, artifact, duration_ms, error_code}`，
  状态集合为 `OK | EMPTY | ERROR | TIMEOUT | SKIPPED | NEEDS_AUTH | DENIED`。
  原始工具数据进入 artifact，模型只收到限量摘要。
- AgentRunner 对工具调用设步数、整轮截止时间、并发和 artifact 大小上限；
  第三方工具结果始终作为不可信 `tool` 消息进入下一轮。

2026-12-14 起，每次进入 `/api/agent/chat` 的对话轮次还会在 MySQL
`agent_turn_traces` 留下唯一的一条隐私受限观测行：记录请求类型、整轮与首文本
延迟、结束原因、模型/token、工具成功率所需的 span、delegate 及子 Agent 工具，
但不记录消息、prompt、工具参数、artifact 数据或凭据；聚合 API 和
`scripts/metrics_report.py` 共用 Python 线性插值百分位计算。

---

## 7. 对话、记忆与插件存储层

### 7.1 唯一事实源与派生索引

MySQL 是业务事实的唯一真相源；Elasticsearch 只保存可由 MySQL 全量重建的
检索副本。Redis 不再承担事实或消息队列职责。

| 层 | 内容 | 存储 | 写入方式 |
|---|---|---|---|
| 行程状态 | `TravelState`、锁定项、字段版本 | MySQL `trips` | 每轮同步，字段级置信度仲裁 |
| 会话 | `conversations`、`conversation_messages`、`conversation_topics` | MySQL | 追加写，话题/轮次可追溯 |
| artifact | 航班、酒店、POI、行程卡片原始数据 | MySQL `artifacts` | 工具返回时先落库再发 SSE |
| 长期记忆 | `memory_items`（scope/category/source/status/evidence） | MySQL | 规则写 active；模型只能提 proposed |
| 凭据与启停 | `plugin_credentials`、`plugin_user_state` | MySQL | Fernet 加密；按 `user_id + plugin_id` 隔离 |
| 检索 | 对话消息、话题块、记忆 | ES `conv_messages` / `conv_topics` / `memory_items` | 同事务 outbox → worker |

### 7.2 Outbox 与重建

```text
MySQL business write ── same transaction ──► outbox
                                               │
                         lifecycle outbox worker
                                               ▼
                                      Elasticsearch indices

scripts/reindex_from_mysql.py ───────────────┘ full rebuild
```

ES 延迟不影响当前事实读取：最近轮次本来就在上下文原文中。ES 不可用时，
`history_search` 返回 `ERROR`，不能用空结果伪装“没有找到”；其余对话与规划
功能继续工作。

### 7.3 已移除的旧混合记忆路径

2026-12-09 的实现删除了 `src/memory/` 下旧的 Redis Memories、Redis Streams
MQ、正则分类器、ES 向量记忆写入、MySQL 用户画像 store 与 `memory_node`。
旧 `user_profiles` 数据由迁移转入 `memory_items`，不再保留双写或影子索引。
`conversation_messages`、`conversation_topics` 与 `memory_items` 的
`user_id` 过滤由查询层强制附加。

---

## 8. 数据模型

### 7.1 核心实体关系

```
TripState
  ├── request_id: str
  ├── raw_query: str
  ├── parsed ──────────► ParsedConstraint
  │                       ├── dest: str
  │                       ├── days: int
  │                       ├── budget_cny: int | None
  │                       ├── start_date: str | None
  │                       ├── members: list[str]
  │                       ├── interests: list[str]
  │                       └── constraints: list[str]
  │
  ├── searches ─────────► dict { flights, hotels, attractions }
  │
  ├── knowledge ────────► list[KnowledgeChunk]
  │                        ├── content: str
  │                        ├── src: str
  │                        ├── score: float
  │                        └── metadata: dict
  │
  ├── itinerary ────────► Itinerary
  │                        ├── title: str
  │                        ├── total_cost_estimate: float
  │                        ├── status: "ok" | "partial" | "error"
  │                        └── days: list[DayPlan]
  │                             ├── day_index: int
  │                             ├── theme: str
  │                             ├── cost_estimate: float
  │                             └── items: list[PlanItem]
  │                                  ├── type: "poi"|"transport"|"meal"|"stay"
  │                                  ├── name: str
  │                                  ├── time: str | None
  │                                  ├── duration_min: int | None
  │                                  ├── cost: float
  │                                  ├── lat/lng: float | None
  │                                  └── source: str ← 关键：来源标注
  │
  ├── errors: list[str]
  ├── context: str | None
  └── previous_itinerary: Itinerary | None
```

### 7.2 关键设计原则

- **来源必填**：每个 `PlanItem.source` 标注来源（`search:flights` / `rag:东京攻略.md` / `llm:推理`），确保可解释性
- **坐标可选**：交通和住宿可能无坐标，地图只渲染有 `lat/lng` 的 POI
- **状态三值**：`itinerary.status` 区分 `ok`（完整）、`partial`（有降级）、`error`（生成失败）

---

## 9. 前端架构

### 8.1 组件树

```
App.vue
├── [首页状态] InputPanel (mode="landing")
│     ├── 大输入框 + 示例按钮
│     └── 进度条（el-steps，4阶段）
│
└── [对话状态]
    ├── .left-panel (55%)
    │   ├── .itinerary-section
    │   │   └── ItineraryCard
    │   │         └── PlanItemRow (×N，点击触发地图联动)
    │   └── .map-section
    │       └── ItineraryMap (Leaflet，POI 标注 + flyTo)
    │
    └── .right-panel (45%)
        └── ChatPanel
              ├── 消息气泡列表（自动滚动）
              └── 输入框 + 发送按钮
```

### 8.2 状态管理

使用 Vue 3 `ref` / `computed`，无状态管理库（单页简单场景）：

```typescript
// App.vue 核心状态
const started = ref(false)                    // 首页 / 对话状态切换
const loading = ref(false)                    // 请求中
const sessionId = ref<string | null>(null)    // 多轮会话 ID
const messages = ref<ChatMessage[]>([])       // 对话历史
const itinerary = ref<Itinerary | null>(null) // 当前行程
const activePOI = ref<PlanItem | null>(null)  // 地图联动选中项
const error = ref<string | null>(null)        // 错误信息
const activeStep = ref(0)                     // 进度条位置
```

### 8.3 页面布局

```
首页状态：
┌────────────────────────────────────────────────┐
│                                                │
│              🧳 TripFlow                       │
│        说一句话，出行程单                        │
│                                                │
│         ┌────────────────────────┐             │
│         │  输入框                  │             │
│         └────────────────────────┘             │
│                                                │
│    [东京玩3天] [大阪4天美食] [京都2天]          │
│                                                │
│              [生成行程] 按钮                    │
└────────────────────────────────────────────────┘

对话状态：
┌──────────────────────────┬──────────────────────┐
│  行程单 (55%)            │  对话 (45%)          │
│  ┌────────────────────┐  │  ┌──────────────────┐│
│  │ 第1天 · 浅草       │  │  │ 💬 用户: 东京...││
│  │  🏯 浅草寺 10:00   │  │  │                  ││
│  │  🍜 仲见世 12:00   │  │  │ 🤖 系统: 已生成 ││
│  │  🏨 浅草酒店       │  │  │                  ││
│  └────────────────────┘  │  │ 💬 用户: 第二天  ││
│  ┌────────────────────┐  │  │                  ││
│  │ 第2天 · 银座       │  │  │ 🤖 系统: 已调整 ││
│  └────────────────────┘  │  │                  ││
│                          │  │ ┌──────────────┐ ││
│  🗺️ 地图 (300px)        │  │ │ 输入框        │ ││
│  ┌────────────────────┐  │  │ └──────────────┘ ││
│  │ Leaflet + Esri     │  │  └──────────────────┘│
│  │ 📍浅草寺 📍筑地    │  │                      │
│  └────────────────────┘  │                      │
└──────────────────────────┴──────────────────────┘
```

### 8.4 交互细节

- **地图联动**：点击行程项 → `ItineraryMap.flyTo(lat, lng, 14)`，选中标记高亮
- **自动滚动**：ChatPanel 监听消息数量变化，`nextTick` 后滚到底部
- **进度模拟**：提交后启动 800ms/步的定时器，模拟 4 阶段进度反馈
- **超时处理**：180s 超时，显示"请求超时，请重试"
- **地图瓦片**：Esri World Street Map（国内加载快，免费）

---

## 10. API 契约

### 9.1 `POST /api/plan`

单次行程规划（Phase 1 遗留，兼容旧前端）。

**请求：**
```json
{ "raw_query": "东京玩3天预算5000" }
```

**响应（成功）：**
```json
{
  "title": "东京3日美食之旅",
  "total_cost_estimate": 4200,
  "status": "ok",
  "days": [
    {
      "day_index": 1,
      "theme": "浅草·传统街区",
      "cost_estimate": 1200,
      "items": [
        { "type": "poi", "name": "浅草寺", "time": "10:00", "cost": 0, "lat": 35.7148, "lng": 139.7967, "source": "rag:东京攻略.md" }
      ]
    }
  ]
}
```

**响应（失败）：**
```json
{ "error": "生成失败", "errors": ["意图解析失败: ..."] }
```

### 9.2 `POST /api/chat`

多轮对话（当前主入口）。

**请求：**
```json
{ "query": "东京玩3天预算5000", "session_id": null }
// 第二轮：{ "query": "第二天放慢点", "session_id": "sess_fbef1414" }
```

**响应（成功）：**
```json
{
  "session_id": "sess_fbef1414",
  "reply": "已生成3天行程，总花费¥4200",
  "itinerary": { /* Itinerary 结构 */ },
  "history": [
    { "role": "user", "content": "东京玩3天预算5000" },
    { "role": "assistant", "content": "已生成3天行程，总花费¥4200" }
  ]
}
```

**响应（失败）：**
```json
{
  "session_id": "sess_fbef1414",
  "reply": "生成失败，请重试",
  "itinerary": null,
  "history": [ /* 保留历史消息 */ ]
}
```

### 9.3 `POST /api/agent/chat` 与插件 API

`POST /api/agent/chat` 接受 `message`、`confirm`、`lock` 三者之一，返回
`text/event-stream`。事件包括 `session`、`intent`、`text_delta`、`tool_call`、
`tool_result`、`artifact`、`progress`、`need_input`、`confirm_required`、
`auth_required`、`done`、`error`。

插件管理接口均要求登录和 `X-Requested-With: XMLHttpRequest`：

- `GET /api/plugins`
- `PUT /api/plugins/{id}/enabled`
- `PUT|DELETE /api/plugins/{id}/auth`
- `POST /api/plugins/{id}/test`
- `POST /api/plugins/custom`
- `PUT|DELETE /api/plugins/custom/{id}`
- `POST /api/plugins/custom/{id}/test`
- `GET /api/plugins/custom/{id}/export`

凭据提交到 `/auth`，创建或编辑表单不接受凭据值，任何响应与导出 zip 都不回显
凭据。

### 9.4 `GET /api/health`

```json
{ "status": "ok" }
```

---

## 11. 错误处理

### 10.1 错误处理矩阵

| 场景 | 层 | 处理方式 |
|------|-----|---------|
| 模型调用失败 | Agent | 日志记录，写入 `errors` 列表，继续执行 |
| 搜索工具超时 | search_agent | 写入 errors，标注"搜索不可用" |
| 意图解析失败 | parse_agent | 返回错误信息给用户，要求重新输入 |
| 子 Agent 失败 | Orchestrator | 降级为 `status: "partial"`，不整体崩溃 |
| 请求超时 (>180s) | 前端 | 显示"请求超时，请重试"，保留上次对话 |
| 网络断开 | 前端 | 显示"无法连接服务器" |
| 后端错误 | 前端 | 系统气泡显示"生成失败，请重试" |
| 空输入提交 | 前端 | 按钮禁用，提示"请输入内容" |
| 第一轮提交 | ChatSession | 不传 session_id，后端自动创建 |
| 后续提交 | ChatSession | 传 session_id，后端读取上下文 |

### 10.2 多轮对话错误场景

```
问题：第二轮查询 "第二天放慢点" 不包含目的地
                                    ↓
parse_agent 收到 { context: "用户: 东京玩3天...\n系统: 已生成...",
                   raw_query: "第二天放慢点" }
                                    ↓
LLM 从对话历史推断 dest=东京，继续解析
```

---

## 12. 配置与扩展

### 11.1 LLM 配置 (`config/models.yaml`)

```yaml
default_model: claude
models:
  claude:
    api_type: anthropic
    model: claude-sonnet-5-20251001
    api_key_env: ANTHROPIC_API_KEY
    max_tokens: 4096
    temperature: 0.3
  qwen:
    api_type: openai_compatible
    model: qwen-max
    api_key_env: DASHSCOPE_API_KEY
    base_url: https://dashscope.aliyuncs.com/compatible-mode/v1
    max_tokens: 4096
    temperature: 0.3
```

远程插件运行限制位于 `config/config.yaml`：

```yaml
plugins:
  custom_max_per_user: 10
  call_timeout_s: 30
  result_max_bytes: 1000000
  max_redirects: 5
```

对应环境变量为 `TRIPFLOW_CUSTOM_PLUGIN_MAX_PER_USER`、
`TRIPFLOW_PLUGIN_CALL_TIMEOUT_S`、`TRIPFLOW_PLUGIN_RESULT_MAX_BYTES`、
`TRIPFLOW_PLUGIN_MAX_REDIRECTS`。`TRIPFLOW_SSRF_ALLOW_LOOPBACK=1` 只在
`TRIPFLOW_ENV=dev` 时允许全部解析结果为 loopback，供本地 MCP 集成测试使用；
默认仍拒绝 loopback，生产环境永不生效。

### 11.2 扩展点

| 扩展点 | 说明 | 改什么 |
|--------|------|--------|
| 新增数据源 | 实现新 MCP Server 工具 | 新增工具函数，编排层零改动 |
| 切换 LLM 模型 | 配置驱动 | 改 `models.yaml`，零代码改动 |
| 新增 Agent | 在 LangGraph 图中加节点 | 新增 Agent 文件 + 改 `orchestrator.py` |
| 替换真实 API | MCP Server 替换为真实实现 | 只改 `mcp_server.py` |
| 支持多用户 | 会话持久化 | 替换 `_sessions` 内存字典为数据库 |
| 流式输出 | SSE 渐进返回 | 后端加 SSE 端点，前端改 Axios 为 EventSource |
| 地图换源 | 高德/百度地图 | 只改 `ItineraryMap.vue` 的瓦片 URL |

---

## 附录：启动方式

```bash
# 1. 启动基础设施（Redis + MySQL + ES，含 IK 分词插件）
#    这一步会：拉 IK 插件包 → 构建 ES 镜像 → 起三件套 → 等健康 → 建索引
./scripts/dev_up.sh

# 2. 索引攻略知识到 ES（迁移后首次运行）
python -c "import asyncio; from src.rag_store import RAGStore; asyncio.run(RAGStore().index_all())"

# 3. 后端（开发模式，热重载）
uvicorn src.api:app --reload --port 8000

# 4. 前端（开发模式，热重载）
cd frontend && npm run dev

# 5. 运行测试
python -m pytest tests/ -v --tb=short

# 6. 构建前端
cd frontend && npx vite build
```

### 基础设施版本（版本必须成对，勿单独升级）

| 组件 | 版本 | 说明 |
|------|------|------|
| Elasticsearch | 8.19.23 | `-linuxarm64` 变体；ARM 机器上不要用无后缀 tag |
| analysis-ik | 8.19.23 | **必须与 ES 完全同版本**，见 `Dockerfile` 注释 |
| Python 客户端 | `elasticsearch>=8.19,<9` | 大版本必须与服务端一致，9.x 连 ES 8 会直接报错 |
| Redis | 8.10.1-alpine | `-linuxarm64` 变体 |
| MySQL | 8.4.11 | `-linuxarm64` 变体 |

镜像源统一走华为 SWR（`swr.cn-north-4.myhuaweicloud.com/ddn-k8s/docker.io/`）。
