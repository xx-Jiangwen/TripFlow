# Phase 0 CLI 设计文档

> 对应 PRD：TripFlow 产品需求文档 v0.1
> 日期：2026-08-01
> 状态：已批准待实现

## 1. 项目结构

```
TripFlow/
├── .claude/                     # Claude Code 配置
├── config/
│   ├── config.yaml              # 主配置（LLM、路径等）
│   └── models.yaml              # 模型配置（Claude/Qwen 切换）
├── data/
│   ├── guides/                  # RAG 攻略语料 (*.md)
│   └── mock/                    # Mock MCP 数据
├── docs/
│   └── superpowers/
│       └── specs/
│           └── 2026-08-01-phase-0-cli-design.md  # 本文档
├── src/
│   ├── agents/
│   │   ├── __init__.py
│   │   ├── parse_agent.py       # 意图解析 Agent（ReAct）
│   │   ├── search_agent.py      # 搜索比价 Agent（MCP Client）
│   │   ├── rag_agent.py         # 知识 RAG Agent
│   │   └── plan_agent.py        # 行程规划 Agent（PlanAct）
│   ├── orchestrator.py          # LangGraph 编排
│   ├── mcp_server.py            # Mock MCP Server
│   ├── rag_store.py             # Chroma 向量库封装
│   ├── models.py                # 数据模型（Pydantic）
│   ├── cli.py                   # CLI 入口
│   └── llm.py                   # LLM 调用封装（支持多模型）
├── pyproject.toml               # 项目依赖
├── .env.example                 # 环境变量模板
└── TripFlow_产品需求文档.md
```

## 2. 技术栈

| 层 | 选型 |
|----|------|
| 语言 | Python 3.12+ |
| 编排框架 | LangGraph |
| LLM 调用 | 统一封装层，支持 Claude / Qwen / OpenAI 切换 |
| 向量库 | Chroma（RAG 检索） |
| 数据模型 | Pydantic v2 |
| 配置 | YAML + .env（python-dotenv） |
| 依赖管理 | pip / pyproject.toml |

## 3. 核心数据模型

### TripState（LangGraph 状态）
```python
class TripState(BaseModel):
    request_id: str
    raw_query: str
    parsed: ParsedConstraint | None = None
    searches: dict | None = None
    knowledge: list | None = None
    itinerary: Itinerary | None = None
    errors: list[str] = []
```

### ParsedConstraint
```python
class ParsedConstraint(BaseModel):
    dest: str
    days: int
    budget_cny: int | None = None
    start_date: str | None = None
    members: list[str] = ["成人"]
    interests: list[str] = []
    constraints: list[str] = []
```

### PlanItem / DayPlan / Itinerary
```python
class PlanItem(BaseModel):
    type: str  # poi / transport / meal / stay
    name: str
    time: str | None = None
    duration_min: int | None = None
    cost: float = 0
    lat: float | None = None
    lng: float | None = None
    source: str  # search:<tool> / rag:<file> / llm:推理

class DayPlan(BaseModel):
    day_index: int
    theme: str
    date: str | None = None
    cost_estimate: float = 0
    items: list[PlanItem] = []

class Itinerary(BaseModel):
    title: str
    total_cost_estimate: float = 0
    days: list[DayPlan] = []
    status: str = "ok"  # ok / partial / error
```

## 4. LangGraph 编排流

### 图结构
```
parse → [search, rag] 并行 → plan → output
```

### 节点定义
- **parse_node**: 调用意图解析 Agent，将 raw_query 转为 ParsedConstraint
- **search_node**: 调用搜索比价 Agent（MCP Client），返回结构化搜索结果
- **rag_node**: 调用 RAG Agent，检索攻略知识
- **plan_node**: 调用行程规划 Agent，汇总前面结果生成 Itinerary

### 降级策略
- 每个节点包 try/except，失败时写入 `TripState.errors` 继续执行
- plan 节点会检查 `errors` 列表，在 itinerary 中标注"部分结果"
- 至少需要 parsed 成功才能继续；parsed 失败则直接返回错误

## 5. LLM 配置

### models.yaml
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
  openai:
    api_type: openai
    model: gpt-4o
    api_key_env: OPENAI_API_KEY
    max_tokens: 4096
    temperature: 0.3
```

### LLM 封装层
- `LLM` 类读取 models.yaml 初始化
- 统一 `async def chat(system, user) -> str` 接口
- 内部根据 api_type 分发到不同 SDK

## 6. CLI 入口

```
$ python -m src.cli "东京玩一周预算5000喜欢美食"
```

输出示例：
```
🧳 TripFlow - 旅行规划助手
═══════════════════════════════
📝 解析意图...
   → 目的地：东京
   → 天数：7天
   → 预算：5000元
   → 兴趣：美食

🔍 搜索比价...
   → 搜索到 3 个航班
   → 搜索到 5 家酒店
   → 搜索到 8 个景点

📚 检索攻略...
   → 找到 3 篇相关攻略

📋 生成行程...
═══════════════════════════════
📅 第1天：浅草·传统街区 (预估花费: ¥620)
   🏯 10:00-11:30 浅草寺 (免费)
   🍜 12:00-13:00 仲见世美食街 (¥120)
   ...

💰 总花费预估: ¥4,680
```

## 7. Mock MCP Server

### 工具清单
| 工具 | 入参 | 出参 |
|------|------|------|
| search_flights | origin, dest, date | Flight[]{price, airline, time} |
| search_hotels | city, checkin, checkout, max_price | Hotel[]{name, price, rating} |
| search_attractions | city, interests[] | Attraction[]{name, rating, duration_min, lat, lng} |

### 实现方式
- 本地 Mock Server，返回 fixed JSON 数据
- 接口契约与真实一致，后续替换为真实 MCP Server 时编排层零改动

## 8. RAG 知识库

- 语料：`data/guides/*.md`
- 分块：按标题/段落切分，chunk ≈ 300-500 字
- 向量化：使用配置的 LLM 的 embedding 接口
- 检索：top-k=5，按城市/主题过滤
- 注入：召回 chunk 作为上下文拼入行程规划 prompt

## 9. 错误处理

| 场景 | 处理方式 |
|------|----------|
| 模型调用失败 | 重试 1 次 → 写入 errors 并继续 |
| 搜索工具超时 | 写入 errors，标注"搜索不可用" |
| 意图解析失败 | 返回错误信息给用户，要求重新输入 |
| 任何子 Agent 失败 | 降级为部分结果，不整体崩溃 |

## 10. 后续扩展预留

- `Agent` 抽象基类已在 `src/agents/__init__.py` 中预留，后期可迁移
- 配置驱动模型切换，无需改代码
- MCP 接口契约标准化，可插拔数据源
- LangGraph 图结构预留了条件分支接入点