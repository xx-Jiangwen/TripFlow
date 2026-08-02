# 旅行规划 Agent（Web）产品需求文档 PRD

> 版本：v0.1（开发指导级） ｜ 状态：Draft ｜ 日期：2026-08-01 ｜ 作者：Solo 开发者
> 关联目标：对标腾讯 AI 智能体（Multi-Agent System）岗位能力栈

---

## 1. 文档信息

| 项 | 内容 |
|----|------|
| 产品名称 | 旅行规划 Agent（内部代号：TripFlow） |
| 形态 | Web 网页应用（前端薄壳 + Python Agent 后端） |
| 文档类型 | 开发指导级 PRD（功能规格 + 数据模型 + API 契约 + 验收标准） |
| v1 范围 | 中等：MVP + 搜索比价 MCP Server + RAG 攻略库 |
| 目标用户 | 通用自由行人群（不限定特定人群） |
| 技术栈 | Python 3.12 / FastAPI / LangGraph / Chroma / Vue3(或React) / Mock 数据起步 |

---

## 2. 产品概述

### 2.1 背景
当前 ToC 旅行规划工具多为"搜索 + 罗列"，用户仍需自行拼装行程。本产品以 **Multi-Agent 协作** 为核心，用户用一句话描述需求（"东京玩一周、预算 5000、喜欢美食"），系统自动完成意图解析 → 机酒景点搜索比价 → 攻略知识检索 → 行程编排，输出结构化逐日行程。

### 2.2 一句话价值
**"说一句话，出行程单"** —— 把零散的搜索、比价、攻略、排期，交给一组会协作的 AI Agent。

### 2.3 目标用户（通用自由行）
- 覆盖大众自由行用户，不限定亲子 / 穷游 / 商务等细分人群
- 核心诉求：省时间、信息整合、预算可控、方案可解释

### 2.4 北极星指标（v1）
- **任务完成率**：用户一句话输入后，能产出可用行程单的比例 ≥ 80%
- **首行程时延**：从提交到返回首版行程 ≤ 15s（Mock 数据下）
- **可解释性**：行程中每个安排至少携带 1 条来源/理由

---

## 3. 用户场景与用户故事

| # | 角色 | 场景 | 用户故事 |
|---|------|------|----------|
| US-1 | 自由行新手 | 想去陌生城市但不懂怎么排 | 作为用户，我希望输入"XXXX 玩 5 天预算 4000"，系统给我一份每天去哪、住哪、花多少的行程 |
| US-2 | 性价比党 | 担心超预算 | 作为用户，我希望行程自动标注预估花费，并在超预算时给出降级建议 |
| US-3 | 信息焦虑者 | 怕踩坑 | 作为用户，我希望行程里的景点/注意事项带上攻略来源，我能点开看依据 |
| US-4 | 改期用户 | 计划有变 | 作为用户，我希望能对已生成行程提修改（"第二天太满，放慢点"），系统局部重排 |

---

## 4. 功能需求总览

| 模块 | 功能 | 优先级 | v1 是否包含 |
|------|------|--------|------------|
| 调度 | Orchestrator 多 Agent 编排 | P0 | ✅ |
| 解析 | 意图解析（ReAct → 结构化约束） | P0 | ✅ |
| 搜索 | 搜索比价 Agent（MCP Server） | P0 | ✅（Mock） |
| 知识 | RAG 攻略检索 | P1 | ✅ |
| 编排 | 行程规划 Agent（PlanAct） | P0 | ✅ |
| 展示 | Web 行程单 + 地图 + 花费 | P0 | ✅ |
| 预算 | 预算沙箱优化 | P2 | ❌（后续） |
| 流式 | SSE 流式渐进生成 | P1 | ⚠️ 建议 Phase2 补 |
| 评估 | 行程质量打分 | P2 | ❌（后续） |
| 多租户 | 用户账户 / 历史 | P2 | ❌（后续） |

---

## 5. 功能需求详细规格（FR）

