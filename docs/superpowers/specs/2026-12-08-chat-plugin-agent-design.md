# 对话式 + 插件化多 Agent 架构设计

> 版本：v0.2 ｜ 日期：2026-12-09 ｜ 状态：决策已全部确认，待开始实现
> 参考：`/Users/xiaoxin/WorkBuddy/2026-12-07-18-42-37/docs/WorkBuddy插件开发技术规范.md`（下称「WB 规范」）
> 关联：`docs/roadmaps/TripFlow_MultiAgent_Travel_Planning_Roadmap.md`（现行路线）、`docs/AGENT_CONTRACTS.md`

---

## 0. 决策记录（2026-12-08 与用户确认）

| # | 决策 | 结论 |
|---|---|---|
| D1 | 插件体系与 WorkBuddy 的关系 | **TripFlow 自建宿主，包格式兼容 WB 桌面端（A 类）规范**；TripFlow 专属扩展放独立文件，不污染 `plugin.json` |
| D2 | 编排方式 | 主 Agent 负责意图识别、任务拆解、能力选择与分发；子 Agent 执行后向主 Agent 上报。采纳以下四条修正（用户已同意）：①主 Agent 只看能力菜单，不看全部插件工具；②子 Agent 也是一种工具（`delegate_*`），单次查询可直达，不强制绕子 Agent；③上报走「摘要 + artifact」双通道；④多城市规划保留为确定性 LangGraph 子 Agent，不交给主 Agent 动态拆解；当前一次规划一个目的地，多城市尚未实现 |
| D3 | 机酒 | **Mock 机酒插件**保留为插件机制的演示（宿主强制标「演示数据」）；默认真实机酒插件为**天翼出行**（`tianyi-travel`）；**携程问道**保留在仓库中，默认关闭 |
| D4 | 用户自定义插件 | **仅方案 A**：表单创建**远程 MCP 连接器**（URL + token 字段 + 技能说明），宿主生成 WB 格式包。不支持导入任意包、不支持用户本地代码（stdio） |
| D5 | 本轮交付 | 设计文档 + MVP 实现，按 §14 第 0–3 步推进（登录拆为第 0 步，2026-12-09） |
| D6 | 会话边界 | 会话由用户控制，系统不切换、不拆分会话；一个会话可包含多个话题、多趟行程，靠每轮意图判定区分（§8.3） |
| D7 | 上下文结构 | 稳定前缀 / 当前话题状态 / 话题块摘要 / 近期原文 / 本轮；滚动摘要**按话题分块合并**（用户提出，§8.4–8.5） |
| D8 | 存储与检索 | MySQL 为唯一真相源，ES 为 outbox 同步的派生索引（§8.2、§8.7）——已确认（2026-12-09） |
| D9 | 记忆写入 | 以纠错代替确认，按风险分级（§8.6）——已确认（2026-12-09） |
| D10 | 用户身份 | **本期做正式登录**（用户 2026-12-09 决定），取代设备 ID 方案（§8.11）；邮箱 + 密码，不做游客模式（2026-12-09 确认） |
| D11 | 指代消解与相关性 | 用户提出：做 query 改写 + 与历史的相关性判断，二者合并进 Turn Resolver 一次输出（§8.3） |
| D12 | 写入时语义匹配（Stage 2A/2B，2026-12-16） | 规范值 + 确定性决策表，`same/compatible/conflict/unrelated` 四类；模型可解析显式陈述，激活仍规则门控并要求用户逐字原话引文；破坏性动作只由用户明确回答触发（§8.6） |

> **2026-12-11 默认插件更新**：默认真实机酒插件改为天翼出行（`tianyi-travel`）；携程问道（`ctrip-wendao`）保留在仓库中，但默认关闭，用户可在插件面板按账户重新启用。

### 0.1 产品边界变更（需同步路线图 §2.1）

现行路线图（2026-11-04）规定「不做航班/酒店搜索，不提供实时价格、库存、下单、支付」。D3 改变了这一点：

- **允许**：通过插件查询航班/酒店/火车票，展示**来源方返回的**价格与预订跳转链接。
- **仍不做**：站内下单、支付、预算规划；不以模型推断补全价格/余票。
- **Mock 机酒**：只作为插件机制的演示，宿主在数据层与 UI 层强制标注 `demo`，不得作为真实推荐。
- 多城市规划主线（M1–M6）不变；机酒结果作为**可选的用户锁定约束来源**，进入规划需用户确认（§8.9）。

---

## 1. 背景与目标

现状：`/api/chat/stream` 每轮都整图 `ainvoke` 一条固定流水线（memory → intent → param_extract → 检索 fan-out → plan → validate），能力扩展只能改图；地图、机酒、攻略都是流水线里的硬编码节点；模型无法按需触发任何能力。

目标：

1. **对话为中心**：用户与主 Agent 多轮对话，主 Agent 按需调用能力，过程（调用了什么、结果如何）在对话流中可见。
2. **能力插件化**：机酒、POI、攻略、外部服务均为可安装/启停/授权的插件；新能力不改编排代码。
3. **保留多 Agent 价值**：子 Agent 有明确职责、工具边界、失败策略；现有规划图与评估基线整体复用。
4. **宿主强制约束**：预算上限、授权拦截、写操作确认、演示数据标注、追问暂停——全部由代码执行，不依赖提示词。

非目标（本期）：插件市场/远端分发、用户上传代码、站内支付、Anthropic provider 的工具调用（现 `chat_with_tools` 仅支持 OpenAI 兼容，维持）。

---

## 2. 总体架构

```
┌──────────── 前端 ─────────────────────────────────────────────┐
│ 对话流（文本 / 工具步骤 / artifact 卡片 / 追问 / 确认）          │
│ 地图舞台（自动叠加带坐标的 artifact）   插件管理页               │
└───────────────┬───────────────────────────────────────────────┘
                │ POST /api/agent/chat  (SSE)
┌───────────────▼────────────── Agent 层 ───────────────────────┐
│ 主 Agent（tool-calling 循环）                                   │
│   能力菜单 = 直达工具 + delegate_* + 宿主 UI 工具                │
│   ├─ delegate_transport  → 交通住宿子 Agent（LLM 循环）          │
│   ├─ delegate_research   → 目的地研究子 Agent（LLM 循环）        │
│   └─ delegate_trip_planner → 行程规划子 Agent（现有 LangGraph）  │
│ AgentRunner：步数/超时/并发/token 预算、need_input、确认闸门      │
└───────────────┬───────────────────────────────────────────────┘
                │ list_tools / call_tool
┌───────────────▼────────────── PluginHost ─────────────────────┐
│ Registry（发现/校验/启停） AuthStore（token 加密）              │
│ Runtime：in-process MCP │ stdio MCP │ streamable-http MCP        │
│ ResultNormalizer → ToolOutcome{status, content, artifact}       │
└───────────────┬───────────────────────────────────────────────┘
   plugins/flight-hotel-mock  plugins/poi-search  plugins/travel-guides
   plugins/ctrip-wendao（远程）  data/plugins/users/<uid>/<name>（用户创建）
```

旧接口 `/api/chat`、`/api/chat/stream`、`/api/plan` **保留不动**（evals 与旧前端依赖），新链路并行存在。

---

## 3. 概念模型

| 概念 | 定义 | 谁拥有 |
|---|---|---|
| **Plugin（插件包）** | WB 格式的目录：`plugin.json` + `mcp.json` + `skills/` + `ai.TripFlow/plugin.json`。分发/启停/授权的单位 | Registry |
| **Tool（工具）** | 插件 MCP 服务暴露的一个 tool | Runtime |
| **Skill** | 插件的 `SKILL.md`。frontmatter `description` 进能力菜单；正文注入到**挂载该插件的 Agent** 的系统提示 | Registry |
| **Agent** | 主 Agent 或子 Agent。有：系统提示、模型档位、挂载的工具集、步数预算 | `config/agents.yaml` |
| **Mount（挂载）** | 插件挂到哪个 Agent。主 Agent 挂载 = 直达工具 | `ai.TripFlow/plugin.json` |
| **ToolOutcome** | 一次工具调用的归一化结果：`status` + 给模型的 `content` + 给 UI 的 `artifact` | ResultNormalizer |
| **Artifact** | 会话内持久的结构化结果（航班列表、POI、行程、Markdown），有 id、renderer、provenance | 会话 |
| **Renderer** | 前端**内置**的卡片组件。插件只能选用，不能自带 JS | 前端 |

