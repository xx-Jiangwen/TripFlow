# ADR-001：宿主轻量 planner 接管行程规划并移除 LangGraph

- 日期：2026-12-24
- 状态：已采纳，实施完成
- 决策代号：方案 B

## 背景与问题

旧 `src/orchestrator.py` 用 LangGraph `StateGraph` 编排完整的多 Agent 规划链。
它在 live 路径只有两处调用：

1. `src/agent/loop.py::_run_trip_planner`：单城规划，完整图固定传入
   `skip_transport=True`；
2. `src/agent/route/stages.py::_run_route_itinerary`：多城为每城运行一次
   `Orchestrator.run(..., skip_transport=True, travel_state=None)`。

图内保留的航班、酒店查询、mock、旧阶段路由与大量兼容节点在 live 路径不执行，
却继续带来 `langgraph`、`langchain-core`、`chromadb` 等运行依赖以及旧测试、旧
离线评估和双轨维护成本。宿主已有 `travel_state`、`route_draft`、`route_workflow`，
旧图又维护一套 `TripState` 状态机，状态与恢复语义重复。

## 候选方案

- **A：继续维护旧图。** 保留现有节点、向量库与旧依赖，但继续承担不执行分支、
  两套状态机与依赖升级成本。
- **B：抽宿主轻量 planner 后删除旧图。** 只迁移 live 需要的参数归一化、并行
  检索、LLM 生成、确定性校验、有限修订与 checkpoint/resume。
- **C：维持现状。** 不处理不执行分支与双轨状态机。

Owner 已确认采用 **B**。旧图不再具备迁移价值；保留它会持续诱发依赖和契约漂移。

## 决策

新增 `src/agent/planner/`，单城与多城统一使用 `HostTripPlanner`。执行器由一组
显式步骤组成，不引入隐式图状态机：

1. `params.py::normalize_constraints` 用确定性代码归一化主 Agent 传入的
   `constraints`（`dest`/`city`、天数、日期、来源地、预算、成员、兴趣、偏好）。
2. `retrieval.py` 并行调用现有 OSM/Overpass provider 与只读小红书攻略快照；
   各分支独立超时与异常隔离，产出 `TaskReport`。
3. `plan_agent` 优先调用 `chat_json`（缺失时回退 `chat`），生成完整行程；校验
   失败时只针对具体 ERROR 做定向修订。
4. 每轮执行现有确定性校验。未确认机酒由
   `strip_unconfirmed_booking_items` 移除并重算账目，之后以交付口径复校；REASK、
   RETRIEVE、REVISE 分流与无进展/轮数上限仍由 `src/validation/` 决定。
5. `src/validation/evidence.py` 只承认非空的结构化景点检索报告为 `search:*` 证据；
   攻略正文不算事实证据，旧机酒报告名也不再作证。

`HostTripPlanner` 返回 `PlannerResult`；宿主只消费
`param_result`、`itinerary`、`errors`、`travel_state`、检索报告和校验历史。
`loop.py` 与 route workflow 保留既有 progress、deadline、artifact、SSE、酒店和
最终合成行为。

## 后果与行为变化

1. **单城不再做二次 LLM 参数解析。** `delegate_trip_planner` 不再调用
   `query_rewrite`、`intent_agent` 或 `param_extract`，以主 Agent 传入的
   `constraints` 为准。缺少 `dest`/`city`、合法 `days` 或目的地不受支持时直接
   返回 `ParamResult(complete=False, ...)`，宿主走 `NEED_INPUT`。主 Agent 的
   工具描述已要求传完整 constraints；多城与景点阶段由宿主生成 `city_params`。
2. **攻略检索改为只读快照。** 使用
   `src.knowledge.search.search_guides`（可由 `TRIPFLOW_XHS_DIR` 指向采集快照），
   不再启动进程内 Chroma 向量库，`chromadb` 依赖已移除。
3. **景点检索直接使用 provider。** 宿主调用
   `src.providers.select_provider().search_attractions`，不再经旧
   `search_agent`/`MockMCPServer` 包装；失败或超时仅降级对应分支。
4. **pause/resume 保留协议，改为请求级重放。** 宿主仍传递
   `planner_checkpoint`、`planner_snapshot`、`planner_resume_note`，缺失
   checkpoint 时仍记录 `trip_planner_checkpoint_missing` 并回退 fresh run。
   新 planner 的进程内 checkpoint 表以 `thread_id` 保存原始 query 与约束；
   取消时保留，正常完成时清理。恢复使用原始请求并追加一次
   `用户补充：{note}`，再从头执行参数归一化、检索、生成与校验；同一 note
   多次暂停/恢复不会重复追加。不再存在 LangGraph 节点级 checkpoint 跳过。
5. **运行依赖与维护面缩小。** `langgraph`、`langchain-core`、`chromadb` 以及
   旧图、`src/agents/`、`TripState`、旧阶段路由、`RAGStore`、`MockMCPServer`、
   `src/retrieval.py`、`src/config_limits.py`、旧规划测试与旧机酒/多 Agent eval
   已删除。memory/step3b 等 live eval 资产保留。
6. **产品边界不变。** HTTP 路由、SSE 事件名、artifact renderer/字段语义、数据库、
   前端与参考价/链接口径均不变。系统仍不提供机酒查询/预订；未确认机酒不得
   写入交付行程，已确认锁定项必须保留。

## 复审条件

- 未来若确实需要真正独立的多阶段 planner 工作流或复杂并行任务图，再评估
  轻量 DAG/任务调度抽象；不要以“方便加节点”为理由重新引入隐式图状态机。
- 若单城体验因主 Agent 未填 constraints 而频繁追问，优先在主 Agent/宿主侧补
  确定性参数解析或工具参数校验，不在 planner 内恢复旧 LLM
  intent/param 提取链。
- 若进程重启后必须恢复正在执行的规划任务，再把进程内 checkpoint 替换为明确
  的外部持久化协议；当前语义是重启后缺失并安全回退 fresh run。

## 回滚

本决策不改数据库、外部 HTTP 契约或前端。合并前可将当前 worktree 整体丢弃或
重建；合并后按迁移提交 `git revert`，旧实现可从基线 `e9cf6ab` 恢复，并同步恢复
`pyproject.toml` 中的三项依赖。