### FR-01 Orchestrator 主调度（P0）
- **描述**：接收用户原始输入，拆解为结构化任务，并行/串行派发至各专家 Agent，聚合结果。
- **输入**：`TripRequest.raw_query`
- **处理逻辑**：
  1. 调用意图解析 Agent 得到 `ParsedConstraint`
  2. 并行调用：搜索比价 Agent（航班/酒店/景点）、RAG 攻略 Agent
  3. 调用行程规划 Agent 聚合生成 `Itinerary`
- **输出**：`Itinerary`（含每日计划、花费、来源）
- **异常处理**：任一子 Agent 失败时，降级为"部分结果 + 提示"，不整体失败。

### FR-02 意图解析 Agent（ReAct，P0）
- **描述**：用 ReAct 循环把自然语言转成结构化约束 JSON。
- **输出 Schema**：
```json
{
  "dest": "东京",
  "days": 7,
  "budget_cny": 5000,
  "start_date": "2026-10-01",
  "members": ["成人"],
  "interests": ["美食", "慢节奏"],
  "constraints": ["不坐红眼航班"]
}
```
- **ReAct 步骤**：思考 → 必要时调用校验工具（如目的地合法性） → 输出。
- **校验**：`dest` 必须在支持城市白名单内，否则反问用户。

### FR-03 搜索比价 Agent（MCP，P0，Mock）
- **描述**：通过 MCP 协议接入航班/酒店/景点数据源，返回结构化比价结果。
- **v1 实现**：本地 Mock MCP Server 返回假 JSON，接口契约与真实一致，后续仅替换 Server。
- **工具清单**：
  - `search_flights(origin, dest, date) → Flight[]`
  - `search_hotels(city, checkin, checkout, max_price) → Hotel[]`
  - `search_attractions(city, interests) → Attraction[]`
- **决策**：由 LLM 通过 Function Calling 决定调用顺序与筛选条件（如"先查最便宜的到达日航班"）。

### FR-04 知识 RAG Agent（P1）
- **描述**：检索公开旅游攻略、签证、注意事项，注入行程规划上下文。
- **数据源**：本地 Markdown 攻略语料（可来自公开网页抓取，v1 用手写/样例语料）。
- **流程**：分块 → 向量化（embedding） → 存入 Chroma → 检索 top-k → 重排 → 注入 prompt。
- **典型查询**：`{dest} 带老人出行注意事项`、`{dest} 签证材料`、`{dest} 美食街区`。
- **输出**：`KnowledgeChunk[]`（含来源链接/文件名）。

### FR-05 行程规划 Agent（PlanAct，P0）
- **描述**：汇总搜索 + RAG 结果，先规划骨架再逐步填充，生成结构化逐日行程。
- **逻辑**：
  1. Plan：确定每日主题与城市分区
  2. Act：为每天填充具体 POI、交通、餐饮、住宿
  3. 避峰：依据景点热度做时间错配
- **输出**：`Itinerary`（见数据模型）。

### FR-06 行程展示与导出（Web，P0）
- **描述**：Web 端以"对话输入 + 行程卡片 + 地图标注 + 花费汇总"呈现。
- **能力**：查看逐日行程、点击 POI 看攻略来源、导出 Markdown/PDF。

---

## 6. 非功能需求（NFR）

| 类别 | 要求 |
|------|------|
| 性能 | Mock 数据下首版行程 ≤ 15s；单请求内存占用可控 |
| 并发 | v1 单用户为主，后端需支持至少 5 并发不崩溃 |
| 可解释 | 每个行程项携带 `source` 字段（搜索结果 / 攻略 chunk） |
| 容错 | 子 Agent 失败降级而非整体失败；超时兜底返回已有结果 |
| 隐私 | v1 不发真实个人数据到外部；Mock 数据本地闭环 |
| 可观测 | 关键节点打日志（解析结果、搜索调用、生成耗时） |
| 可扩展 | MCP Server 可插拔；新增数据源仅加一个 Server |

