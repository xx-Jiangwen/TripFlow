# TripFlow

对话式旅行规划 Agent。主 Agent 理解需求并分发，交通、研究、行程规划三个子 Agent 执行；插件宿主兼容 WorkBuddy 桌面端的 A 类插件包；机票、火车、酒店来自天翼出行的真实 MCP 数据。

![天翼出行机票卡片](docs/superpowers/reports/screens/tianyi-flight-card-1249x848.png)

## 功能

| 能力 | 说明 | 数据 |
|---|---|---|
| 查机票、火车、酒店 | 天翼出行远程 MCP，在插件面板填 API Key 后可用 | 真实 |
| 演示机酒 | 内置演示插件，卡片强制标注"演示数据" | 演示 |
| 景点 | OSM Nominatim + Overpass，多镜像容错；全部失败时降级并标注"降级数据" | 真实或降级 |
| 攻略 | 只读小红书采集快照；按城市检索，无需向量库 | 真实 |
| 行程规划 | 宿主轻量 planner：约束归一化 → 景点/攻略并行检索 → 生成 → 校验 → 有限修订 | — |
| 记忆 | 显式说出的偏好立即生效并可撤销；模型抽取的只进待确认列表；全局与行程两种作用域；过期自动归档、可恢复或彻底删除 | — |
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
│  Turn Resolver：模型语义提案 → 宿主边界校验 → 确定性 reducer │
│  主 Agent：工具循环；追问、确认、授权三道门由宿主强制      │
│    ├─ delegate_transport   → 交通子 Agent               │
│    ├─ delegate_research    → 研究子 Agent               │
│    └─ delegate_trip_planner → 宿主 HostTripPlanner       │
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
7. **行程规划由宿主轻量 planner 接管。** 单城与多城逐城规划共用确定性的约束归一化、景点/攻略并行检索、LLM 生成、现有校验/机酒边界兜底与有限修订；运行期不依赖 LangGraph、LangChain 或 Chroma，暂停恢复使用进程内请求级 checkpoint。交通检索在对话链路里仍由交通子 Agent 走插件。

## 记忆

长期偏好由语义模型提出、宿主校验并写入。`SemanticTurnPlan.preference_candidates`
是唯一对话入口：只允许饮食、行动能力、节奏、兴趣、常住地、备注六类；同行人数、
成员、房间/房型、日期、预算等本次行程参数只进入 `TravelState`/`RouteDraft`。
候选必须使用宿主定义的封闭结构并附本轮用户原话；用户明确且高置信的陈述可立即
成为 `active`，模型推断或较低置信只进 `proposed`，确认前不作为硬约束。旧的规则
偏好识别、每轮后台二次抽取和主 Agent `memory_propose` 工具均已退出写链。
`memory_items` 中全局类别为饮食、行动能力、常住地，节奏、兴趣和备注可按行程作用域保存。

写入时按规范值（canonical key）比较，不比较原句。同一件事分四类处理：

| 关系 | 含义 | 处理 |
|---|---|---|
| `same` | 同一个事实的不同说法（规范值相同） | 不新建，把新原话追加到原记忆的证据（最多 5 条） |
| `compatible` | 同一主题但可以同时成立（如不吃海鲜与不吃牛肉） | 直接新建，不追问 |
| `conflict` | 同一规范值但正反相反，或常住地/节奏等单值属性出现不同值 | 先新建（默认两条都留），再用卡片问「改成新的 / 两条都留」 |
| `unrelated` | 不同主题 | 新建 |

纠错由语义候选显式标记，宿主仅在原话与 confidence 门槛都通过时按上述决策归档旧项，
再新建；没有匹配目标不会误删。多值类别中相似但不同的规范值可按阈值问「是同一个意思吗」，
向量不可用时只走确定性 canonical 规则，不因相似度合并。

记忆问题复用 `need_input` 卡片，但不暂停本轮回复；一次只保留一个问题，若 Turn Resolver 已在等用户回答，就不发记忆问题并保留两条，在追踪里记录 `skipped_resolver_pending`。回答是宿主处理，不调用模型：改成新的 → 归档旧条目；同一个意思 → 归档新条目并把新原话并入旧条目证据；两条都留、其他回复或不回复 → 两条都保留，问题只问一次。