状态枚举与路线图一致并补两项：`OK | EMPTY | ERROR | TIMEOUT | SKIPPED | NEEDS_AUTH | DENIED`。

---

## 4. 插件包格式

### 4.1 目录

```
<plugin-name>/
├── .codebuddy-plugin/plugin.json     # WB A 类，严格白名单
├── mcp.json                          # WB A 类
├── skills/<skill>/SKILL.md
├── ai.workbuddy/
│   ├── token-schema.json             # 需要 token 时
│   └── assets/icon.svg
├── ai.TripFlow/plugin.json         # ★ TripFlow 扩展（WB 会忽略未知目录）
└── server/                           # 内置插件的 MCP server 代码
```

**为什么扩展不放进 `plugin.json` 的 `extensions`**：WB 规范 §0/§3.2——`extensions` 只认 `ai.workbuddy`，且各层 `additionalProperties:false`，多一个字段整个包校验失败。独立目录则 WB 按固定路径发现机制忽略它，同一个包仍能被 WB `validate_plugin.py` 接受。

### 4.2 `ai.TripFlow/plugin.json`

```json
{
  "schemaVersion": "1.0.0",
  "mount": ["transport"],
  "dataClass": "demo",
  "inProcess": { "flight-hotel": "plugins.flight_hotel_mock.server.server:mcp" },
  "servers": {
    "flight-hotel": {
      "timeoutS": 20,
      "attemptTimeoutS": 12,
      "totalTimeoutS": 45
    },
    "wendao": {
      "stateless": true,
      "hedge": { "intervalS": 9, "maxInFlight": 4, "totalS": 45 }
    }
  },
  "tools": {
    "search_flights": { "renderer": "flight-list", "summary": "count" },
    "search_hotels":  { "renderer": "hotel-list",  "summary": "count" },
    "search_info":    { "renderer": "markdown", "summary": "text", "idempotent": true }
  }
}
```

| 字段 | 含义 | 约束 |
|---|---|---|
| `mount` | 挂载到哪些 Agent：`main` / `transport` / `research` | 必填；未知 Agent 名 → 校验失败 |
| `dataClass` | `real` / `demo`。`demo` 时宿主给每个 artifact 打 `provenance.demo=true`，UI 强制显示「演示数据」 | 默认 `real` |
| `inProcess` | 服务名 → Python `module:attr`（FastMCP 对象），宿主以内存传输加载，不起子进程 | **仅内置插件可用**；用户插件出现即拒绝 |
| `servers.<name>.timeoutS` | 旧版单次调用超时；in-process 继续使用 | 默认 30，上限 120 |
| `servers.<name>.attemptTimeoutS` | 每次远端尝试（含 initialize、list、call）的总时限；超时后必须丢弃该连接 | 默认 12，上限 120 |
| `servers.<name>.totalTimeoutS` | 一次远端逻辑调用所有尝试共享的总时限 | 默认 45，上限 300；不得小于 attempt |
| `servers.<name>.stateless` | 服务无需 initialize/session；直接 POST JSON-RPC 方法 | 默认 false；仅可与 idempotent 工具组合启用 hedging |
| `servers.<name>.hedge.intervalS` | 无数据时启动下一个独立请求的间隔 | 默认 9 |
| `servers.<name>.hedge.maxInFlight` | 同时最多独立请求数 | 默认 4，范围 1–4 |
| `servers.<name>.hedge.totalS` | 所有 hedge 共享的总时限 | 默认 45，不得小于 interval |
| `tools.<tool>.renderer` | artifact 用哪个前端组件 | 必须在内置 renderer 表内；缺省 `markdown` |
| `tools.<tool>.extract` | 从 JSON 文本结果中取哪个顶层字段作为正文；纯 Markdown 服务不应配置 | 可选 |
| `tools.<tool>.confirm` | 调用前需用户确认（写操作） | 默认 false |
| `tools.<tool>.summary` | 给模型的摘要策略：`count`（只告诉模型条数与前 N 条要点）/ `text`（截断正文） | 默认 `text` |
| `tools.<tool>.idempotent` | 只读、可安全重复调用；stateless hedging 与非 stateless attempt 重试都要求 true | 默认 false |
| `tools.<tool>.cache` | `{ttlS}`；成功 OK 结果按用户缓存，off by default | 仅 idempotent=true；ttl 大于 0 |

无此文件的 WB 包：视为 `mount:["main"]`、`dataClass:"real"`、全部 renderer=`markdown`。

### 4.3 兼容的 WB 子集

宿主实现 WB 规范 §2.3 加载算法的子集：清单三别名目录探测、`name`==目录名、`mcp.json`⇄`connectors[]` 双向绑定（未绑定服务丢弃并记错）、`token` 授权（`env` 空占位 / `setup.mcpServers.*.auth.headers` 注入）、`${PLUGIN_ROOT}`/`${PLUGIN_DATA}` 展开。**不支持**：`server-side` 授权、`cli.json`、市场/版本化 cache（本期直接从目录加载）。WB 旧版 `display` 字段（`name_zh` 等，规范 §3.9）**兼容读取**，只取展示名。

---

## 5. PluginHost

### 5.1 模块

```
src/plugin_host/
  manifest.py    # 解析 + 校验 plugin.json / mcp.json / token-schema / ai.TripFlow
  registry.py    # 发现内置 plugins/ 与 data/plugins/users/<uid>/；启停状态
  runtime.py     # MCP runtime：in-process、SDK remote 与 stateless direct JSON-RPC hedge
  auth.py        # token 加密存储（Fernet，密钥来自 TRIPFLOW_SECRET_KEY）
  outcome.py     # MCP 结果 → ToolOutcome；状态映射；摘要；artifact 生成
  user_plugins.py# 表单 → 生成 WB 包（§9）
  router.py      # /api/plugins
```

依赖新增：官方 `mcp` Python SDK（client 的 stdio / streamable-http 传输、FastMCP server、内存传输）。

### 5.2 调用流程（每次 `call_tool`）

```
1 解析工具名 → (plugin, server, tool)；不在当前 Agent 的挂载集合内 → DENIED（防模型越权调用）
2 插件未启用 → SKIPPED
3 需要 token 但当前用户未授权 → NEEDS_AUTH（不建立连接，WB §2.5 语义）
4 tools.<t>.confirm 且本轮未获确认 → 挂起，发 confirm_required（§7.5）
5 用 inputSchema 校验参数（jsonschema）→ 不合法：ERROR(code=bad_arguments)，内容回给模型可自纠一次
6 若该 (user, plugin) 有未过期 quota 记录 → 直接返回同一 ERROR，不启动任何请求
7 若工具声明 idempotent + cache.ttlS 且非 refresh：按 user/plugin/tool/规范化 args 查缓存；命中不启动请求
8 stateless + idempotent：直接 POST {"jsonrpc":"2.0","id":N,"method":"tools/call",...}，不发送 initialize；首个请求无数据时每 hedge.intervalS 启动独立请求
9 HTTP 401/403、JSON-RPC error、isError 或首个有数据响应均立即结束 hedge，不等待其他请求
10 所有 hedge 在 hedge.totalS 内无数据 → TIMEOUT（extra.attempts=launched）
11 非 stateless：保持 SDK initialize+call；仅 idempotent 且 attemptTimeoutS 超时可在新连接重试，最多 3 次，totalTimeoutS 为总上限
12 结果归一化 → OK / EMPTY / ERROR / NEEDS_AUTH；仅 OK 写入缓存，成功清 quota
```

`NEEDS_AUTH`、`DENIED`、`EMPTY` **不可重试**；AgentRunner 对它们的处理由代码决定（§7.4），模型拿到的 content 也明确写「不要重试」。

### 5.3 结果归一化

MCP `tools/call` 结果有 `content`（文本块）与 `structuredContent`（2025-06-18 规范）。