---

## 7. 系统架构

```mermaid
flowchart TD
    U[用户 / Web前端] -->|HTTP POST /api/plan| API[FastAPI 网关]
    API --> ORC[Orchestrator LangGraph]
    ORC --> INT[意图解析 Agent ReAct]
    ORC --> SEA[搜索比价 Agent MCP Client]
    ORC --> RAG[RAG 攻略 Agent]
    ORC --> PLN[行程规划 Agent PlanAct]
    SEA --> MCPS[(Mock MCP Server\n航班/酒店/景点)]
    RAG --> VEC[(Chroma 向量库)]
    PLN --> IT[Itinerary 结构化结果]
    IT --> API --> U
```

---

## 8. 数据模型

### 8.1 核心实体
| 实体 | 关键字段 |
|------|----------|
| `TripRequest` | id, user_id, raw_query, parsed, created_at |
| `ParsedConstraint` | dest, days, budget_cny, start_date, members[], interests[], constraints[] |
| `Itinerary` | id, request_id, title, days[], total_cost_estimate, status |
| `DayPlan` | day_index, date, theme, items[], cost_estimate |
| `PlanItem` | type(poi/transport/meal/stay), name, time, duration_min, cost, lat, lng, source |
| `SearchResult` | source, type, payload, price, link |
| `KnowledgeChunk` | id, content, embedding, metadata{city, topic, src} |

### 8.2 示例：Itinerary（节选）
```json
{
  "id": "it_001",
  "title": "东京 7 日美食慢游",
  "total_cost_estimate": 4680,
  "days": [
    {
      "day_index": 1,
      "theme": "浅草·传统街区",
      "cost_estimate": 620,
      "items": [
        {"type": "poi", "name": "浅草寺", "time": "10:00", "duration_min": 90, "cost": 0, "lat": 35.7148, "lng": 139.7967, "source": "rag:东京攻略.md"},
        {"type": "meal", "name": "仲见世美食街", "time": "12:00", "cost": 120, "source": "search:attractions"}
      ]
    }
  ]
}
```

---

## 9. API 契约

### 9.1 `POST /api/plan`
请求：
```json
{ "raw_query": "东京玩一周预算5000喜欢美食" }
```
响应（同步 / 或返回 task_id 异步）：
```json
{ "itinerary_id": "it_001", "status": "ok", "itinerary": { ... } }
```

### 9.2 `GET /api/plan/{itinerary_id}`
返回已保存行程完整结构。

### 9.3 `POST /api/chat`（SSE，Phase2 建议补充）
以 `text/event-stream` 渐进返回：解析结果 → 搜索进度 → 逐日行程片段。
事件示例：
```
event: parse\ndata: {"dest":"东京","days":7}\n\n
event: day\ndata: {"day_index":1,"theme":"浅草"}\n\n
```

### 9.4 `POST /api/tools/search`（内部）
封装对 MCP Server 的调用，供 Orchestrator 使用。

### 9.5 `GET /api/health` → `{"status":"ok"}`

---

## 10. MCP Server 规格（Mock）

| 工具 | 入参 | 出参 | Mock 行为 |
|------|------|------|-----------|
| `search_flights` | origin, dest, date | Flight[]{price, airline, time} | 返回 2-3 条固定航班 |
| `search_hotels` | city, checkin, checkout, max_price | Hotel[]{name, price, rating} | 返回 2-3 家酒店 |
| `search_attractions` | city, interests[] | Attraction[]{name, rating, duration_min} | 按城市返回景点库 |

> 契约稳定：v2 接真实 API 时仅替换 Server 实现，Orchestrator 与前端不变。

---

## 11. RAG 知识库规格

- **语料来源**：v1 用本地 `data/guides/*.md`（手写/样例公开攻略，注意版权）。
- **分块**：按标题/段落切分，chunk ≈ 300-500 字。
- **向量化**：默认 OpenAI / 本地 embedding 模型，维度对齐 Chroma。
- **检索**：top-k=5，可选简单重排（按城市/主题过滤）。
- **注入**：将召回 chunk 作为上下文拼入行程规划 prompt，并保留来源标注。