对话写链每轮只有 semantic resolver 一次自然语言模型调用：`MemoryStore.apply_semantic_preferences` 不调用关系分类模型，即使 `memory.semantic.llm_relation=true` 或调用方传入 `llm` 也不会发起 `memory_relation` 请求。近邻但规范值不同的候选完全按上面的确定性决策表处理：同极性相似度 ≥ `same` 时按 row 6 问「是同一个意思吗」，其余按 `compatible` 新建，两条都保留，不会静默覆盖已确认 `active`；明确纠错只归档目标旧项。近似候选的二次判断留给维护任务（见「语义合并问题」），由它在运行期调用关系分类器后再询问。

每轮实际生效的记忆随 SSE `memory_applied` 事件返回 `[{id, category, value, text}]`（`text` 是 `human_value`，如「不吃海鲜」），只要本轮应用了记忆就发送、不依赖「已记住」提示是否由宿主追加；前端按 id 渲染撤销卡片（如「已记住：不吃海鲜」）；撤销调用 `DELETE /api/memory/{id}`（软删除为 `archived`），只移除被撤销的那张卡片。

匹配阈值在 `config/config.yaml` 的 `memory.semantic` 下（`near=0.40`、`same=0.86`），可用环境变量 `TRIPFLOW_SEMANTIC_NEAR`、`TRIPFLOW_SEMANTIC_SAME` 覆盖；`same=0.86` 来自 `--canonical` 的 row-6 子集网格（0.01 步长）。离线复现：

```bash
.venv/bin/python evals/run_memory_semantic_evals.py             # 原句向量
.venv/bin/python evals/run_memory_semantic_evals.py --canonical # 规范短语向量
.venv/bin/python evals/run_memory_statement_evals.py            # 76 条语句规则覆盖（48 基础 + 28 对抗）
```

### 旧数据审计

偏好页主列表只显示规范化后的 `active` 长期偏好；`proposed` 独列为「待确认建议」，
可确认、忽略或删除。旧规则/抽取遗留的 `companion`、机器值、重复建议和非法作用域
不会进入主列表。审计先只读运行：

```bash
python scripts/audit_memory.py > memory-audit.json
python scripts/audit_memory.py --apply --backup /secure/path/memory-backup.json
python scripts/audit_memory.py --restore /secure/path/memory-backup.json
```

默认输出包含机器可读 `summary/issues` 和可读 `report`。`--apply` 必须显式给新备份
路径，在锁定事务内先写 0600 备份，只归档明确噪声，保留有效的
`user_explicit`/`user_confirmed` active 项；不确定值仅报告。真实库 apply 必须由
owner 确认，测试只用 `tripflow_test`。旧 Stage 2B 配置和录制评测保留作历史兼容：
旧 `llm_parse` 与后台抽取不参与对话写链，`llm_relation` 在运行时只用于维护任务的语义合并分类，
不再触发对话写链（`apply_semantic_preferences`）的关系模型调用；旧兼容方法 `apply_explicit_detailed`
仍保留并读取该配置，但没有对话入口，不属于运行时写链。

离线复现 2B 门控（默认读录制输出，`--live --record` 才调用模型）：

```bash
.venv/bin/python evals/run_memory_llm_evals.py
.venv/bin/python evals/run_memory_latency.py   # 测试后端 8781/8782，flag off/on 各 3 次
```

当前录制结果（`deepseek-v4.1-flash-1214`）：关系分类 35/36 = 97.2%（same 11/11、compatible 8/8、conflict 16/17；多值 17/18 = 94.4%；conflict→compatible 1 次，门控通过）；解析 b 行 19/20 = 95.0%、c 行误报 0/12、d 行负例误报 0/14（门控通过），预过滤 b 20/20、c 1/12、d 20/28。首字延迟（测试后端，主/Resolver 为瞬时 fake，仅解析调用真实模型）：flag off 中位数 19.7 ms，flag on 2166.9 ms（3 次：1981.1 / 2166.9 / 2252.4 ms）。

### 压缩与遗忘（切片 1–4）