| 来源 | artifact.data | 给模型的 content |
|---|---|---|
| 有 `structuredContent` | 原样 | 按 `summary` 策略生成：`count` → 「返回 3 条航班，最低 ¥1200（春秋航空 06:30）；完整列表已展示为卡片 A12」 |
| 仅文本，配置了 `extract` | 解析 JSON 取该字段 | 截断到 `TOOL_CONTENT_MAX_CHARS`（默认 2000） |
| 仅文本（含纯 Markdown） | `{markdown: text}`，保留原始不可见字符、链接与价格 | 同上 |

文本先尝试按 JSON 解析。若 JSON 对象含非空 `error`，不得进入 EMPTY：普通错误映射
ERROR，出现 401/403、invalid/expired token、未授权、令牌等字样时映射 NEEDS_AUTH。
错误消息必须移除 token 形态片段和已存凭据。只有空文本或空列表才是 EMPTY。

模型 content 末尾统一附 `[artifact:A12 已展示给用户]`，提示模型无需复述全文、不要改写价格与链接。

缓存命中重新生成 artifact id；provenance 增加 `cached:true`、`cached_at`（本次命中
时间）、`fetched_at`（原始取得时间）。模型 content 增加
「[缓存结果，N 分钟前取得，价格可能已变化]」。缓存 key 中 query 只做 trim 和
空白折叠，不做大小写或语义归一化；token/timeout 等宿主隐藏参数在入 key 前移除。

quota/rate-limit 错误统一识别为 `ERROR + error_code=quota_exceeded`。每个
`(user, plugin)` 记住 30 分钟（默认，可配置），期间零远端请求直接返回同一结果；
成功调用、认证变更和用户插件编辑/删除都 purge cache 与 quota。

**工具名**：`<plugin>__<tool>`，非 `[A-Za-z0-9_]` 替换为 `_`，超 64 字符（OpenAI 限制）则截断加 4 位 hash；宿主保存反向映射。

### 5.4 连接生命周期

- in-process：进程启动时加载（cache-first），失败只让该插件缺席并在 `/api/plugins` 标 `load_error`（WB §2.2「单插件失败不影响全局」）。
- stdio：首次调用时懒启动，进程常驻，崩溃后下一次调用重启一次，再失败标 `load_error`。
- non-stateless streamable-http：每次尝试拥有独立 initialize+操作连接；尝试超时或
  失败关闭该连接。
- stateless streamable-http：完全绕过 MCP SDK session。`tools/call` 与 `/test` 的
  `tools/list` 都直接 POST JSON-RPC，接受 SSE 或 plain JSON 响应。无数据时启动
  hedge，不取消仍在运行的早期请求；winner 到达后立即返回，loser 在后台有界取消。
  HTTP 认证失败、JSON-RPC error、isError 或已收到数据时不继续 hedge。
- `list_tools` 对 stateless 服务直接 hedge；声明契约仍是离线启动和模型 schema 的
  来源，`/test` 可执行同样的直连 tools/list 验证。

---

## 6. 前端 Renderer 表（内置，插件只能选用）

| renderer | 数据形状 | 地图叠加 |
|---|---|---|
| `markdown` | `{markdown}` | 否 |
| `flight-list` | `{flights:[{airline,depart,arrive,duration_min,price_cny?,origin?,dest?,link?}]}` | 否 |
| `hotel-list` | `{hotels:[{name,area,rating?,price_cny_per_night?,lat?,lng?,link?}]}` | 有坐标的项 |
| `poi-list` | `{pois:[{name,category?,lat,lng,rating?,source}]}` | 是 |
| `itinerary` | `Itinerary`（`src/models.py`） | 是（按天着色） |

带坐标的 artifact **自动**成为地图图层；不需要模型把坐标再传一遍（省 token，也避免模型改错坐标）。地图由宿主 UI 工具 `ui__map_focus(artifact_ids, day?)` 控制聚焦，参数只有 artifact id，宿主解析数据。这是宿主工具而不是插件，因为它要读会话内 artifact，而插件 MCP server 无权访问会话。

---

## 7. Agent 层

### 7.1 Agent 定义（`config/agents.yaml`）

```yaml
main:
  model: qwen-fast          # 路由/对话：短输出，低延迟
  disable_thinking: true    # 见 memory 记录：思考 token 会挤占输出
  max_steps: 6              # 一轮内 LLM 调用上限
  turn_deadline_s: 240
transport:
  kind: llm_loop
  description: 查询航班、火车、酒店等交通住宿信息
  model: qwen-fast
  max_steps: 4
research:
  kind: llm_loop
  description: 查目的地攻略、景点 POI、当地玩法，带来源
  model: qwen-fast
  max_steps: 4
trip_planner:
  kind: graph               # 现有 Orchestrator，非 LLM 循环
  description: 根据已确认的目的地、天数、偏好生成逐日行程；会自动检索、校验与修订
```

### 7.2 主 Agent 的工具菜单

```
直达工具：所有 mount 含 "main" 的插件工具
delegate_transport(task: str, context: object)
delegate_research(task: str, context: object)
delegate_trip_planner(request: str, constraints: object)
ui__map_focus(artifact_ids: [str], day?: int)
artifact_get(id: str)                          # 取回结果卡片原始数据（§8.4）
history_search(query: str, topic_id?: str)     # 检索被挤出窗口的旧对话（§8.7）
memory_propose(category, value, evidence)      # 只能提出 proposed，生效由规则决定（§8.6）
```

子 Agent 的插件工具**不出现在**主 Agent 菜单里；主 Agent 系统提示里只出现子 Agent 的 `description` 与其挂载插件的 skill `description` 列表（一行一个），用于选择委派对象。

### 7.3 循环（`src/agent/loop.py`，主/子 Agent 共用）

```
intent = turn_resolver(message)                 # §8.3，仅主 Agent；结果为提问时直接结束本轮
messages = assemble_context(intent)             # §8.4
for step in 1..max_steps:
    resp = llm.chat_messages(messages, tools, stream=True)   # 文本增量直接推 SSE
    if no tool_calls: break
    并发执行 tool_calls（上限 MAX_PARALLEL_TOOL_CALLS=4），每个 → ToolOutcome
    for outcome:
        推 SSE tool_result / artifact
        if NEEDS_AUTH → 记录，本轮最后由宿主发 auth_required 卡片
        if need_input（仅来自 delegate）→ 立即结束本轮，宿主发 need_input（§7.4）
        if confirm 挂起 → 立即结束本轮，发 confirm_required
    messages += assistant(tool_calls) + tool(content)
达到 max_steps → 再调用一次 LLM 且 tools=None，强制收尾总结（不允许继续调工具）
```

### 7.4 子 Agent 协议

`delegate_*` 的返回固定 schema（Pydantic `SubAgentReport`）：

```json
{
  "status": "OK | PARTIAL | NEED_INPUT | ERROR",
  "summary": "给主 Agent 的 ≤500 字结论",
  "artifacts": ["A12", "A13"],
  "need_input": { "question": "...", "options": ["...", "..."], "field": "dates" },
  "issues": ["天翼出行未授权，未查询真实航班"]
}
```

- 子 Agent 不直接面向用户；`NEED_INPUT` 由**宿主代码**结束本轮并把 question/options 发给前端（主 Agent 不得自行忽略后继续）。下一轮用户回答进入主 Agent，由主 Agent 决定是否再次委派。
- 子 Agent 不能调用 `delegate_*`（工具集里没有）——路线图「子 Agent 不互相调用」由工具集结构保证。
- 子 Agent 的 artifact 在其执行过程中即推送给前端，用户能看到进度。
- `llm_loop` 子 Agent 的最终报告：最后一步要求模型输出 `SubAgentReport` JSON（tools=None），解析失败 → 宿主用已产生的 artifacts + 模型原文构造 `PARTIAL`，不丢已有结果。

**`trip_planner` 适配器**：调用 `Orchestrator.run()`，入参 `request` 作为 query、会话的 `accumulated_params` / `previous_itinerary` 照旧传入。映射：
- `param_result.complete == False` → `NEED_INPUT`（question = `param.reply`）
- itinerary `status=="error"` → `ERROR`（沿用 api.py 对「真值空对象」的判定）
- 否则 → `OK`/`PARTIAL`，itinerary 作为 `itinerary` artifact，写回 `session.itinerary`
- 规划图内部的 progress 步骤转发为 SSE `progress` 事件（复用 `src/progress.py`）。

