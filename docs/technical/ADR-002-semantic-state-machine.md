# ADR-002：模型语义提案、宿主边界与确定性状态机

- 日期：2026-12-27
- 状态：已采纳，W1/W2 实施
- 关联：ADR-001、`docs/AGENT_CONTRACTS.md` §7.1、§7.10–§7.14

## 背景

v1.0 的对话入口同时维护三套自然语言解释：Resolver 的槽位/意图正则和小分类
模型、路线状态机的日期/城市/人数/天数分配正则，以及 transport guard 对任务
文本的日期和城市提取。它们各自有优先级与默认值，模型改写、规则猜测和持久化
状态可能给出不同答案；用户修改早先字段后，旧路线、酒店、价格和最终行程也缺少
统一的失效归属。

这类问题不能用“模型失败后再猜一次”修补。模型擅长理解省略、指代和跨字段修改，
但事实白名单、锁定、日期窗口、业务不变量、写库和确认门必须由代码决定。一次失败
解析若回退到正则，就会在模型不可用或低置信度时仍静默写入猜测值，继续保留双轨。

## 决策

自然语言回合统一走下列单向流程：

1. `semantic/parser.py` 接收当前 `TravelState`、`RouteDraft`、pending question、
   最近对话、话题范围和宿主允许的动作，发起一次语义解析生成 JSON 提案。非法
   JSON/schema 最多重试一次（因此最多两次模型请求）；超时、不可用、低置信度
   均安全失败，不回退文本规则。
2. `semantic/schemas.py` 定义 `SemanticTurnPlan`、`StatePatch`、`Clarification`、
   `Evidence` 和 W2 预留的 `PreferenceCandidate`。模型只表达意图和候选修改，
   不能调用工具、写库、确认保存或决定版本成功。
3. `semantic/boundaries.py` 做集中校验：城市复用 `src/destinations.py`，日期在
   `[today, today+365]`，天数 1–30，人数/房间/房型/预算合法，城市角色与顺序、
   每日分配总和无冲突；关键值必须有用户原话或只用于保留的当前状态依据；检查
   互斥 patch、锁定字段、会话归属与 topic 所有权。
4. `semantic/reducer.py` 是唯一状态迁移入口。它按乐观版本归约一批 patch，支持
   set/add/remove/replace/clear、多字段、修改旧字段、取消/清空和 pending 的消费
   或保留。现有 JSON 列保持原结构；`apply_semantic_state` 在同一事务中锁定话题、
   比较版本并保存 TravelState、RouteDraft 与 pending，冲突时整轮不覆盖。
   交通/酒店缺失项由模型提案 `route_draft.leg_action`，reducer 从宿主 pending
   keys 生成 enum 驱动的 override/refresh，不接受模型自带内部键。
5. `semantic/questions.py` 只依据归约后的 typed state 追问。既有路线顺序、日期
   bounds、偏好与每城天数选项保留，但不再读取或解析用户回答文本。
6. Resolver 把结果投影为兼容的 `TurnIntent` 交给主链；route planner 只接收宿主
   typed constraints；loop 在真实插件/planner 调用前统一检查工具参数。结构化
   前端动作继续由宿主直接执行，不调用语义模型。

模型与宿主的职责边界如下：

| 能力 | 模型 | 宿主 |
|---|---|---|
| 理解自然语言、提出意图/候选 patch | 可以 | 校验并决定是否应用 |
| 城市白名单、日期/范围/预算/分配规则 | 不可决定 | 唯一裁决 |
| 读锁/写锁、用户归属、版本比较 | 不可 | 事务内裁决 |
| 调用插件/planner 与生成 artifact | 可以选工具 | 校验参数并执行 |
| 保存行程、确认门、原子写库、rollback | 不可 | 唯一执行者 |
| 下一问 | 可提出澄清候选 | 从合法状态确定 |

## 保留规则

以下业务不变量不因引入语义层而改变：

- `confirmed:flight` 固定航班保护、行程 canonical 时间序与保存确认门；
- 保存行程的会话/用户/artifact 归属、确认状态、单事务原子写入与 rollback；
- 路线 / 酒店 / 景点现有字段与 artifact 契约、route retry、酒店拆分/合并/选择；
- 未确认机酒不得写成已预订，planner 校验、定向修订、deadline 和安全降级；
- route compare 只比较交通参考价；选定路线继续走景点分配→酒店→最终行程三阶段；
- 多工具挂载先做 mount/启用/用户授权硬过滤，再按 top_k 与 pinned 选择；
  router/vector 异常时只做「核心+pinned+lexical top_k」有界降级并记录 trace；
  AgentRunner 执行层只接受本轮 active tool 集合内的工具名；
- 前端请求、SSE 事件、structured actions 与数据库列保持向后兼容。

W1 保留既有 memory 读写与 extraction 链，`preference_candidates` 只是输入占位。
原 `guide_intent.py` 的关键词规则已删除，攻略查询只由语义计划的 `guide_queries`
提供。保存行程时为旧 artifact 标题做的城市字面匹配只是可信展示数据的格式回退，不识别
用户意图、不写状态。

## 删除的规则职责

- Resolver 删除 `_heuristic_params`、`_parse_slot`、规则 pending 解析和旧小分类
  model fallback；