- **行程生命周期**：`src/lifecycle.py` 用规则把行程分成规划中 / 进行中 / 已结束，依据归档时间、手动结束、结束日期、出发后 14 天窗口（有排期时取最后排期日）和 180 天无更新。数据库中的 naive DATETIME（`archived_at`、`updated_at`）按 UTC 解释并转换为 `Asia/Shanghai` 日历日，再判断归档/手动结束/180 天不活跃日期边界（回归用例 `tests/test_lifecycle_timezone.py`）。行程详情/列表带 `lifecycle_state`，可在行程页「标记为已结束」，也可以「恢复为进行中」（`POST /api/trips/{id}/activate`）；手动结束随后撤回时，按 `user_marked` 归档的记忆会由维护任务恢复（`trip_deleted` 不可恢复）。
- **过期与归档**：`memory_items.expires_at`（迁移 `011_memory_expiry.sql`）按规则计算：行程结束的记忆 +30 天（删行程为 0 天）、无行程的 trip 记忆 +180 天、待确认 proposal +14 天，全局记忆不过期。读路径（`list_items(status=active|proposed)`、上下文召回）过滤已过期行，但不写入数据库；后台维护任务负责归档并写入 `evidence.forgotten`。
- **恢复与彻底删除**：归档项在偏好页「已归档」区显示原因和时间，可恢复（`PATCH status: active`）；彻底删除调用 `DELETE /api/memory/{id}/purge`（`DELETE /api/memory/archived/purge` 清空已归档），MySQL 删除与 outbox `delete` 同一事务，ES worker 随后删除文档；归档超过 90 天的项由维护任务清理。`python -m src.memory.maintenance --reconcile-index --dry-run` 可打印 ES 中 MySQL 已不存在的文档数。
- **上下文压缩**：`render_memory_context` 把同一类别超过 5 条的活跃记忆压成一行规范值摘要（如 `- [diet] 不吃 海鲜；不吃 辣`），未知规范值保留各自一行；`active_for_context` 的预算按渲染后的文本估算。
- **精确合并与证据缩减**：维护任务按 `(category, canonical_key)` 合并重复的活跃记忆（全局跨行程、trip 限同一 `trip_id`），保留 `user_explicit` 且最早的，其他归档并记录 `merged_into`，引用合并到最多 5 条；超过 60 天未更新的记忆只保留最后 2 条证据引用。未知 key 永不合并。
- **维护运行**：CLI `python -m src.memory.maintenance [--dry-run] [--user-id ID]`，幂等；后端 lifespan 启动后台任务，立即跑一次后每 24 小时一次，用 Redis 锁 `tripflow:memory:maintenance`（TTL 1 小时）去重。环境变量 `TRIPFLOW_MAINTENANCE` 默认开启，设为 `0` 或 `off` 关闭；测试套件与临时后端必须设置 `TRIPFLOW_MAINTENANCE=0`。切片 1–4 不改配置模型文件，也不调用聊天模型或 embedding。

### 语义合并与忘记命令（切片 5–6）

- **语义合并问题**：维护任务在过期/恢复/清理/精确合并之后，对多值类别（饮食、行动能力、兴趣）的活跃记忆用相似度找规范值不同的候选对（全局跨行程、trip 仅同 `trip_id`；每用户每次最多 `memory.semantic.merge_pairs_per_run` 对，默认 5，环境变量 `TRIPFLOW_SEMANTIC_MERGE_PAIRS_PER_RUN` 可覆盖；未知 key 不参与）。`--dry-run` 只打印候选对，不调用分类模型也不写问题；真实运行在 `llm_relation` 开启且配置了 LLM 时调用现有关系分类器，`same` / `conflict` 写入 `memory_merge_questions`（迁移 `012_memory_merge_questions.sql`），`compatible` 或失败/无效输出不建问题。这里的 `llm_relation` 与关系分类器在运行时只用于维护任务的语义合并，不参与对话写链（旧兼容方法 `apply_explicit_detailed` 保留读取该配置，但没有对话入口）；对话写链每轮只有 semantic resolver 一次语义解析调用。一次聊天最多问一个问题：有 open 或超过 30 天的 asked 问题时在下一轮通过 `need_input` 卡片询问，标记 asked；下一轮不是回答则关闭卡片且 30 天内不再问。回答由宿主处理、无模型调用：「同一个意思」归档新条目并把它合并进旧条目；「保留旧的 / 保留新的」归档另一条；「两条都留」关闭问题且不删除。任一条目不再活跃时问题标 stale。
- **忘记命令**：宿主保留对明确 forget/never 语句的分类处理（精确类别词、第一人称与非疑问约束），命中后归档该类别所有 active/proposed 记忆并写 `evidence.forgotten.reason=user_requested`，`never` 同时写 `memory_suppressions`。抑制在同轮阻断统一语义偏好写入；`propose` 兼容入口也检查同一表。遗忘只做归档与抑制，不向助手回复追加提示；偏好页「恢复记录」解除抑制。这里保留的是用户要求的宿主动作，不用于识别新的长期偏好。