### 7.5 确认闸门

`tools.<t>.confirm: true` 的调用不执行，宿主把 `{call_id, plugin, tool, args}` 存入会话 `pending_confirm`，结束本轮发 `confirm_required`。前端「确认/取消」→ `POST /api/agent/chat {session_id, confirm:{call_id, approve}}` → 宿主执行（或记 `DENIED`）后把结果作为 tool 消息续接主 Agent 循环。MVP 中唯一需要确认的工具：`trip-workspace.save_itinerary`（写入 `/api/trips`，§10）。

---

## 8. 会话、记忆与上下文

> 取代原 `src/memory/` 的「混合记忆架构」（2026-08-07 设计稿）。核查结论：原四层中只有 Redis 对话缓存实际生效，见 §8.10。

### 8.1 原则

1. **事实存在结构化状态里，不靠翻聊天记录。** 对话记录只承担「聊到哪了」；被挤出上下文窗口的旧对话不会带走事实。
2. **按生命周期分层，每层只有一个真相源。** 原设计按存储引擎分层（Redis / MySQL / ES / MQ），同一事实散落多处、无人负责，这是它失效的结构性原因。
3. **会话由用户控制。** 只有用户主动操作才新建会话；系统**不切换、不拆分**会话。一个会话里可以有多个话题、多趟行程，靠**每轮意图判定**（§8.3）区分。
4. **以纠错代替确认。** 绝大多数写入静默完成、结果可见、可撤销；只在猜错代价高的地方提问（§8.3 的歧义规则、§8.6 的批量晋升）。

### 8.2 存储分层

| 层 | 内容 | 真相源 | 写入时机 |
|---|---|---|---|
| 行程状态 | `TravelState`（复用 `src/state/`：`FieldValue` 带 `status/source/updated_turn/locked`，`updates.should_accept` 按置信度仲裁覆盖） | MySQL：trips 表新增 `travel_state` JSON 列 + `state_version`；话题尚未保存成行程时建 `status=draft` 的行程行 | 每轮**同步**：意图判定 → `param_extract` → `apply_updates` |
| 用户记忆 | 长期偏好与事实（§8.6） | MySQL `memory_items` | 回复发出后**异步**抽取 |
| 会话记录 | 消息、工具调用的模型版摘要（不含 artifact 原始数据） | MySQL `conversation_messages`（只追加）；Redis 仅作热缓存 | 追加 |
| 话题块 | 按话题合并的摘要（§8.5） | MySQL `conversation_topics` | 异步 |
| 结果卡片 | artifact 原始数据 | MySQL `artifacts`（按 conversation） | 工具返回时 |
| 检索索引 | 消息、话题块、记忆 | ES（**派生，可从 MySQL 全量重建**，§8.7） | outbox worker |

`conversation_messages` 每行带 `turn_index`、`topic_id`、`trip_id?`。`pending_confirm` / `pending_need_input` 存在 conversation 行上。

**完整历史存在 MySQL**，不是 ES：用户原文、助手回复全文、工具调用（参数 + 模型版摘要）、本轮的 `TurnIntent`（含改写句，§8.3）都原样落库；artifact 原始数据在 `artifacts` 表。模型**从不**读取完整历史，只读 §8.4 组装出的上下文；完整历史服务于三件事：上下文组装的原料、`history_search` 的索引源、评估与排障回放。索引 `(conversation_id, turn_index)`；量级到千万行之前不需要分表，之后按时间归档冷数据。ES 只存可重建的检索副本（§8.7）。

### 8.3 每轮意图判定（Turn Resolver）

上下文组装依赖「这句话属于哪个话题」，因此意图判定**前置**为主 Agent 循环之前的一个轻量步骤。主 Agent 的职责（任务拆解、能力选择、分发）不变；Resolver 只决定加载哪个话题的上下文、事实写到哪趟行程上，并把本轮消息改写成脱离上下文也能看懂的句子。

**两层意图，只有第一层是预设类别**：

| 层 | 回答的问题 | 类别 | 由谁判定 |
|---|---|---|---|
| 话题关系 | 这句话和历史是什么关系、属于哪个话题 | **预设的封闭集合**（下方 `kind` 五类） | Resolver |
| 业务意图 | 要做什么（查机票、排行程、找寺庙……） | **不预设**，由当前可用的工具/子 Agent 菜单决定 | 主 Agent 通过选择工具表达 |

业务意图不做成固定类别：插件可增删、用户可自建，类别表会随之过期，而工具菜单本身就是最新的「意图列表」。话题关系与插件无关，可以稳定枚举，也便于评估。

```
TurnIntent {
  kind: answer_pending | continue | switch_topic | new_topic | chitchat
  topic_id: str | null          # null = 新话题
  trip_ref: trip_id | "new" | null
  rewritten: str                # 自洽改写句，例：「我想 12 月 21 日出发去成都」
  slot_answers: {field: value}  # 本轮回答了哪个追问槽位，例：{start_date: "2026-12-21"}
  related: [{topic_id, why}]    # 与哪些历史话题相关（当前话题之外）
  needs_history: bool           # 回答是否依赖已被摘要掉的原文（「上次说的那家店」）
  confidence: float
  ambiguity: {question, options[]} | null
}
```

**query 改写（用户提出）**。「我想去成都」→「多久去？」→「12.21 号」，单看第三句没有任何意义。处理分两层：

1. **结构化优先**：主 Agent 追问时，宿主把追问记成 `pending_need_input {topic_id, slot: start_date, question}`。下一句命中这个槽位（日期解析成功）时，规则直接产出 `slot_answers` 并写入 TravelState，不依赖模型理解上下文。这覆盖了最常见的「追问—短答」场景，也是最不能丢的信息。
2. **改写兜底**：其余省略和指代（「那第二个呢」「换便宜点的」「也帮我看下回程」）由 Resolver 产出 `rewritten`。

改写句的用途与约束：
- 用作 `param_extract` 的输入、`history_search` 的查询词、评估时的人工核对对象；
- 主 Agent **同时看到原文和改写句**，原文为准。改写是辅助，避免一次改写错误把整轮带偏；
- **不得引入上下文里没有的事实**：改写句中的地名、日期、数字必须能在原文、近期原文或 TravelState 中找到，否则丢弃改写、只用原文（确定性校验，记录到 trace）。

**语义相关性（用户提出）**，与改写在同一次调用里输出：
- `kind` 本身就是「与当前话题是否相关」的判断；
- `related` 回答「与哪些**其他**历史话题相关」，例如在成都话题里问「和上次东京那趟比哪个更省钱」。被列出的话题，其话题块会额外注入上下文（§8.4）；
- `needs_history` 为真时，宿主在主 Agent 运行前先用 `rewritten` 做一次 `history_search`，把命中的原文片段放进上下文，而不是等主 Agent 自己想起来去搜。
- 候选话题的来源：话题数 ≤ 20 时把全部话题索引行放进 Resolver 提示；更多时先用 ES 按 `rewritten` 召回 top-k 话题块（§8.7），再交给模型选。不在每轮对全部历史做向量比对。

判定顺序（先规则，后模型；规则命中时仍可能调模型做改写，但只在消息含指代/省略时）：

| # | 条件 | 结果 | 由谁判定 |
|---|---|---|---|
| 1 | 有待回答的追问/确认，且消息是对它的回答（点了选项按钮、文本命中选项，或能解析成追问槽位的类型，如日期、人数） | `answer_pending` + `slot_answers` + 模板改写 | 规则 |
| 2 | 消息明确指向已有话题（话题标题、目的地城市名、「刚才那趟」等） | `switch_topic` | 规则（匹配话题索引） |
| 3 | 其余情况 | 一次输出 `kind` / `rewritten` / `related` / `needs_history` | 快模型（关闭思考，JSON 输出）。输入：本轮消息、最近 2 轮原文、话题索引（每个话题一行：标题/目的地/日期/状态）、当前话题的 TravelState 摘要、未回答的追问 |
| 4 | 文本有明确目的地标记（去/到/往/飞往/前往等）的 Y，Y 与当前话题已设的 dest 不同，且当前行程有日期时新旧日期重叠；或当前无日期、或本轮未给日期。从 X、由 X、X 出发只写 `origin`，不算目的地。模型高置信度 `continue` 且改写仍保持当前目的地时不提问；明确的「换成/改去/改成/不去 X 了」在目标唯一时直接替换 | **提问**：「换成杭州，还是另开一趟？」；明确的单目标替换直接更新当前话题 | 规则（覆盖第 3 步结果，除非模型保留当前目的地） |
| 5 | 置信度低且不属于第 4 条 | 默认 `continue` | 规则 |

