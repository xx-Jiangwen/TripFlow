# TripFlow

对话式旅行规划 Agent。主 Agent 理解需求并分发，交通、研究、行程规划三个子 Agent 执行；插件宿主兼容 WorkBuddy 桌面端的 A 类插件包；机票、火车、酒店来自天翼出行的真实 MCP 数据。

![天翼出行机票卡片](docs/superpowers/reports/screens/tianyi-flight-card-1249x848.png)

## 功能

| 能力 | 说明 | 数据 |
|---|---|---|
| 查机票、火车、酒店 | 天翼出行远程 MCP，在插件面板填 API Key 后可用 | 真实 |
| 演示机酒 | 内置演示插件，卡片强制标注"演示数据" | 演示 |
| 景点 | OSM Nominatim + Overpass，多镜像容错；全部失败时降级并标注"降级数据" | 真实或降级 |
| 攻略 | 规划器内部的本地攻略库 RAG | 真实 |
| 行程规划 | LangGraph 编排：解析 → 检索 → 规划 → 校验 → 修订 | — |
| 记忆 | 显式说出的偏好立即生效并可撤销；模型抽取的只进待确认列表；全局与行程两种作用域 | — |
| 我的行程 | 在对话里确认后保存；行程卡片可锁机酒 | — |
| 插件 | 内置 5 个；用户自定义只支持远程 MCP（表单创建、SSRF 校验、导出） | — |
| 运行指标 | 每轮记录耗时、token、工具结果；`GET /api/agent/metrics` 与 `scripts/metrics_report.py` | — |

产品边界：只做价格展示和跳转链接，不做站内下单、支付和预算。

## 架构

```
浏览器（Vue 3 对话工作台，SSE）
        │
┌───────▼──────────────────────────────────────────────┐
│ FastAPI 宿主                                           │
│  登录 · 会话 · 记忆 · 行程 · 指标                        │
│  Turn Resolver：规则 + 模型，做改写、相关性和话题判定     │
│  主 Agent：工具循环；追问、确认、授权三道门由宿主强制      │
│    ├─ delegate_transport   → 交通子 Agent               │
│    ├─ delegate_research    → 研究子 Agent               │
│    └─ delegate_trip_planner → LangGraph 行程规划         │
│  插件宿主：WorkBuddy A 类包 + ai.TripFlow 扩展           │
│    ├─ 天翼出行（远程 MCP，真实）                          │
│    ├─ 携程问道（远程 MCP，默认关闭）                      │
│    ├─ 景点搜索（进程内 MCP，OSM）                        │
│    ├─ 机酒演示（进程内 MCP，演示数据）                    │
│    ├─ 行程工作区（进程内 MCP）                           │
│    └─ 用户自定义插件（仅远程 MCP）                        │
│  存储：MySQL 真相源 · ES 派生索引（outbox）· Redis 限流  │
└───────────────────────────────────────────────────────┘
```

## 核心设计决策

1. **约束由宿主强制，不靠提示词。** 追问、确认、授权、演示数据标注、步数、预算和截止时间都在代码里；提示词只负责表达。原因是只写在提示词里的约束会被模型绕过。
2. **MySQL 是真相源，ES 是派生索引。** 对话、记忆、行程都可删可审计；写入经 outbox 异步同步到 ES，ES 只用于检索。
3. **记忆以纠错代替确认。** 用户显式说出的偏好立即生效并可撤销；模型抽取的只进待确认列表。已确认的字段不会被后续轮次静默覆盖（评测为 0 次）。
4. **会话由用户控制。** 系统不切换、不拆分会话；同一会话里的多个话题由 Turn Resolver 区分，切换时由用户选择"替换"还是"另开"。
5. **插件兼容 WorkBuddy 包格式，扩展单独放。** TripFlow 自己的字段放在 `ai.TripFlow/plugin.json`，不写进 `plugin.json` 的 extensions。用户自定义插件只允许远程 MCP，避免本地代码执行；每次连接都做 SSRF 校验并锁定已验证的 IP。
6. **第三方工具输出是不可信数据。** 它只作为工具消息进入上下文，其中的指令不执行；记忆内容不发给第三方插件（评测为 0 次）。
7. **行程规划保留原有的 LangGraph 编排**，作为子 Agent 被主 Agent 调用；交通检索在对话链路里改由交通子 Agent 走插件。