- 路线 Comparator 不再 import/call `parse_route_request` 或 `parse_answer`；
  `next_question` 委托 `semantic/questions.py`；
- route pending 的日期、城市、天数分配、人数/房型回答不再由正则 `parse_answer`
  解释；`_route_resume_call` 只把 reducer 后的 draft 交给 planner；
- 缺失航段/酒店的 train、retry、skip、show-existing 与用户报价改由
  `route_draft.leg_action` patch + reducer 表达；`refresh_keys` 只在当轮上下文
  传给 planner，不新增持久化列；
- transport 子 Agent 不再让宿主从自由文本正则猜缺失字段；真实工具调用由
  `semantic/tools.py` 按 typed state、用户本轮输入和工具 schema 边界拒绝/追问。

## 失效矩阵

矩阵定义在 `semantic/reducer.py::INVALIDATION_MATRIX`，不散落在各动作中：

- 出发地、目的地/城市集合、顺序、日期、总天数或每日分配变化：路线选项、航班、
  火车、酒店、景点、价格和最终行程；
- 人数、成员、房间数或房型变化：酒店、价格和最终行程；
- 偏好/兴趣变化：景点草稿和最终行程；
- 预算变化：路线/交通/酒店比较与最终行程。

草稿内旧 `leg_overrides`、待查 leg、待续酒店 artifact、已问标记与错误反馈同步清除；
已持久化 artifact 的约束 fingerprint 与 `state_version` 随归约后的状态失配，查询
结果按 stale 处理并提示需要重新生成。用户明确改约束时不会清空无关字段；被锁定
字段只有 `replace/remove/clear` 且明确修改提案才可覆盖，否则记录拒绝原因。

## 迁移、兼容与回滚

不使用新数据库表或列。`AgentTravelState` 仅在现有 JSON 内新增可选 `rooms`；
`RouteDraft.rooms` 可选且默认空，旧草稿可继续读取。`TurnIntent`、SSE 与工具名
保持兼容，`source` 以 `model/host/fallback` 说明来源；`fallback` 只表示安全失败
提示，不表示规则解析成功。

上线顺序是先部署 parser→boundary→reducer→questions 与工具边界，再把 resolver、
route planner 和 party 续跑切到新入口；旧结构化动作不经过迁移。失败时可由同一次
发布整体回滚到 v1.0；数据无需 downgrade，旧读路径忽略可选 `rooms`，新增状态仍
符合既有 reconcile/expiry 逻辑。W2 再单独切换 preference candidates 和旧偏好
清理，不与 W1 混在同一写链。

## W2：偏好候选与长期记忆决策

W2 将 `preference_candidates` 接入 `MemoryStore.apply_semantic_preferences`。
模型只做语义理解和提案；类别、值形状、规范化、scope、用户归属与 evidence 由宿主
决定。长期白名单仅 `diet/mobility/pace/interest/home/note`。同行人数/成员、房间/
房型、日期、预算等本次行程参数不能写入长期记忆。`src/memory/preferences.py`
以封闭结构拒绝任意字符串、未知 key 和混合对象；旧 `companion` 等类别只会出现在
审计报告中。

只有模型标为明确、候选置信度至少 0.8 且 evidence 完整命中本轮用户原话的陈述可以
直接创建 active；其余有据候选最多创建 proposed。解析失败、边界拒绝、澄清或状态
版本冲突不产生偏好写入。一个事务内按用户加锁，对同轮/跨轮 canonical key +
category + scope 去重；active 冲突沿用 `decide_write` 的确认保护，明确纠正只归档
目标旧行，不能原地覆盖已确认事实。敏感类别仍要求原话引文，抑制/遗忘先于写入。

对话写链不再调用 `rules.explicit_memories`、`extract_after_reply` 或
`memory_propose`，唯一自然语言解析是 semantic resolver：每轮只有这一次语义解析
模型调用。`apply_semantic_preferences` 也不再调用 `classify_relations_with_llm`，
即使 `memory.semantic.llm_relation=true` 或调用方传入 `llm` 也不会发起“第二次”
关系分类请求（不存在 `purpose=memory_relation` 的写链调用）；近邻但规范值不同的
候选按确定性决策表处理——同极性相似度达到 `same` 时问「同一个意思吗」，其余按
`compatible` 新建并保留两条，不静默覆盖已确认 `active`，明确纠正只归档目标旧项。
近似候选留给维护任务（maintenance semantic merge）用关系分类器判断后再询问；
`classify_relations_with_llm` 与旧 2B 直写兼容面（`apply_explicit_detailed`）仅保留给
维护任务、历史评测和兼容测试，不是对话写链来源。

`memory_propose` 从主
Agent schema、工具列表和处理中移除；后台二次抽取为无操作兼容面，消除重复与无证据
噪声。旧 helper 仅保留给隔离兼容测试或 canonical 复用，不是写入来源。

旧真实数据不在发布流程中自动清理。`scripts/audit_memory.py` 默认只读 dry-run，
报告行程参数、未规范化/非法值、重复 proposed 与异常 scope；`--apply` 要求新备份
路径，并在同一锁定事务内先写 0600 备份，只归档确定噪声。有效 explicit/confirmed
active 与不确定项不改写；`--restore` 仅在行仍带本次清理标记时恢复原字段。真实库
清理保留给 owner 明确确认，测试仅用 `tripflow_test`。