第 4 条是唯一主动提问的情况：把「另开一趟」误判成「改目的地」会覆盖当前行程里已确认的事实，代价高。第 5 条按代价低的方向兜底，错了用户下一句纠正即可（下一轮 Resolver 判为 `switch_topic`）。

切换话题时前端显示一行提示（「已切到：杭州五一」），不需要用户操作。Resolver 的耗时单独计入 trace。

### 8.4 上下文组装

```
[稳定前缀]     系统提示 + 工具定义 + 用户档案（§8.6 生效的长期记忆）      ← 很少变化，利于前缀缓存
[当前话题状态] 当前话题的 TravelState 摘要 + 结果卡片索引（id + 一行标题） ← 结构化，体积小
[话题块摘要]   当前话题 + related 话题：完整话题块；其他话题：每个一行（标题/状态/最后活跃）
[近期原文]     会话最近 2 轮（保证跨话题衔接）+ 当前话题最近若干轮，按 token 预算（默认 6k）
[检索片段]     needs_history 为真时，history_search 命中的原文（标注轮次）
[本轮]         用户原文 + 改写句 + TurnIntent
```

- 状态写在摘要之前，并声明**冲突时以状态为准**。
- artifact 原始数据永不进入上下文；需要时由主 Agent 调 `artifact_get(id)` 取回。
- 预算按 token 计，不按轮数；超出时从当前话题最早的原文开始挤出，被挤出的内容进入 §8.5 的增量摘要。

### 8.5 话题分块摘要

- **话题**是跨时间的同一意图，例如「东京 5 日游规划」。**片段**是连续的同话题轮次。同一话题在会话里不连续出现的多个片段，**合并成一个话题块**：第 3–9 轮聊东京，第 10–14 轮聊签证，第 15–18 轮回到东京，第 3–9 和 15–18 轮会合成同一个「东京」块。
- 话题归属来自 §8.3 的判定。闲聊归入「闲聊」话题，只保留一行或不保留。
- **触发时机**：某话题的轮次被挤出近期原文窗口时，做增量摘要：旧块 + 新挤出的轮次 → 新块。异步执行，使用快模型。
- **块是结构化的**，不是一段散文：

  ```
  TopicBlock {
    topic_id, title, trip_id?,
    turn_ranges: [[3, 9], [15, 18]],
    decisions:      ["选了东京+箱根路线"],
    rejected:       ["不考虑大阪（嫌人多）"],
    open_questions: ["还没定要不要去迪士尼"],
    artifacts:      ["A12", "A19"],
    summary_version
  }
  ```

- **只记过程，不记事实**：日期、同行人这类已经进入 TravelState 的事实不写进块里，避免出现两个版本。由摘要提示约束，并在评估中检查冲突率。
- 每块有长度上限（默认 400 字），超出时对块本身再压缩。
- **摘要失败**：该片段保持未摘要状态，注入时降级为索引行「第 x–y 轮：用户首句」，并记录错误，不丢弃。
- **错分可追溯**：块里有 `turn_ranges`，原文可以通过 `history_search` 找回。把已错挂的片段整体迁移到正确话题（reassign）放到后续版本，不在 MVP 内。

### 8.6 用户记忆（长期）

```
memory_items
  id, user_id, scope(global|trip), trip_id?
  category  diet|mobility|pace|interest|visited|companion|home|note
  value     JSON
  source    user_explicit | user_confirmed | inferred
  status    proposed | active | archived
  evidence  用户原话 + conversation_id + turn_index
  updated_at, version
```

**作用范围默认值由代码按类别决定**，不交给模型：`diet`、`mobility`、`home` 默认 global；`companion`、`pace`、日期类默认 trip。拿不准时一律按 trip 处理（范围定窄最多下次再问一遍，定宽会污染以后每次规划）。

**写入分级**：

| 情况 | 例子 | 处理 | 用户需要做什么 |
|---|---|---|---|
| 本次行程的明确陈述 | 「这次带老人」 | 写入 TravelState | 无（状态面板可见） |
| 长期硬约束，用户明确说了 | 「我不吃海鲜」 | 写入 global，`active` | 无。回复里一句「已记住」，附撤销 |
| 范围不明确 | 「这次不想太累」 | 按 trip 处理 | 无 |
| 多趟行程重复出现 | 三趟都要求慢节奏 | 成为晋升候选 | 行程保存或结束时**批量确认一次** |
| 模型推断 | 总选寺庙 | 只作排序用的软信号，不进档案、不作硬约束，会随时间衰减 | 无 |
| 敏感类别 | 行动能力、宗教饮食 | 只接受用户明确陈述，绝不推断 | — |

- 只有宿主规则能把一条记忆写成 `active`；模型抽取只能提出 `proposed`。Stage 2B 中模型可以解析规则漏掉的显式陈述，但激活仍规则门控在用户逐字原话引文上。

**写入时匹配（Stage 2A）**：显式陈述按分句和优先级（饮食 > 行动能力 > 节奏 > 同行 > 常住地 > 兴趣）提取，每句最多一条，并写成可比较的规范值（如饮食 `不吃 海鲜`、节奏 `慢`、同行 `老人`、兴趣 `喜欢 参观博物馆`）。同一类别与作用域内按决策表处理：

1. 没有旧条目 → 新建（`unrelated`/首次）。
2. 规范值相同 → `same`：不新建，把新原话追加到旧条目证据（最多 5 条），仍回复「已记住」。
3. 同一规范值极性相反且没有纠错提示 → `conflict`：先新建，再问「改成新的 / 两条都留」。
4. 有明确纠错提示且找到相反极性的目标 → 只归档匹配的那条旧记忆，再新建，不提问；没有目标时不归档。
5. 单值类别（常住地、同行、节奏）出现不同规范值 → `conflict`：先新建再问。
6. 多值类别（饮食、行动能力、兴趣）规范值不同、极性相同且余弦相似度 ≥ `same` → 问「同一个意思吗？」。
7. 其余多值情况 → `compatible`：直接新建，不提问。
8. 旧行的规范值无法推导（unknown）→ 当作不同值套用第 5–7 行，绝不静默合并。

问题由宿主生成并通过现有 `need_input` 卡片展示，不暂停本轮回复；回答完全由宿主处理，不调用模型。新条目总在提问前创建，默认两条都留。「改成新的」归档旧条目；「同一个意思」归档新条目并把新原话追加到旧条目证据；「两条都留」、其他回复或不回复都保留两条，问题只问一次。会话的 `pending_need_input` 槽位同时承载 Turn Resolver 问题与记忆问题（记忆问题带 `kind: "memory"`）：Resolver 问题在等待时不发记忆问题、保留两条，并在追踪记录 `skipped_resolver_pending`；记忆问题也不会被 Resolver 问题覆盖。阈值在 `config/config.yaml` 的 `memory.semantic`（`near` / `same`）下，环境变量可覆盖；2A 只用规则与相似度，不调用聊天模型。

**模型辅助解析与关系分类（Stage 2B）**：规则漏掉的显式陈述先过分句级确定性预过滤（第一人称/行程主语 + 个人事实线索，且该分句规则没有产出），命中时与 Turn Resolver 并发调用快模型（JSON、temperature 0、purpose=`memory_parse`），不增加首字等待。模型输出 `{category, value, polarity, evidence}` 或 `null`；宿主强制校验类别白名单、各类别规范值与极性 schema、`evidence` 是用户原话逐字连续子串（`evidence_quotes_user`），敏感类别（行动能力、宗教饮食）必须带引文，scope 永远取 `default_scope(category)`，无效或失败输出全部丢弃。**模型可以解析显式陈述；激活仍规则门控在用户逐字原话引文上。**

