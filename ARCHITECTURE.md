# TripFlow 现行架构

> 最后更新：2026-12-24

本文描述当前仓库的真实结构。Agent 的对外契约、SSE 事件和业务基线见
[`docs/AGENT_CONTRACTS.md`](docs/AGENT_CONTRACTS.md)，产品范围见
[`docs/product/TripFlow_Core_Travel_Product_Plan.md`](docs/product/TripFlow_Core_Travel_Product_Plan.md)。

## 1. 系统边界

TripFlow 是对话式旅行规划应用。Vue 3 + TypeScript 前端只与 FastAPI 后端的
JSON / SSE API 通信；后端用 MySQL 保存业务事实，用 Elasticsearch 提供可重建的
检索索引，用 Redis 做登录限流等瞬时协调。MySQL 不可用时工作区接口明确返回
503，不使用会静默丢历史的进程内会话。

`POST /api/agent/chat` 是唯一对话入口。旧 `/api/plan`、`/api/chat`、
`/api/chat/stream` 和 `/api/progress/{id}` 已移除。HTTP 契约和 SSE 事件顺序
以 `docs/AGENT_CONTRACTS.md` §7 为准。

## 2. 后端分层

| 层 | 入口 | 职责 |
|---|---|---|
| FastAPI 组装 | `src/api.py` | lifespan、连接池、健康检查、攻略图片和五组 router 挂载 |
| HTTP 适配 | `src/{trips,auth,plugin_host,agent}/router.py`, `src/memory_router.py` | 请求校验、认证/CSRF、状态码、SSE 响应包装 |
| Agent 核心 | `src/agent/` | Turn Resolver、`turn_service`、工具循环、`route/` 工作流、`store/` 持久化与上下文 |
| 插件宿主 | `src/plugin_host/` | WorkBuddy 清单、注册、MCP 运行时、凭据、SSRF 防护、额度与缓存 |
| 记忆 | `src/memory/` | 规则与模型辅助、MySQL 写入、ES 检索与 outbox、维护任务 |
| 行程工作区 | `src/trips/` | 行程 CRUD、版本冲突、锁定项和生命周期 |
| 规划器 | `src/agent/planner/`, `src/providers/`, `src/validation/` | 宿主轻量 planner：约束归一化、并行景点/攻略检索、生成、校验与有限修订 |
| 中立基础 | `src/token_estimate.py`, `src/json_utils.py`, `src/errors.py`, `src/lifecycle.py`, `src/expiry.py`, `src/embedding.py`, `src/observability/trace.py` | 不反向依赖业务层的共享能力 |

依赖方向由 `tests/test_import_boundaries.py` 用 AST 守卫：不得出现模块级循环，
`models` 不依赖其他 `src.*`，LLM/记忆/行程/插件核心不反向依赖上层或彼此。
记忆 HTTP 适配器放在顶层 `src/memory_router.py`，使领域包 `src.memory` 不依赖
认证层；旧导入路径保留兼容 re-export。

## 3. 一次对话的数据流

```text
Browser
  └─ POST /api/agent/chat (cookie + X-Requested-With, SSE)
       └─ agent.router: 校验请求、构造 StreamingResponse、包装取消/追踪流
            └─ agent.turn_service: 准备请求、解析 turn、流式执行与收尾
                 ├─ TurnResolver + 五层上下文 + MySQL 会话/任务/artifact
                 ├─ AgentRunner 工具循环
                 │    ├─ 主 Agent 直接调用已挂载插件工具
                 │    ├─ delegate_transport / delegate_research 子 Agent
                 │    ├─ delegate_trip_planner → HostTripPlanner（单城）
                 │    └─ 多城市 route workflow（查价、分配、酒店、最终行程）
                 └─ PluginHost → 进程内 MCP 或受控远程 MCP
```

宿主代码而不是模型强制追问、确认、授权、取消、artifact 持久化和单活轮次围栏。
工具结果先作为不可信数据归一化；artifact 写入 MySQL 后才发对应 SSE 事件。

## 4. 行程规划与工具

主 Agent 只看到直接可调用的工具与 delegate 能力。transport/research 子 Agent
有独立的、有界 LLM 工具循环；`trip_planner` 与多城逐城规划共用
`src/agent/planner/HostTripPlanner`：确定性归一化宿主 constraints，并行检索
景点与小红书攻略快照，调用 `plan_agent` 生成，再走确定性校验、机酒边界兜底与
有限修订。多城市比较走 route 工作流，先确认日期/人数/分配，再查交通价格、
选择景点和酒店，最后输出唯一行程。行程规划不依赖 LangGraph 或进程内向量库；
每一步仍由宿主状态驱动，不依赖模型记忆。决策与恢复语义见
[`ADR-001`](docs/technical/ADR-001-host-trip-planner.md)。

