# Changelog

TripFlow 版本迭代记录 — 按时间倒序。

---

## 2026-08-02 — 多轮对话与界面改版 (v0.2)

**对应设计文档：** `docs/superpowers/specs/2026-08-02-multi-turn-chat.md`

### 新功能

- **ChatSession 管理器** (`src/chat_session.py`)：内存级会话存储，支持多轮对话上下文（5轮/10条消息截断）
- **`POST /api/chat` 端点**：新增对话式 API，接收 `{query, session_id}` 返回 `{session_id, reply, itinerary, history}`
- **ChatPanel 组件**：右侧聊天气泡面板，用户消息蓝色右对齐，系统消息灰色左对齐，自动滚动 + 打字中状态
- **首页布局重构**：首次访问显示居中大输入框（渐变背景），对话后切换到"左行程+地图 + 右对话"布局

### 功能增强

- **Orchestrator 支持对话上下文**：`run()` 增加 `context` 和 `previous_itinerary` 参数，注入到 `TripState`
- **plan_agent 注入上下文**：prompt 中嵌入最近5轮对话历史和上次行程摘要，LLM 可基于旧行程调整
- **parse_agent 多轮支持**：第二轮及之后查询不显式含目的地时，从对话历史推断
- **InputPanel 模式化**：新增 `mode` prop 区分 `landing`（首页大输入框）和 `chat`（仅进度条）两种模式

### 修复

- 地图瓦片源从 OpenStreetMap 替换为 **Esri World Street Map**，国内加载速度显著提升
- 多轮对话中 parse_agent 无法推断目的地导致解析失败

### 提交历史

```
d5a4adf fix: pass conversation context to parse_agent for multi-turn dialogue
610d08b fix: replace OSM tile source with Esri for faster loading in China
97a4c68 feat: restructure App.vue with landing/chat layout and multi-turn API
fd7ed58 refactor: adapt InputPanel for landing/chat modes
fc1515b feat: add ChatPanel component for multi-turn dialogue UI
cb42cd9 feat: inject conversation context and previous itinerary into plan_agent
95ec3f0 feat: pass conversation context and previous itinerary to orchestrator
2a25a9a feat: add /api/chat endpoint for multi-turn dialogue
b3bfe91 feat: add ChatSession manager for multi-turn dialogue
```

---

## 2026-08-02 — Phase 1 Web 前端 (v0.1)

**对应设计文档：** `docs/superpowers/specs/2026-08-02-phase-1-web-frontend.md`

### 新功能

- **FastAPI 后端** (`src/api.py`)：`POST /api/plan` 和 `GET /api/health` 端点，CORS 跨域支持
- **Vue 3 + TypeScript 前端工程**：Vite 构建，Element Plus UI 组件库，Axios HTTP 客户端
- **InputPanel 组件**：文本输入框 + 3 个示例按钮 + `el-steps` 四阶段进度条
- **ItineraryCard 组件**：逐日行程卡片，`el-collapse` 可折叠，包含时间、花费、来源标注
- **PlanItemRow 组件**：单项行程条目，类型标签（POI/美食/交通/住宿），点击触发地图联动
- **ItineraryMap 组件**：Leaflet 地图，POI 标记 + 弹窗，点击行程项 flyTo 联动
- **ExportButton 组件**：一键导出 Markdown，复制到剪贴板 + 下载 `.md` 文件
- **Orchestrator 阶段日志**：每个节点输出耗时、数据量统计，便于调试和性能分析

### 修复

- 前端请求超时从 30s 提升到 180s，适配 LLM 生成耗时
- plan_agent 缺少 `json` 导入修复
- 测试跳过无 API Key 场景，CI 友好

### 提交历史

```
1f2ee47 feat: add stage-level logging to orchestrator and API
8289edb fix: add back missing json import in plan_agent
d8905b7 fix: increase frontend timeout to 180s and optimize prompt size
e8bb039 feat: complete Phase 1 web frontend with FastAPI backend
6cf967e feat: integrate all components in App.vue
5b888e7 feat: add Markdown export button component
0e782ab feat: add Leaflet map component with POI markers
4b90f0f feat: add itinerary card and plan item components
bdcb1e5 feat: add InputPanel component with progress steps
43a6e1b feat: add frontend TypeScript types for itinerary
c491f20 feat: scaffold Vue3 frontend project
abf5b1c feat: add FastAPI backend for Phase 1 web frontend
```

---

## 2026-08-01 ~ 2026-08-02 — Phase 0 CLI 版 (v0.0)

**对应设计文档：** `docs/superpowers/specs/2026-08-01-phase-0-cli-design.md`

### 新功能

- **Multi-Agent 架构**：基于 LangGraph 状态机编排 4 个 Agent，`parse → [search, rag] 并行 → plan`
- **意图解析 Agent**（ReAct 范式）：将自然语言查询转为结构化 `ParsedConstraint`，支持城市白名单校验
- **搜索比价 Agent**（MCP Client）：Mock MCP Server 提供航班/酒店/景点三个工具，Function Calling 决策
- **RAG 知识 Agent**：Chroma 向量库检索攻略，按城市/主题过滤，top-k=5
- **行程规划 Agent**（PlanAct 范式）：先规划每日主题骨架，再填充具体 POI/交通/餐饮/住宿
- **CLI 入口** (`src/cli.py`)：`python -m src.cli "东京玩一周预算5000"` 交互式命令行输出
- **LLM 统一封装层**：支持 Claude / Qwen / OpenAI 切换，配置驱动
- **Mock MCP Server**：本地固定 JSON 数据，接口契约与真实一致，可插拔替换
- **RAG 知识库**：`data/guides/*.md` 语料，分块 → 向量化 → 检索 → 注入 prompt
- **数据模型**：Pydantic v2 模型（ParsedConstraint / Itinerary / DayPlan / PlanItem / TripState）

### 提交历史

```
d664e06 docs: mark Phase 0 as completed in PRD
b0e8a28 fix: make tests skip gracefully when API key is not configured
58d0b9e feat: add CLI entry point (Task 11)
bccf0b3 fix: add trailing newlines to orchestrator files
d0c0b1c Fix error duplication bug in orchestrator.py
3b2f1b7 Task 10: Orchestrator — LangGraph 状态机编排多 Agent
d0e5e8a feat: add Plan Agent (PlanAct) for itinerary generation
25efc0e Fix RAG agent: return list[KnowledgeChunk] instead of list[dict]
48c0b72 feat: add RAG Agent (Task 4) with Chroma vector store
1489c1b feat: add RAG store (Chroma) and seed guides
5b479a1 feat: add Mock MCP Server (Task 3)
5b479a1 fix: serialize Itinerary to JSON in search_agent prompt
7e5c3b1 feat: add search agent (Task 3)
2c940b2 feat: add parse agent (Task 2)
5d6f984 feat: add LLM module with config support
f3b92a1 feat: add project config and models
```

---

## 路线图

| 阶段 | 范围 | 状态 |
|------|------|------|
| Phase 0 | CLI 命令行版 + 核心 Agent 架构 | ✅ 已完成 |
| Phase 1 | Web 前端 + FastAPI 后端 | ✅ 已完成 |
| Phase 2 (v0.3) | 多轮对话 + 界面改版 | ✅ 已完成 |
| Phase 3 | SSE 流式 + 预算沙箱优化 | ⏳ 待开始 |
| Phase 4 | 质量评估 + 多租户 + 真实 API 接入 | ⏳ 待开始 |

> 详细路线图见 `TripFlow_产品需求文档.md` 第14章。