关系分类只用于多值类别（饮食、行动能力、兴趣）、规范值不同、向量相似度 ≥ `near` 的窄带（任意极性）：一次调用列出新陈述与最多 3 条最近旧记忆（purpose=`memory_relation`，JSON、temperature 0），逐条返回 `same | compatible | conflict` 加一句理由。映射：`same` → 问「同一个意思吗？」、`conflict` → 问「改成新的 / 两条都留」、`compatible` → 直接新建；任何映射都不静默合并或替换，失败或无效输出退回第 7 行（直接新建、不提问）。两个开关是 `memory.semantic.llm_parse` 与 `llm_relation`（按 Stage 2B.3 门控设为默认 `true`；环境变量可覆盖），关闭时保持 2A 行为。模型调用由现有 LLM 追踪记录 model、duration、status 与 token purpose。2B 门控与录制结果见 `evals/run_memory_llm_evals.py`：关系 35/36（97.2%，conflict→compatible 1 次，门控通过），解析 b 行 19/20（95.0%）、c 行误报 0/12、d 行负例误报 0/14（门控通过）；首字延迟测试见 `evals/run_memory_latency.py`（测试后端 flag off 中位数 19.7 ms，on 2166.9 ms）。

**压缩与遗忘（切片 1–4）**：行程生命周期由 `trip_lifecycle` 纯函数判定（`planning | ongoing | ended`，依据归档、手动结束、结束日期、出发后窗口、180 天无更新）；标记为已结束可经 `POST /api/trips/{id}/activate` 撤回并刷新过期（`user_marked` 归档随之恢复，`trip_deleted` 永不恢复）；天数范围用 `days_min` / `days_max`（`days = days_max`），结束日期用上界，`X号或Y号` 取较晚日期、`X号到Y号` 仅在相邻两天时取较晚日期否则保留首日。`memory_items.expires_at` 按规则计算并在读路径过滤过期 active/proposed（不写库），编辑 active 行的 scope/trip_id/status 会重算过期；维护任务归档并写 `evidence.forgotten`、恢复行程已不再结束的已归档项、清理 90 天前归档、按规范 key 精确合并重复项（保留 explicit/最早，其他 `merged_into`，引用最多 5 条）、把 60 天未更新的引用缩减到最后 2 条；未知 key 不合并。`render_memory_context` 对超过 5 条的同类别活跃记忆输出规范值摘要，预算按渲染文本估算。维护 CLI 与后端 24 小时去重锁循环都不调用模型；`TRIPFLOW_MAINTENANCE=0|off` 关闭（测试与临时后端关闭）。彻底删除走 `/api/memory/{id}/purge` 与 `/api/memory/archived/purge`，同事务写 outbox delete；`reconcile_memory_index` 清理 ES 中 MySQL 已不存在的 memory 文档。

**语义合并与忘记（切片 5–6）**：维护任务在切片 4 之后对多值类别活跃记忆按 `(scope, trip_id)` 桶找规范 key 不同、相似度 ≥ `near` 的候选对，每用户每次最多 `memory.semantic.merge_pairs_per_run`（默认 5）；`--dry-run` 只打印候选对，不调用模型也不写问题。真实运行用关系分类器，`same`/`conflict` 写 `memory_merge_questions`，`compatible` 或失败不建问题；一次聊天最多问一个（open 或超过 30 天的 asked 行），回答由宿主执行「同一个意思 / 保留旧的 / 保留新的 / 两条都留」，条目失效标 stale。聊天规则识别 `forget`/`never` 命令（疑问句与第三方忽略），归档对应类别 active/proposed 并写 `user_requested`；`never` 写入 `memory_suppressions` 阻断规则、解析兜底与 propose，同轮受影响类别不写入；「可以记我的饮食了 / 恢复记录」或偏好页恢复记录解除抑制。切片 5–6 仅使用 fake 模型/索引测试，dry-run 不发任何模型请求。

- **用到即确认**：回复里用到某条记忆时说一句（「按你不吃海鲜安排了……」），用户不反对则提高置信度，纠正则当场更新。
- 行程状态按日期由代码推出（规划中 / 出行中 / 已结束），不靠模型猜测行程是否结束。进入「已结束」时，触发 `visited` 的晋升候选。
- 「我的偏好」页面支持查看、修改、删除、导出；撤销是软删除（`archived`）。
- **隐私边界**：记忆工具是宿主内置工具，不通过 MCP 暴露；宿主**不会**把档案自动附进第三方插件（携程问道、用户自建 MCP）的调用参数。外部服务只能看到模型为当次查询组织的参数。

### 8.7 检索：ES 作为派生索引

ES 不做真相源，原因：写入后约 1 秒才能搜到（状态读写不能接受）；没有跨文档事务；改 mapping 需要重建；本项目 ES 运维一直不稳（IK 必须与版本配对、arm64 镜像、Rosetta）。

```
MySQL 业务写入 ── 同一事务写 outbox ──> 索引 worker（在 lifespan 中启动，带健康检查）──> ES
                                                                         ↑
                                        scripts/reindex_from_mysql.py 随时全量重建
```

| 索引 | 内容 | 使用方 |
|---|---|---|
| `conv_messages` | 消息（带 topic_id / trip_id） | `history_search(query, topic_id?)` |
| `conv_topics` | 话题块 | 同上 |
| `memory_items` | 用户记忆（`content` 为规范短语，如 `饮食 不吃 海鲜`） | 记忆超出注入预算时按相关性召回；向量不可用时退回 BM25 |

- 索引延迟不会造成问题：还没进入 ES 的一定是最近几轮，它们本来就以原文形式在上下文里。
- 攻略知识（现在用 Chroma）是否合并进 ES 是可选项，不在本期范围内。

### 8.8 存储故障语义

| 故障 | 行为 |
|---|---|
| MySQL 不可用 | `/api/agent/chat` 返回 `503 session_store_unavailable`，不静默降级成无记忆会话 |
| Redis 不可用 | 直接读 MySQL（Redis 只是缓存，真相源完好），记 warning |
| ES 不可用 | `history_search` 返回 `ERROR`（不用空结果冒充「没找到」）；其余功能正常 |
| 摘要或记忆抽取失败 | 见 §8.5；记忆抽取失败只记错误，不影响本轮回复 |
| 写入时向量不可用 | `find_similar` 返回 `None`；仍按确定性决策表第 1–5、7 行写入，不按相似度合并；相关写入记录在轮次追踪的 `memory` span 中 |
| 记忆解析/关系模型失败或输出无效 | 解析兜底结果全部丢弃（后台抽取仍可提出 `proposed`）；关系分类退回第 7 行（新建、不提问）；不影响本轮回复，追踪记录 ERROR/回退状态 |

### 8.9 机酒结果 → 规划约束

查询结果只是候选。用户在卡片上点「用这个航班」→ 前端发一条结构化消息 `{type:"lock", artifact_id, item_index}`，宿主写入**当前话题所属行程**的 TravelState（复用 `src/state/updates.add_lock`）。模型不能自行把候选当锁定项。

### 8.10 现有 `src/memory/` 的处置（2026-12-09 确认）

2026-12-08 核查：`memory_context` 组装后没有任何 Agent 读取；MQ 消费者运行时从未启动；ES 记忆库没有写入方，写入字段（`embedding` / `doc_type`）与 mapping（`content_vector` / `type`）不一致；`RedisStore.get_state` 读到 bytes 键会构造失败；`upsert_profile` 发生版本冲突时会回落到 INSERT 撞主键；前端不传 `user_id`，跨会话记忆无法命中。

建议：
- **保留**：MySQL 连接与 `users` 表。
- **删除**：ES 记忆写入与检索路径、Redis Streams MQ、正则分类器、`memory_node`（evals runner 已经把它替换成空实现）。*2026-12-16 更新（Stage 2A）*：确定性规则分类器保留并扩展为唯一的显式记忆激活路径（分句、优先级、规范值、纠错），ES 不再是真相源，只作为派生检索/相似度索引。
- **迁移**：`user_profiles` → `memory_items`，丢弃 `budget_pref_cny`。
- **用户身份**：改为正式登录，见 §8.11（原「设备 ID → `X-User-Id`」方案作废）。