---

## 12. 前端（Web）规格

| 模块 | 说明 |
|------|------|
| 输入区 | 文本输入框 + 示例语料按钮 |
| 对话/进度 | 展示解析结果与 Agent 进度（可选折叠） |
| 行程视图 | 逐日卡片，含时间轴、花费、地图标记 |
| 地图 | Leaflet + OSM（无需 Key），标注 POI 坐标 |
| 来源 | 每个行程项可展开看攻略/搜索来源 |
| 导出 | 一键导出 Markdown（PDF 后续） |

---

## 13. 验收标准（AC）

| FR | 验收条件 |
|----|----------|
| FR-01 | 给定合法 query，系统返回含 ≥3 天计划的 Itinerary，且子 Agent 失败时不整体报错 |
| FR-02 | 解析输出严格符合 `ParsedConstraint` Schema；非法 dest 触发反问 |
| FR-03 | 能经 MCP 调用三个搜索工具并返回结构化结果；替换为真实 Server 时编排层零改动 |
| FR-04 | 对"{dest} 注意事项"类查询，能召回相关 chunk 并标注来源 |
| FR-05 | 生成的行程每日有主题、有具体 POI 与花费，且避峰逻辑生效 |
| FR-06 | Web 端能展示行程卡片 + 地图标注 + 花费汇总，并可导出 Markdown |

---

## 14. 里程碑 / 路线图

| 阶段 | 范围 | 交付物 | 状态 |
|------|------|--------|------|
| Phase 0 | Orchestrator + 意图解析 + 行程规划（单链路，Mock） | 能"说话→出行程"的 CLI 工具 | ✅ 已完成 |
| Phase 1（v1） | + 搜索比价 MCP Server + RAG 攻略库 + Web 前端 | 中等完整度 Web Demo | ✅ 已完成 |
| Phase 2 | + SSE 流式 + 预算沙箱优化 | 体验升级 | ⏳ 待开始 |
| Phase 3 | + 质量评估 + 多租户/历史 + 真实 API 接入 | 生产级 | ⏳ 待开始 |

---

## 15. 风险与开放问题

- **数据版权**：RAG 语料须用自有/授权内容，避免抓取未授权攻略。
- **真实 API**：v1 全 Mock，接真实机票/酒店需 Key 与配额，列为 Phase 3。
- **地图合规**：国内上线地图需资质，v1 本地 demo 用 OSM 即可。
- **流式取舍**：SSE 提升演示效果但增加前端复杂度，建议 Phase 2 补。
- **预算逻辑**：完整预算沙箱（P2）暂不纳入 v1，避免范围蔓延。

---

## 16. 附录：Prompt 设计规范

> 本章为各 Agent 的提示词与工具契约规范，是 Multi-Agent 系统的"源代码"。所有 Agent 共享以下底层约束。

### 16.1 全局约束（适用所有 Agent）
- **语言**：默认中文输出；城市/专有名词保留原文。
- **禁止幻觉**：未经验证的信息不得作为事实陈述；搜索类结论必须来自工具返回。
- **来源必填**：任何行程项、注意事项、价格，必须在 `source` 字段标注来源（`search:<tool>` / `rag:<file>` / `llm:推理`）。
- **结构化输出**：除对话型 Agent 外，一律输出 JSON，且严格符合对应 Schema。
- **失败即降级**：工具不可用或超时，返回 `{"ok": false, "fallback": ...}` 而非抛错中断。

### 16.2 Orchestrator（FR-01）
- **形态**：LangGraph 状态机，非纯 prompt。状态 `TripState = {request, parsed, searches, knowledge, itinerary, errors}`。
- **节点编排**：`parse → [search_parallel, rag_parallel] → plan → assemble`
- **调度要点**：
  - 解析结果合法才进入搜索；任一子任务失败写入 `errors` 并继续，最终聚合时标注"部分结果"。
  - 派发搜索任务时，将 `ParsedConstraint` 作为上下文注入各子 Agent。