## 快速开始

前置：Docker Desktop、Python 3.12、Node。

```bash
cp .env.example .env        # 填 DASHSCOPE_API_KEY
# 另加两行：
#   TRIPFLOW_SECRET_KEY=<任意足够长的随机串>   # 加密插件凭据
#   TRIPFLOW_COOKIE_SECURE=0                    # 本地 http 调试
./scripts/dev_up.sh         # 首次：拉 IK 分词、构建 ES 镜像、起 MySQL/Redis/ES、建索引
./scripts/start_all.sh      # 日常：起依赖 + 后端 :8000 + 前端 :5173
```

打开 http://localhost:5173 ，注册后在左侧「插件」里连接天翼出行并填入 API Key，即可真实查询。模型在 `config/models.yaml` 里配置。

## 测试与评测

```bash
.venv/bin/python -m pytest tests -q            # 后端：812 通过，3 跳过
cd frontend && npm test && npm run build       # 前端：45 个测试

.venv/bin/python -m evals.run_step3b_evals     # 离线评测（录制的模型响应，不花钱）
.venv/bin/python -m evals.run_evals_multiagent # 多 Agent 场景
.venv/bin/python -m evals.run_evals            # 旧机酒比价链路基线
```

真实 token 基准（会消耗模型额度，禁止放进 CI）：`.venv/bin/python scripts/bench_turns.py --base-url http://127.0.0.1:8010 --cleanup`
离线提示词预算对照（不调用模型）：`.venv/bin/python scripts/prompt_budget_report.py`

`run_step3b_evals` 的结果：路由 15/15、话题归属 100%、出发地与目的地 15/15、歧义处理 6/6、已确认字段被误改 0 次、记忆外泄到第三方插件 0 次。

`run_evals_multiagent`：5/5。信息不足时规划器会带选项追问，不生成行程。

`run_evals` 是旧机酒比价链路的基线，2/4；它不在对话链路里，失败原因与当前产品无关。

## 实测（真实模型）

10 轮真实对话，模型 kimi-k3.1-pro，临时账号，未连接天翼出行。数字来自每轮落库的追踪记录，用 `scripts/metrics_report.py` 汇总。

| 指标 | 数值 |
|---|---|
| 完成率 | 90%（9 轮完成，1 轮停在确认门，属于正常流程） |
| 首字响应 | P50 6.0 秒，P95 6.7 秒 |
| 整轮耗时 | P50 10.2 秒，P95 92.2 秒 |
| 每轮 token | 平均 10,614，P95 26,993 |
| 工具失败率 | 0%（10 次调用：5 次有数据，2 次无结果，2 次未授权，1 次等确认） |
| 排行程一轮 | 148.6 秒 |

口径：首字响应是请求受理到第一段文字；完成率是 `completed` 轮数除以总轮数；token 只统计供应商返回了用量的调用。

## 目录

```
src/agent/         主 Agent、子 Agent、Turn Resolver、话题、轮次追踪
src/plugin_host/   插件清单、注册、运行时、鉴权、用户插件、SSRF
src/memory/        记忆抽取、规则、检索、存储
src/trips/         行程工作区
src/auth/          登录与会话
src/orchestrator.py, src/agents/, src/providers/, src/validation/   LangGraph 行程规划
plugins/builtin/   内置插件包
frontend/          Vue 3 + Vite + TypeScript
evals/             离线评测
scripts/           启动、迁移、指标报表
docs/superpowers/  设计稿、实施方案、报告与截图
```

## 已知限制

- 规划一轮行程约两分半（实测 148.6 秒，含先查景点）。
- 景点依赖公共 OSM 服务，偶尔会降级；降级时卡片会标注。
- 天翼出行只覆盖国内机票、火车和酒店，不含国际机酒。

## 文档

- 设计稿：`docs/superpowers/specs/2026-12-08-chat-plugin-agent-design.md`
- 架构与契约：`ARCHITECTURE.md`、`docs/AGENT_CONTRACTS.md`
- 实施报告与截图：`docs/superpowers/reports/`