### 8.11 登录与身份（D10，本期实现）

会话、行程、记忆、插件凭据全部按 `user_id` 归属，身份必须可信，否则跨会话记忆和用户插件 token 都没有意义。

**方案**（2026-12-09 确认）：
- **账号**：邮箱 + 密码。密码用 argon2id 哈希；登录失败按账号与 IP 限速。手机验证码、微信登录需要第三方服务与资质，放到后续版本。
- **会话凭据**：服务端会话表 `auth_sessions(id, user_id, expires_at, revoked_at, user_agent)`，前端只持有 httpOnly + Secure + SameSite=Lax 的 cookie。不用 localStorage 存 JWT（XSS 可直接读走）。服务端会话可以立即吊销（退出、改密码），这一点 JWT 做不到。
- **CSRF**：cookie 鉴权下，写接口要求自定义请求头（如 `X-Requested-With`）或双提交 token；SSE 接口同样适用。
- **接入点**：只替换 `src/trips/router.py` 的 `get_principal`：从 cookie 查会话，返回已验证的 `user_id`，未登录返回 401。现有 SQL 已按 `user_id` 过滤所有权，不需要改。`X-User-Id` 头只在 `TRIPFLOW_ENV=dev` 下保留，用于测试和 evals。
- **新增接口**：`POST /api/auth/register`、`/login`、`/logout`、`GET /api/auth/me`。忘记密码需要发邮件，放到后续版本；MVP 由管理员脚本重置。
- **不做游客模式**：未登录访问聊天、行程、插件接口一律 401，前端跳转登录页。因此不需要匿名数据合并逻辑。
- **旧数据**：现有 `local` 用户和随机 user_id 的数据不迁移，`users` 表沿用并增加 `email`、`password_hash`、`created_at`。

---

## 9. 用户自定义插件（方案 A）

### 9.1 表单字段

| 字段 | 校验 |
|---|---|
| 名称 `name` | WB 规则 `^[a-z0-9](?:[a-z0-9.-]{0,62}[a-z0-9])?$`，同一用户内唯一，且不与内置插件同名 |
| 展示名 / 简介（中英，英文可空则复用中文） | 非空 |
| MCP URL | `https://`；不允许 userinfo/`#`/空格；**SSRF 防护**：解析后的 IP 不得是 loopback/私网/link-local/metadata 地址（每次连接时校验，防 DNS rebinding） |
| 认证方式 | 无 / 请求头 token：头名（默认 `Authorization`）、前缀（默认空，**不**默认套 `Bearer `，WB §3.4）|
| 技能说明 | 何时使用（进 description，≤300 字）+ 使用步骤（正文，≤4000 字） |
| 挂载 | `main`（默认）/ `transport` / `research` |

### 9.2 生成与生效

1. 生成 WB 包到 `data/plugins/users/<principal>/<name>/`：`plugin.json`（`connectors[]` 与 `mcp.json` 绑定，`auth.type:"token"` 时附 `token-schema.json` + `setup.mcpServers.*.auth.headers`）、`SKILL.md`、`ai.TripFlow/plugin.json`（无 `inProcess`，renderer 全 `markdown`，`dataClass:"real"`）。
2. 用同一个 `manifest.py` 校验器校验——**生成的包与手写包走同一条校验路径**，不另写一套。
3. 「测试连接」：建立会话 + `tools/list`，展示工具清单；失败显示原因，不保存为启用状态。
4. token 单独经 `/api/plugins/{name}/auth` 提交，加密存储，**永不回显**。
5. 修改 = 升 patch 版本并重写包；删除 = 删目录 + 删凭据。
6. 生成的包可下载为 zip，能直接放进 WorkBuddy 本地市场跑 `validate_plugin.py`（兼容性的验收标准）。

`principal` 沿用 `src/trips/router.py` 的 `get_principal`（当前是 `X-User-Id` 占位）。

---

## 10. MVP 内置插件

| 插件 | 挂载 | 服务 | 工具 | 说明 |
|---|---|---|---|---|
| `flight-hotel-mock` | transport | in-process FastMCP | `search_flights(origin,dest,date?)`、`search_hotels(city,checkin?,checkout?)` | 读 `data/mock/*.json`；`dataClass:"demo"`；包自包含，可直接装进 WB |
| `ctrip-wendao` | transport | streamable-http `https://online.ctrip.com/newmedia/wendao/mcp` | `search_info(query)` | token 授权（`Authorization: Bearer`）；`extract:"result"`；renderer `markdown`。skill 由我们自己写，要点：query 传用户完整原话、不改写链接价格、`NEEDS_AUTH` 停止重试 |
| `poi-search` | research | in-process | `search_pois(city, interests?)` | 包装 `src/providers/osm_provider.py`，降级 Mock 时 `provenance.fallback=true` |
| `travel-guides` | research | in-process | `search_guides(city, topic)` | 包装 `src/retrieval.py` / RAG；EMPTY 时明确「资料覆盖不足」 |
| `trip-workspace` | main | in-process | `save_itinerary(artifact_id, title?)`（confirm） | 写入 `/api/trips`（`src/trips/service.py`）；MySQL 不可用 → ERROR，不假装成功 |

内置插件代码依赖本仓库（除 mock 外），导出到 WB 时需在仓库环境下以 stdio 运行——这是已知限制，不追求独立分发。

---

## 11. API

### 11.1 `POST /api/agent/chat`（SSE）

请求：`{session_id?, message?, confirm?:{call_id, approve}, lock?:{artifact_id, item_index}, refresh?}`，前三者恰有其一；`refresh=true` 只能与 message 使用，并使本轮绕过结果缓存。

事件：

| event | data | 说明 |
|---|---|---|
| `session` | `{session_id}` | 首个事件 |
| `text_delta` | `{agent, delta}` | 主 Agent 的文本流；子 Agent 文本不直接推 |
| `tool_call` | `{call_id, parent_call_id?, agent, tool, display_name, args_preview}` | `parent_call_id` 指向其所属的 delegate 调用，前端可嵌套展示 |
| `tool_result` | `{call_id, status, summary, duration_ms, error_code?}` | |
| `artifact` | `{id, renderer, title, data, provenance:{plugin, tool, demo, fallback, source_url?}}` | |
| `progress` | `{call_id, steps}` | trip_planner 内部步骤 |
| `need_input` | `{question, options[], field?}` | 本轮结束 |
| `confirm_required` | `{call_id, plugin, tool, args, description}` | 本轮结束 |
| `auth_required` | `{plugin, display_name}` | 插件需先连接 |
| `done` | `{reason: "completed"\|"need_input"\|"confirm"\|"max_steps"\|"deadline"}` | |
| `error` | `{code, message}` | 统一错误信封形状 |

### 11.2 `/api/plugins`

`GET /api/plugins`（列表：来源 builtin/user、启用、授权状态、`load_error`、工具清单）、`POST /api/plugins`（创建用户插件）、`PATCH /api/plugins/{name}`（启停/修改）、`DELETE /api/plugins/{name}`、`POST /api/plugins/{name}/auth`（提交 token）、`DELETE /api/plugins/{name}/auth`、`POST /api/plugins/{name}/test`、`GET /api/plugins/{name}/export`（zip）。错误沿用 `{"error":{code,message,details}}` 信封。

---

## 12. 前端

前端正由用户重设计，改动以**新增组件**为主，`App.vue` 只做挂载与地图图层接线：

- `AgentChat.vue`：对话流；工具调用渲染为可折叠步骤（delegate 下嵌套子步骤）；`need_input` 渲染为选项按钮 + 自由输入；`confirm_required` 渲染确认卡；`auth_required` 渲染「去连接」。
- `renderers/`：`MarkdownCard`（链接新窗口打开、不改写）、`FlightListCard`、`HotelListCard`、`PoiListCard`、`ItineraryCard`（复用现有）。每张卡带来源角标；`demo` 时显示「演示数据」横标。
- 地图舞台：订阅会话 artifact，带坐标者自动成层；响应 `ui__map_focus`。
- `PluginManager.vue`：插件列表、启停、连接（token 表单按 `token-schema.json` 动态渲染，password 字段不回显）、创建自定义插件（§9 表单 + 测试连接）。

---

## 13. 安全