### 16.3 意图解析 Agent（FR-02，ReAct）
**System Prompt（节选）**
```
你是将用户自然语言转为结构化旅行约束的解析器。
使用 ReAct 范式：先 Thought 思考，再 Action 调用工具校验，最后输出 JSON。
仅输出符合 Schema 的 JSON，不要解释。
Schema:
{
  "dest": "城市名(必须在支持白名单)",
  "days": int(1-30),
  "budget_cny": int|null,
  "start_date": "YYYY-MM-DD|null",
  "members": ["成人"|"儿童"|"老人"],
  "interests": [string],
  "constraints": [string]
}
规则：
- dest 不在白名单时，输出 {"ok":false,"ask":"请确认目的地，支持：东京/大阪/..."}
- 推断值需在 constraints 中注明"推测"。
```
**ReAct 示例**
```
Thought: 用户要去东京玩一周预算5000，需校验东京是否在白名单。
Action: validate_dest("东京")
Observation: ok
Thought: 可输出结构化约束。
Action: finish
```

### 16.4 搜索比价 Agent（FR-03，MCP 工具契约）
以下三个工具由 Mock MCP Server 提供，Agent 通过 Function Calling 决策调用顺序与筛选。

```json
// search_flights
{
  "name": "search_flights",
  "description": "查询指定日期从 origin 到 dest 的航班",
  "parameters": { "origin": "string", "dest": "string", "date": "YYYY-MM-DD" },
  "returns": "[{airline, price_cny, depart, arrive, duration_min}]"
}
// search_hotels
{
  "name": "search_hotels",
  "description": "按城市与预算查询酒店",
  "parameters": {
    "city": "string", "checkin": "YYYY-MM-DD",
    "checkout": "YYYY-MM-DD", "max_price": "int|null"
  },
  "returns": "[{name, price_cny_per_night, rating, area}]"
}
// search_attractions
{
  "name": "search_attractions",
  "description": "按城市与兴趣返回景点",
  "parameters": { "city": "string", "interests": ["string"] },
  "returns": "[{name, rating, duration_min, category, lat, lng}]"
}
```
**Agent 决策 prompt 要点**：优先查到达日航班与住宿，再按 interests 查景点；价格超预算时主动降档并在结果标注。

### 16.5 知识 RAG Agent（FR-04）
**System Prompt（节选）**
```
你是旅行攻略检索器。给定 (city, topic)，从向量库检索相关 chunk。
检索后用 1-2 句中文摘要回答，并严格标注来源文件名。
禁止编造攻略；无相关 chunk 时回答"暂无可靠攻略"。
输出：{"answer": string, "chunks": [{content, src, score}]}
```

### 16.6 行程规划 Agent（FR-05，PlanAct）
**System Prompt（节选）**
```
你是行程编排器，使用 PlanAct：先规划每日主题骨架，再填充具体项。
输入：parsed 约束 + searches 搜索结果 + knowledge 攻略。
输出严格符合 Itinerary Schema（见第8章），每日含 theme 与 items。
规则：
- 相邻 POI 按地理就近排布，标注 lat/lng 用于地图。
- 每天 cost_estimate 之和不得显著超过 budget_cny（超则降级并说明）。
- 每个 item 必填 source；避峰：热门景点安排在非高峰时段。
- 不输出解释，仅输出 JSON。
```

---

## 17. 附录：术语
- **Multi-Agent**：多个专精 Agent 协作完成复杂任务。
- **Orchestrator**：负责调度与聚合的主 Agent。
- **ReAct / PlanAct**：推理范式（推理-行动循环 / 先规划再执行）。
- **MCP**：Model Context Protocol，工具接入标准协议。
- **RAG**：检索增强生成，先检索知识再生成。
- **SSE**：Server-Sent Events，服务端向浏览器流式推送。
