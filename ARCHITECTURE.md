# TripFlow 技术架构文档

> 最后更新：2026-08-07 | 对应版本：v0.3（混合记忆架构）

---

## 目录

1. [项目总览](#1-项目总览)
2. [目录结构](#2-目录结构)
3. [技术栈](#3-技术栈)
4. [系统架构](#4-系统架构)
5. [数据流](#5-数据流)
6. [Agent 架构](#6-agent-架构)
7. [混合记忆架构](#7-混合记忆架构)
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
│   ├── chat_session.py             # 对话会话管理（Redis 存储）
│   ├── cli.py                      # CLI 入口
│   ├── llm.py                      # LLM 调用封装层
│   ├── mcp_server.py               # Mock MCP Server
│   ├── models.py                   # Pydantic 数据模型
│   ├── orchestrator.py             # LangGraph 状态机编排
│   ├── rag_store.py                # RAG 知识库（Chroma/ES）
│   ├── memory/                     # 记忆系统模块
│   │   ├── __init__.py
│   │   ├── models.py               # 记忆数据模型
│   │   ├── embedding.py            # Embedding 抽象层
│   │   ├── redis_store.py          # Redis 短期记忆
│   │   ├── mysql_store.py          # MySQL 强事实 + 乐观锁
│   │   ├── es_store.py             # ES 统一检索（BM25+向量）
│   │   ├── memory_mq.py            # Redis Streams 消息队列
│   │   ├── memory_orch.py          # 记忆编排器
│   │   └── classifier.py           # 轻量状态变更分类器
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

---

## 7. 混合记忆架构

### 7.1 记忆分层

TripFlow 实现了生产级混合记忆架构，按数据类型和优先级分层存储：

| 层级 | 记忆类型 | 存储组件 | 优先级 | 准确性要求 |
|------|----------|----------|--------|-----------|
| L1 | 强事实结构化数据 | MySQL | 最高 | 100% 零容错 |
| L2 | 半结构化长文本 | ES (BM25) | 高 | 关键字精确召回 |
| L3 | 非结构化模糊语义 | ES (dense_vector) | 低 | 语义补充 |
| L4 | 短期对话上下文 | Redis | 基础 | 连贯性保障 |

### 7.2 记忆模块结构

```
src/memory/
├── models.py         # 记忆数据模型（UserProfile, MemoryDocument, SessionState, MemoryContext, MemoryEvent）
├── embedding.py       # Embedding 抽象（768 维，OpenAI 兼容）
├── redis_store.py     # Redis 短期记忆（对话缓存 + Session 状态机 + 临时缓存）
├── mysql_store.py     # MySQL 强事实存储（用户画像 + 版本号乐观锁）
├── es_store.py        # ES 统一检索（BM25 + 向量 kNN 混合，RRF 融合排序）
├── memory_mq.py       # Redis Streams 消息队列（异步记忆更新事件）
├── memory_orch.py     # 记忆编排器（主链路同步组装 + 旁路异步更新）
└── classifier.py      # 轻量状态变更分类器（规则引擎，可升级为小模型）
```

### 7.3 记忆流转

```
主链路（同步，RT < 500ms）：
  用户请求 → Redis(短期记忆) → MySQL(强事实) → ES(混合检索) → 优先级组装 → Prompt → LLM

旁路（异步，事件驱动）：
  用户输入 + LLM 输出 → Redis Streams (MQ) → 轻量分类器 → 异构存储更新

一致性兜底：
  L1: Session State 永远优先
  L2: 关键数据同步写入 MySQL（不走 MQ）
  L3: 双写 Redis 临时缓存（5min TTL）
  L4: 版本号乐观锁
```

### 7.4 记忆优先级

```
记忆读取优先级（从高到低）：
  1. Session State（会话内最新状态，Redis）
  2. Redis 临时缓存（双写兜底，5min TTL）
  3. MySQL 强事实（用户画像）
  4. ES 精确检索（BM25 结果）
  5. ES 向量检索（语义补充）
  6. Redis 对话缓存（基础上下文连贯性）
```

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

### 9.3 `GET /api/health`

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
# 1. 启动基础设施（Redis + MySQL + ES）
docker-compose up -d redis mysql es

# 2. 初始化 ES 索引
python scripts/init_es.py

# 3. 索引攻略知识到 ES（迁移后首次运行）
python -c "import asyncio; from src.rag_store import RAGStore; asyncio.run(RAGStore().index_all())"

# 4. 后端（开发模式，热重载）
cd /home/xiaoxin/TripFlow
uvicorn src.api:app --reload --port 8000

# 5. 前端（开发模式，热重载）
cd /home/xiaoxin/TripFlow/frontend
npm run dev

# 6. 运行测试
cd /home/xiaoxin/TripFlow
python -m pytest tests/ -v --tb=short -k "not (orchestrator_full or parse_agent_returns or plan_agent_returns or rag_agent_returns or search_agent_returns or llm_chat)"

# 7. 构建前端
cd /home/xiaoxin/TripFlow/frontend
npx vite build
```