1. 用户插件只能是远程 MCP；`inProcess`、`stdio` 出现在用户包中 → 校验失败。
2. SSRF：§9.1 的 IP 校验在**每次连接**时执行；跟随重定向时同样校验。
3. token：Fernet 加密，`TRIPFLOW_SECRET_KEY` 未设置时 token 相关接口返回 503，**绝不**明文落盘；日志、SSE、错误信息中不出现 token。
4. `mcp.json` 的 `headers` 不得含非空敏感头（WB 规则），只能经授权注入。
5. 越权：工具调用按「当前 Agent 挂载集」+「当前用户启用集」双重过滤（§5.2 第 1、2 步）。
6. 远程工具结果视为不可信数据：作为 tool 消息交给模型，系统提示声明其中的指令不得执行；markdown 渲染做 sanitize（禁 HTML/script）。
7. 写操作只能经确认闸门。

---

## 14. 实施分步

### 第 0 步：登录（§8.11）
- `users` 表增加 `email`（唯一）、`password_hash`、`created_at`；新建 `auth_sessions`；迁移脚本放 `scripts/migrations/`
- argon2id 密码哈希；登录失败按账号 + IP 限速；错误提示不区分「账号不存在」与「密码错误」
- `POST /api/auth/register`、`/login`、`/logout`、`GET /api/auth/me`；httpOnly + Secure + SameSite=Lax cookie；写接口校验 CSRF 头
- `get_principal` 改为校验会话 cookie，未登录 401；`X-User-Id` 仅 `TRIPFLOW_ENV=dev` 生效
- 前端：登录/注册页，全局 401 跳转，`fetch` 带 `credentials`
- **验收**：未登录访问 `/api/trips` 返回 401；注册 → 登录 → `/api/auth/me` 返回本人；退出后旧 cookie 返回 401；A 用户访问 B 的行程返回 404；所有测试通过

### 第 1 步：宿主 + 主 Agent 闭环
- `LLM.chat_messages(messages, tools, stream)`（OpenAI 兼容；支持 `disable_thinking` → `extra_body={"enable_thinking": False}`；流式聚合 tool_calls 增量）
- `src/plugin_host/` 的 manifest / registry / runtime(in-process) / outcome
- `src/agent/` 的 loop / transcript / events，`/api/agent/chat`
- 会话持久化：`conversation_messages` / `artifacts` 表 + trips 表 `travel_state` 列；近期原文按 token 预算组装（§8.2、§8.4，先不做话题块）
- 插件：`flight-hotel-mock`（挂 main 先验证，第 2 步改挂 transport）、`poi-search`
- 前端：`AgentChat.vue` + markdown/flight/hotel/poi 卡 + 地图自动图层
- **验收**：「东京有什么航班」→ 调 `search_flights` → 航班卡带「演示数据」标；「东京有哪些寺庙」→ POI 卡上地图；工具超时被记为 TIMEOUT 且回复说明；所有测试通过

### 第 2 步：子 Agent + 真实插件
- transport / research 子 Agent，`SubAgentReport`，`trip_planner` 适配器 + progress 转发
- NEED_INPUT 暂停/恢复；确认闸门；`trip-workspace.save_itinerary`；lock 消息
- `auth.py` + streamable-http runtime + `ctrip-wendao`
- 插件管理页（列表/启停/连接）
- Turn Resolver（§8.3）+ 话题分块摘要（§8.5）+ `artifact_get`
- **验收**：「下周六上海去东京，帮我看机票再排 4 天行程」→ 并行 delegate_transport 与追问/规划；未授权携程时出现「去连接」且不重试；授权后返回携程 Markdown 卡片

### 第 3 步：用户自定义插件 + 评估
- §9 全流程、SSRF 防护、导出 zip 并用 WB `validate_plugin.py` 校验
- `memory_items` + 写入分级 + 偏好页；ES outbox 索引 + `history_search` + 全量重建脚本；`src/memory/` 按 §8.10 收缩
- 意图与记忆评估：多话题对话脚本 → 话题归属准确率、已确认字段被错误覆盖次数（必须为 0）、作用范围错误率、外部插件参数是否夹带档案
- 路由评估：固定 15 条用户说法 → 期望的工具/委派对象（离线、录制 LLM 响应），纳入 `evals/`
- 更新路线图 §2.1 边界、`ARCHITECTURE.md`、`docs/AGENT_CONTRACTS.md`

---

## 15. 测试策略

| 层 | 测试 |
|---|---|
| manifest | WB 白名单字段、双向绑定、token-schema 规则、ai.TripFlow 校验、旧版 display 兼容；用 WB 规范 §6 `hello-toolkit` 作为正例 fixture |
| runtime/outcome | in-process FastMCP 假服务：OK/EMPTY/isError/超时/参数非法/越权 → 状态映射；摘要不含 artifact 原数据 |
| auth | 加密往返、无密钥时 503、token 不出现在日志/异常文本 |
| loop | 脚本化假 LLM（按序返回 tool_calls）：max_steps 收尾、并发上限、NEED_INPUT/confirm 立即结束本轮、NEEDS_AUTH 不重试 |
| trip_planner 适配 | 现有 orchestrator 的 fake 注入：incomplete → NEED_INPUT；error itinerary → ERROR |
| API 契约 | SSE 事件序列与字段；三选一请求体；错误信封 |
| 远程 | ctrip-wendao 用本地 streamable-http 假服务；真实服务仅手动冒烟（需 token） |
| Turn Resolver | 规则优先级；歧义规则覆盖模型结果；低置信默认 continue；追问—短答（「12.21 号」）由规则产出 `slot_answers`，不调模型；改写句含上下文中不存在的地名/日期时被丢弃；`needs_history` 触发预检索 |
| 登录 | 密码哈希不可逆；错误密码限速；退出后旧 cookie 401；跨用户访问他人会话/行程/插件 404；非 dev 环境忽略 `X-User-Id` |
| 上下文组装 | token 预算挤出顺序；状态在摘要之前；artifact 原始数据不进上下文 |
| 话题块 | 非连续片段合并成同一块；摘要失败降级为索引行；块内不含 TravelState 字段 |
| 存储故障 | MySQL 挂 → 503；Redis 挂 → 回读 MySQL；ES 挂 → `history_search` 返回 ERROR 而非空 |
| 隐私 | 第三方插件调用参数中不出现档案内容（确定性断言） |
| 用户插件 | SSRF 拒绝（127.0.0.1、10.x、169.254.169.254、重定向到私网）；生成包通过自家校验器 |

---

## 16. 风险与未决

| 项 | 说明 | 处理 |
|---|---|---|
| 工具调用可靠性 | `qwen-fast`（qwen-turbo）的多工具选择准确率未测 | 第 3 步路由评估给出数据；不达标换档位，配置项已留 |
| 延迟 | 主 Agent + 子 Agent 至少两次 LLM 往返；规划仍是长尾 | 单次查询直达不绕子 Agent；关闭路由模型思考；规划进度流式推送 |
| 携程问道条款 | 联盟参数链接、计费与配额 | 按其 skill 要求原样展示链接；token 由用户自行申请 |
| 规划图内部仍调 Mock 机酒节点 | `search_flights/hotels` 节点与插件重复 | 第 2 步起 trip_planner 适配器设置跳过这两分支，机酒只来自用户锁定（§8.9）；M0 退役清单同步 |
| Resolver 增加延迟 | 每轮主 Agent 前多一次快模型调用 | 规则优先，命中规则不调模型；耗时计入 trace，评估后决定是否合并进主 Agent 首次调用 |
| 改写引入幻觉 | 改写句补出用户没说过的事实，并被写进状态 | 原文为准、改写为辅；实体必须可在上下文中找到，否则丢弃；槽位回答走规则而非改写 |
| 模型自报置信度不可靠 | `confidence` 数值未校准 | 只用于「低于阈值则默认 continue」；阈值由第 3 步意图评估集定，不作其他用途 |
| 话题误判 | 事实写错行程 | 歧义时提问；`turn_ranges` 可追溯；状态覆盖受 `should_accept` 置信度仲裁保护 |
| 多实例部署 | stdio/HTTP 会话池在进程内 | 本期单实例；记录为限制 |