## 快速开始

前置：Docker Desktop、Python 3.12、`uv`、Node / npm。后端依赖统一声明在
`pyproject.toml`，前端锁定依赖在 `frontend/package-lock.json`。在干净 clone 的
仓库根目录先安装：

```bash
uv venv --python 3.12
uv pip install -e ".[dev]"
(cd frontend && npm ci)
```

若 `npm` 不在 PATH，而本机 Node 安装在 `~/.local/node`：

```bash
export PATH="$HOME/.local/node/bin:$PATH"
(cd frontend && npm ci)
```

复制配置样例并填写自己的值（不要把 `.env` 或真实密钥提交到 git）：

```bash
cp .env.example .env
```

- `ARK_API_KEY`：必填，默认 `qwen` / `qwen-fast` 聊天模型走火山引擎 Ark。
- `DASHSCOPE_API_KEY`：必填，向量与语义检索的 embedding 仍走 DashScope。
- `TRIPFLOW_SECRET_KEY`：必填，用于插件凭据加密；填任意足够长的随机串。
- `TRIPFLOW_COOKIE_SECURE=0`：本地 HTTP 调试使用；HTTPS 部署不设或设为 `1`。
- 可选聊天模型 key（`ANTHROPIC_API_KEY`、`OPENAI_API_KEY`）在 `.env.example` 中保留为注释。

攻略快照不在 git 中，运行和完整测试需要 `data/xhs_travel_dataset/posts.csv`，且仓库
不会自动下载它。若已有快照，可链接到默认目录（脚本也支持已有的
`TRIPFLOW_XHS_DIR` 环境变量）：

```bash
TRIPFLOW_XHS_DATASET_SOURCE=/path/to/existing/xhs_travel_dataset \
  ./scripts/link_dataset.sh
# 或在已设置 TRIPFLOW_XHS_DIR 的 shell 中：
TRIPFLOW_XHS_DIR=/path/to/existing/xhs_travel_dataset ./scripts/link_dataset.sh
```

也可以不建软链，直接在 `.env` 中把 `TRIPFLOW_XHS_DIR` 指向包含 `posts.csv` 的快照。
快照缺失时后端会明确报错；只有明确接受无攻略模式时才设
`TRIPFLOW_ALLOW_MISSING_XHS=1`。

```bash
./scripts/dev_up.sh    # 准备 MySQL / Redis / ES，并初始化 ES 索引
./scripts/start_all.sh # 启动 MySQL / Redis、后端 :8000、前端 :5173
```

`dev_up.sh` 启动前先探测 `http://localhost:9200`：已有 green / yellow 的健康 ES
时直接复用，不启动或构建项目自带的 `es`；没有健康 ES 时显式启用
`--profile legacy-es`，准备 IK、构建并启动项目 ES，等待 MySQL / Redis / ES
健康后运行 `scripts/init_es.py`。项目 ES 失败时可按脚本提示查看
`docker compose --profile legacy-es logs --tail=100 es`。