插件分内置与用户自定义两类。内置包可提供进程内或远程 MCP；用户自定义只允许
远程 MCP。远程调用每次重新解析并固定已验证公网 IP，校验重定向，凭据使用
Fernet 加密保存在 MySQL。

## 5. 存储与检索

| 数据 | 真相源 | 派生/辅助 |
|---|---|---|
| 用户、会话、消息、轮次 trace | MySQL | ES 索引用于历史检索 |
| 长期记忆与纠正证据 | MySQL | ES `memory_items` 索引 |
| 行程、字段版本、锁定项 | MySQL | — |
| 对话 artifact 与 route draft | MySQL | — |
| 插件凭据、启停、自定义包 | MySQL / 用户插件目录 | — |

MySQL 业务写入与 outbox 在同一事务提交；后台 worker 把新增/更新/删除同步到
ES，失败可重试，也可由 `scripts/reindex_from_mysql.py` 全量重建。ES 不可用
时历史检索明确返回错误，不伪装成“没有结果”。

## 6. 前端

`frontend/` 是 Vue 3 + Vite + TypeScript 单页应用，使用原生 `fetch` 与
`ReadableStream` 解析 SSE，不使用 UI 框架或 Axios。主要目录：

- `src/stores/`：会话、运行队列与流式状态。
- `src/components/shell/`、`chat/`、`panels/`、`cards/`：工作台、消息、侧栏与
  artifact 渲染；artifact 类型由后端卡片事件决定。
- `src/components/panels/TripMap.vue`：Leaflet 行程地图。
- `src/api/`、`src/types/`、`src/utils/`：HTTP/SSE、类型与纯函数适配。

前端保持服务端事实优先：用户发送、取消、重试、刷新和切换会话都以 MySQL 持久化
状态为准；Markdown 渲染经过 DOMPurify。

## 7. 目录

```text
src/                  Python 后端与共享基础模块
plugins/builtin/      内置 WorkBuddy 兼容插件包
frontend/             Vue 3 对话工作台
data/                 本地攻略与运行数据（部分不入库）
evals/                memory / step3b 等当前离线评测与录制响应
scripts/              启动、迁移、索引重建和指标脚本
docs/product/         产品边界与计划
docs/technical/       技术设计
docs/roadmaps/        路线图
docs/superpowers/     历史设计、计划与报告（保留历史措辞）
tests/                pytest 单元/契约/集成测试
```

## 8. 启动、测试与验收

完整前提与配置以 `README.md` 的「快速开始」为准：在干净 clone 中用
`uv venv --python 3.12`、`uv pip install -e ".[dev]"` 安装后端依赖，进入
`frontend` 执行 `npm ci`（Node 不在 PATH 时补 `$HOME/.local/node/bin`），再复制
`.env.example` 为 `.env` 并填齐聊天、embedding 与插件加密配置。攻略快照不在
git 中，须有 `data/xhs_travel_dataset/posts.csv`；可用
`./scripts/link_dataset.sh` 链接已有快照，或用 `TRIPFLOW_XHS_DIR` 指向它。

`./scripts/dev_up.sh` 会探测 `localhost:9200`：有健康外部 ES 就复用，否则显式
启用 `legacy-es` profile 启动项目自带 ES。`./scripts/start_all.sh` 不启动项目 ES，
依赖不就绪时失败；后端只有在 `/api/ready` 三项依赖检查全部通过后才算就绪。

```bash
cp .env.example .env
./scripts/dev_up.sh
./scripts/start_all.sh

TRIPFLOW_XHS_DIR="$PWD/data/xhs_travel_dataset" \
  .venv/bin/python -m pytest tests -q
.venv/bin/python -m pytest tests/test_import_boundaries.py -q
.venv/bin/python -m evals.run_step3b_evals
(cd frontend && PATH="$HOME/.local/node/bin:$PATH" npm test)
(cd frontend && PATH="$HOME/.local/node/bin:$PATH" npm run build)
```

后端测试依赖本机 MySQL / Redis / Elasticsearch 与攻略快照；缺失时依赖它们的
用例会跳过。前端测试使用 Vitest。测试状态与参考评测见 `README.md`，不要从历史
截图或归档设计推断当前行为。