`start_all.sh` 会静态预检 `.env` 中三个必填变量，启动 compose 默认启用的
MySQL / Redis，并要求 `localhost:9200` 已有健康 ES；没有时脚本报错并提示先运行
`./scripts/dev_up.sh` 或启动外部 ES。后端启动后，脚本只以
`GET http://127.0.0.1:8000/api/ready` 的 HTTP 200 判断就绪；失败会打印
`logs/backend.log` 路径和末尾并以非零状态退出。`/api/health` 仅表示进程存活，
`/api/ready` 则并行、限时检查 MySQL `trips` 表可读、Redis `ping` 和 ES `ping`，
全部成功返回 200 / `ready`，任一失败返回 503 / `not_ready`，不暴露异常详情。
停止前后端仍用 `./scripts/start_all.sh stop`。

打开 http://localhost:5173 ，注册后在左侧「插件」里连接天翼出行并填入 API Key，即可真实查询。模型在 `config/models.yaml` 里配置。

## 测试与评测

```bash
TRIPFLOW_XHS_DIR="$PWD/data/xhs_travel_dataset" \
  .venv/bin/python -m pytest tests -q           # 后端全量测试
(cd frontend && npm test && npm run build)      # 前端测试与生产构建（Vitest 用 --maxWorkers=2 限制测试并发，仅影响测试）

.venv/bin/python -m evals.run_step3b_evals     # 离线评测（录制的模型响应，不花钱）
```

2026-12-28 在 MySQL / Redis / ES 可用、挂载完整攻略快照的隔离环境中，使用非敏感
占位 `ARK_API_KEY=test-key`、`DASHSCOPE_API_KEY=test-key` 运行，当前基线为后端
**1632 passed / 4 skipped / 0 failed**；前端 **47 个测试文件、317 passed**，
`npm run build` 通过。4 个跳过分别是：Kimi 模型不匹配、未配置
`ANTHROPIC_API_KEY`、天翼出行 live 测试，以及默认跳过的 LLM live 测试；后两者
分别需要 `TIANYI_TRAVEL_LIVE=1`、`TRIPFLOW_LLM_LIVE=1` 和各自有效 Key 显式开启。
这些 Key 不随仓库提交；缺少模型 Key 时还会有更多集成用例 skip。

攻略快照是验收环境的一部分：上面的测试命令默认使用
`$PWD/data/xhs_travel_dataset/posts.csv`。未挂载时目的地与攻略数据相关用例会跳过
或因缺少资料而降级，先按「快速开始」链接快照可以复现当前口径。

存量行程的时间轴顺序默认只读审计；确认并准备独立备份路径后，才显式回填：

```bash
.venv/bin/python scripts/audit_trip_order.py > /tmp/trip-order-audit.json
.venv/bin/python scripts/audit_trip_order.py --apply --backup /tmp/trip-order-backup.json
.venv/bin/python scripts/audit_trip_order.py --restore /tmp/trip-order-backup.json
```

`--apply` 只调整乱序日期的 `sort_order`，不修改时间、标题或到达日内容；到达时间
未知或疑似早于交通到达的活动只留在审计报告中供人工处理。备份以 `0600` 权限独占
创建，目标路径已存在会拒绝覆盖；`--restore` 先校验 item 集合仍与备份一致，再在单
事务中避开唯一键写回原始顺序，集合已变化时拒绝用旧备份覆盖。

真实 token 基准（会消耗模型额度，禁止放进 CI）：`.venv/bin/python scripts/bench_turns.py --base-url http://127.0.0.1:8010 --cleanup`
离线提示词预算对照（不调用模型）：`.venv/bin/python scripts/prompt_budget_report.py`

2026-12-25 在挂载完整攻略快照的环境中，`run_step3b_evals` 所有 gate 通过：
路由 15/15、话题归属 100%、出发地与目的地 15/15、歧义处理 6/6、已确认字段被误改
0 次、记忆范围错误率 0.0%、带记忆内容的插件调用 0 次。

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
src/memory/        偏好 typed schema、检索、存储；旧规则/抽取仅为兼容面
src/trips/         行程工作区
src/auth/          登录与会话
src/agent/planner/, src/providers/, src/validation/   宿主轻量行程规划、景点检索与确定性校验
plugins/builtin/   内置插件包
frontend/          Vue 3 + Vite + TypeScript
evals/             memory / step3b 离线评测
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
- v1.1 发布说明：`docs/RELEASE_NOTES_v1.1.0.md`
- 实施报告与截图：`docs/superpowers/reports/`
