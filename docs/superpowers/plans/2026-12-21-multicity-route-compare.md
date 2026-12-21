# 长假期多城市路线比价：delegate_route_planner

> For: Codex. Author: Claude (plan). Date: 2026-12-21.
> 共 4 部分，每部分单独派发、单独验收，做完不要继续下一部分。派发顺序是 1→4→2→3：第 4 部分提前，是为了尽早拿到真实快照核对火车字段，第 2 部分的「改用火车」要用到它。

## 目标

用户场景：「我有 10 天假期，想去北京 上海 广州玩一下，成都出发，你帮我调研一下」。

比较不同游玩顺序下的机票、酒店价格，给出排序后的路线对比，并带上每个城市的攻略线索。第一步先和用户确认每个城市玩几天（缺什么问什么），再查价。

用户已确认的决定（2026-12-21）：

- 宿主侧确定性委派 `delegate_route_planner`，不做独立插件包。
- 真实使用始终走真实接口；快照和回放只用于开发和测试。
- 航段查不到时路线标「不完整」，并弹卡片让用户选：改用火车 / 补充价格 / 稍后重试 / 放弃。
- v1 边界：最多 3 个目的地；默认回到出发地；「N 天」= N−1 晚、最后一天返程；机票 + 酒店，缺航段时火车兜底；大巴以后加。

## 通用约束

- 只在当前 worktree `/Users/xiaoxin/orca/workspaces/TripFlow/插件工具开发`（分支 `xx-Jiangwen/插件工具开发`，起点 `1f683b2`）工作。不碰主检出和其他 worktree。共享的 stash 栈不要动，不要用裸 `git stash`。
- 不提交、不暂存、不推送。改完留在工作区等复审。之后如果被要求提交，提交信息和 PR 正文不能带任何署名行。
- 不改 `config/models.yaml`、`.env`；不打印密钥。不要启动、停止或重启共享服务（9200 的 ES、8000 的后端、5173 的前端、MySQL、Redis）。
- `data/xhs_travel_dataset` 是指向主检出数据集的软链，测试依赖它（34 城）。不要删、不要改它。它现在是未跟踪状态，第 4 部分补 `.gitignore`。
- 后端测试在 worktree 根目录跑：`/Users/xiaoxin/Developer/TripFlow/.venv/bin/python -m pytest`。
- 涉及 MySQL 的测试只用测试库（先把 `TRIPFLOW_MYSQL_DSN` 设为测试库 DSN），只清自己建的数据。
- 前端：Node 在 `~/.local/node/bin`，先 `export PATH="$HOME/.local/node/bin:$PATH"`，再在 `frontend/` 里跑 `npm test` 和 `npx vue-tsc --noEmit && npx vite build`。
- 本 worktree 没有 `.env`，没有真实模型、没有天翼 Key。所有自动测试用假宿主或回放宿主，不要对真实接口发请求。
- 不要顺手重构无关代码，不改与本次无关的提示词措辞。
- 每条新约束都要有代码校验和测试，不能只写在提示词或工具描述里。失败、缺数据要报出来，不能沉默。

## 现状（已核对）

- 主 Agent 没有插件工具，靠 `delegate_transport` / `delegate_research` / `delegate_trip_planner` 三个委派（`src/agent/subagents.py` 的 `DELEGATE_SPECS`；`src/agent/loop.py` 的 `_execute` 按 `spec.target` 分发）。
- `delegate_trip_planner` 是宿主确定性执行的先例：`_run_trip_planner` 自己跑编排器、产出 `itinerary` 卡片，把 `Artifact` 放进 `outcome.artifact`，设 `outcome.extra["artifact_already_emitted"] = True`，并把 `ev.ARTIFACT` 事件放进嵌套事件列表。
- 缺参暂停：`outcome.extra["need_input"] = {question, options, field}` → `run_tool_calls` 立即结束本轮并发 `need_input` 事件 → `src/agent/router.py` 落库 `pending_need_input`（`slot` = `field`）→ 前端 `DecisionCard`（选项 + 自由输入，默认第一项是推荐）。
- 决策卡片的选项是字符串；`frontend/src/components/chat/MessageList.vue` 的 `needInputOptions` 按第一个全角竖线 `｜`（U+FF5C）把选项拆成标题和说明。用户点选项时提交的是整条选项原文。
- 续答：resolver 的 `_pending_answer`（`src/agent/resolver.py`）只认选项原文和 `_parse_slot` 能解析的内容，认不出就走模型意图并清掉 `pending_need_input`。所以路线草稿不能只存在 `pending_need_input` 里，必须单独落库（第 2 部分）。
- 宿主恢复任务的先例：`AgentRunner.run` 开头若 `context["planner_snapshot"]` 是 dict，就注入一次 `host_planner_…` 工具调用（走 `run_tool_calls`），模型随后看到工具结果并作答。
- 插件调用：`PluginHost.call(name, args, *, mount, artifact_id, user_id, conversation_id, confirmed, refresh)`（`src/plugin_host/runtime.py`）返回 `ToolOutcome`（`status` / `content` / `artifact` / `error_code`）。模型可见的工具名是 `<plugin>__<tool>`（`src/plugin_host/manifest.py` 的 `tool_name()`）。
- 天翼出行（`tianyi-travel`，真实）：`check_flight(ori_cityname, des_cityname, date, orderField, orderType…)`、`check_hotel(cityname, datein, dateout…)`、`check_train(ori_cityname, des_cityname, date, orderField, orderType…)`。行提取已有 `src/agent/tianyi_artifact.py` 的 `tianyi_flight_rows` / `tianyi_hotel_rows`（机票 `airline/depart/arrive/origin/dest/date/duration_min/price_cny/link`；酒店 `name/area/summary/tags/rating/price_cny_per_night/star/image/link`）。火车没有提取器；SKILL.md 只说结果列表在 `data`、有 `trainCode`。
- 演示机酒（`flight-hotel-mock`，演示）：`search_flights(dest, origin, date)`、`search_hotels(city, checkin, checkout)`；数据只有东京和大阪两城。
- 攻略搜索（`guide-search`，真实，挂在 `research`）：`search_guides(city, topic?, top_k?)`，返回 `{markdown, guides, city, snapshot_date, source, …}`；没有笔记时返回空。
- 渲染器白名单 `RENDERERS`（`src/plugin_host/manifest.py`）和前端 `cardKindForRenderer`（`frontend/src/types/chat.ts`）各有一份，要同时加 `route-compare`。
- 城市识别依赖 `SUPPORTED_CITIES`（来自小红书数据集）；`parse_route`（`src/agent/resolver.py`）里裸写的城市只算 `mentioned`，不算目的地。
- 日期解析：`parse_date_value(text, reference)`；天数：`src/agent/travel_state.py` 的 `parse_day_number` / `parse_day_range_from_text`。
- 宿主缓存：`PluginHost.call` 只在工具 `idempotent: true` 且 manifest 里有 `cache.ttlS` 时才缓存；天翼的工具目前没有 `cache`。
- 进度事件：`ev.PROGRESS` 的数据是 `{"call_id", "steps"}`，`steps` 的字段同 `src/progress.py` 的 `StepProgress`（`step/name/desc/status`）。
- 数据库迁移在 `scripts/migrations/`，下一个编号是 `016`。

## 路线与日期约定

- 输入：出发地 O、目的地列表 D（1–3 个）、总天数 N、出发日期 t0、每城天数 a（按 D 的顺序，Σa = N）、是否返回出发地（默认是）、人数（默认 1）。
- 候选路线：D 的全排列（k ≤ 3 时最多 6 条）。用户指定了顺序就只算那一条。
- 第 p 段（第一段 p = 1）出发日期 = t0 + Σ_{i<p} a_i。返程段出发日期 = t0 + N − 1。
- 每城住宿：入住 = 到达日，离店 = 下一段出发日；晚数 = a_i，最后一城在返程时是 a_last − 1 晚（不返程时是 a_last 晚）。晚数为 0 时不查酒店。
- 价格口径：机票取返回列表里经济舱最低价（查询时传 `orderField=amount`），按每人计；酒店参考价取返回列表每晚价的中位数（最多 6 家），按每间每晚计；总价 = 机票合计 × 人数 + 酒店合计 × 房间数（房间数 = ⌈人数 / 2⌉）。
- 所有价格在卡片上标「参考价」并写明抓取时间。

## 第 1 部分：比价核心、委派与攻略线索（后端）

### 1.1 新模块 `src/agent/route_plan.py`（纯函数，不做 I/O）

- `RouteDraft`（pydantic，所有字段可选；归一化写在模型校验器里）：`origin`、`destinations`、`days_total`、`start_date`、`days_per_city`、`order`、`return_to_origin = True`、`travelers = 1`、`leg_overrides`、`pending`、`pending_leg`、`asked_legs`。
  - 城市名去首尾空白、剥「市」后缀；`destinations` 去重并保持出现顺序；与 `origin` 相同的城市从 `destinations` 里去掉并记进 `notes`。
  - `days_per_city` 给了就必须是整数列表、每项 ≥ 1、长度等于 `destinations`。
  - `order` 给了就必须是 `destinations` 的一个排列；不是就丢掉并记一条 note。
  - `days_total` 超过 30、`travelers` 不在 1–9 时由 `next_question` 提问或夹到范围内。
- `next_question(draft, today) -> Question | None`：按下面的顺序返回第一个缺失或不合法的项；都齐了返回 None。`Question` 是 `{kind, question, options}`。

  | kind | 什么时候问 | 问题 | 选项 |
  |---|---|---|---|
  | `origin` | 没有出发地 | 从哪里出发？ | 无 |
  | `destinations` | 没有目的地 | 想去哪些城市？ | 无 |
  | `too_many` | 目的地超过 3 个 | 这次先比较哪 3 个城市？（目前最多比较 3 个） | 无 |
  | `days_total` | 没有总天数 | 一共玩几天？ | 无 |
  | `too_few_days` | 总天数小于目的地数 | 只有 N 天，不够每个城市至少 1 天，要玩几天？ | 无 |
  | `start_date` | 没有出发日期，或早于今天 | 哪天出发？ | 无 |
  | `days_per_city` | 没有每城天数 | 每个城市各玩几天？（共 N 天） | `propose_splits` 的方案，如「北京 3 天 · 上海 3 天 · 广州 4 天」 |
  | `days_mismatch` | 每城天数之和不等于总天数 | 加起来是 X 天，和你说的 N 天不一致，按哪个？ | 「按 N 天｜请重新分配」「按 X 天｜把总天数改成 X 天」 |

  「N 天」按 N−1 晚、最后一天返程理解；问天数时在问题里写明这一点。
- `propose_splits(destinations, days_total) -> list[list[int]]`：最多 3 个方案。第一个是均分、余数给最后一城；第二个余数给第一城；第三个余数从第一城起各加 1。k = 1 时只有 `[N]`。
- `parse_days_per_city(text, destinations) -> list[int] | None`：识别三种写法：城市名后跟数字（「北京3天」「北京 3 天」「北京三天」）；按 `destinations` 顺序的 k 个裸数字（「3 3 4」「3/3/4」「3、3、4」）；与某个 `propose_splits` 方案完全一致。解析不出返回 None。
- `parse_answer(draft, text, today) -> dict | None`：按 `draft.pending` 解析本轮用户文本，解析不出返回 None。各 kind 的解析：城市用 `parse_route` 和 `SUPPORTED_CITIES`；日期用 `parse_date_value`；天数用 `parse_day_range_from_text`；分配用 `parse_days_per_city`；`days_mismatch` 认选项原文或「按 N 天」/「按 X 天」。
- `build_candidates(draft) -> list[RouteCandidate]`：按上面的日期约定生成 `legs`（`key/origin/dest/date/mode`）和 `stays`（`city/checkin/checkout/nights`）。
- `query_plan(candidates) -> QueryPlan`：去重后的查询键。机票键 `(origin, dest, date)`，酒店键 `(city, checkin, checkout)`。同一键只查一次。
- `rank(candidates, results) -> list[RouteCandidate]`：完整路线按总价升序、并列按候选序号；不完整路线排在后面；被放弃的路线不出现。
- `route_digest(draft, routes, guides) -> str`：给模型看的紧凑文本。每条路线一行（顺序、总价、各段最低价、缺失段），每个城市一行攻略线索；整体不超过 1800 字。末尾写明：卡片已展示明细，不要逐条复述；攻略只能引用返回的笔记。

### 1.2 新模块 `src/agent/route_tools.py`

- `resolve_capabilities(entries) -> Capabilities`：从 transport mount 当前用户可用的工具里按能力挑工具。机票 `tianyi_travel__check_flight` 优先于 `flight_hotel_mock__search_flights`；酒店 `tianyi_travel__check_hotel` 优先于 `flight_hotel_mock__search_hotels`；火车只有 `tianyi_travel__check_train`（运行时工具名把连字符换成下划线，见 `tool_name()`）。没有机票工具时返回 `None`，调用方报「没有可用的机票查询插件」，不静默继续。
- 每种工具的参数构造器（天翼和演示的参数名不同）。
- 行归一化：机票、酒店复用 `tianyi_flight_rows` / `tianyi_hotel_rows`；演示插件读 `data.flights` / `data.hotels`；火车新增 `tianyi_train_rows`，字段名不确定时按候选名兜底，取不到价格的行丢掉。火车提取器要用第 4 部分的真实快照核对，兜底逻辑必须容错。
- `classify(outcome, rows) -> "ok" | "empty" | "error" | "timeout" | "auth"`：`OK` 且有行 → `ok`；`OK` / `EMPTY` 但没有行 → `empty`；`ERROR` / `DENIED` / `SKIPPED` → `error`；`TIMEOUT` → `timeout`；`NEEDS_AUTH` → `auth`。空结果和报错绝不能混。

### 1.3 `AgentRunner._run_route_planner`（`src/agent/loop.py`）

- `DELEGATE_SPECS` 加 `route_planner`（工具名 `delegate_route_planner`，参数 `request` + `constraints`）；`available_delegates` 里只有 transport mount 有机票工具时才暴露它；`config/agents.yaml` 加 `route_planner`（`kind: host`，`max_parallel_tool_calls: 4`，`turn_deadline_s: 240`）。
- 执行流程：
  1. 合并约束：模型给的 `constraints` 优先；缺的字段用 `route_intent.parse_request(context["user_text"])` 补；再缺的用 `context["route_draft"]` 补（只在出发地和目的地集合相同时继承，见 2.2）。
  2. 约束校验失败时丢掉出错的字段再校验一次（让 `next_question` 去问用户），仍然失败才返回错误。`next_question` 有结果 → 返回带 `need_input` 的 outcome（`field` 用 `route_<kind>`），本轮暂停，不发任何查询。候选为空时返回明确的错误，不出空卡。
  3. 生成候选和查询计划，经 `self.host.call(..., mount="transport")` 逐键查询：并发上限 4，同键只查一次，不经过 `run_tool_calls`（因此底层查询不出卡、不触发攻略为空的规则）。某次查询返回鉴权失败或 `quota_exceeded` 后，同一插件不再发剩余查询。
  4. 每个目的地城市查一次 `guide_search__search_guides`（`mount="research"`，不带 `topic`）。
  5. 汇总、排序，产出**一张** `route-compare` 卡片。`provenance` 写 `{"plugin": "route_planner", "tool": "compare_routes", "demo": <任一来源是演示插件>, "fallback": false, "sources": [...]}`。
  6. `outcome.content` 用 `route_digest`；`outcome.artifact` 是卡片；`extra["artifact_already_emitted"] = True`；嵌套事件里有 `ev.ARTIFACT` 和若干 `ev.PROGRESS`（步骤：确认行程 / 查询机票 / 查询酒店 / 查询攻略 / 汇总排序，`desc` 写进度如「已查 12/18」）。
  7. 整体超过 240 秒就取消未完成的查询，已有结果照常出卡，未查到的按缺失处理并注明「超时」。
- 第 1 部分不做草稿落库和续答：缺参数时只返回 `need_input`，把合并后的草稿放进 `outcome.extra["route_draft"]` 供第 2 部分使用。

### 1.4 宿主识别 `src/agent/route_intent.py`

- `parse_request(text, today) -> dict | None`：用 `parse_route` 取城市，按在文本里出现的先后排序，去掉出发地；总天数只认不紧跟在城市名后面的「N 天」（如「10天假期」「共10天」「10天时间」），避免把「北京3天」当总天数；出发日期用 `parse_date_value`；每城天数用 `parse_days_per_city`。目的地少于 2 个、或没有总天数时返回 None。
- `AgentRunner.run`（main）开头：命中（必须带出发地，避免「北京和上海玩 3 天够吗」这类问句误触发）且 transport mount 有机票工具时，注入一次 `delegate_route_planner` 宿主调用（和 `host_planner_` 同样的做法，`constraints` 用解析结果），模型随后根据工具结果作答。未命中时模型仍可自己调用该委派。

### 1.5 测试

- `tests/test_route_plan.py`：日期约定（3 城 10 天 3/3/4：四段日期 10-01 / 10-04 / 10-07 / 10-10，9 晚，最后一城 3 晚）；候选数（3 城 6 条、指定顺序 1 条）；去重后查询键数量（18 机票 + 11 酒店）；`next_question` 的顺序和每种问题；`propose_splits`；`parse_days_per_city` 三种写法和失败情形；排序（完整在前、不完整在后、缺失不算 0）。
- `tests/test_route_delegate.py`：假宿主给定确定性价格 → 卡片结构、总价、只出一张卡、底层查询不出 `artifact` 事件、并发不超过 4；某一航段返回空 / 报错 / 超时 / 鉴权失败时的分类和卡片标注；演示插件时 `demo: true`；整体超时；没有机票工具时报错。
- `tests/test_route_intent.py`：命中与不命中的句子（「北京和上海哪个好玩」不命中；「北京3天上海2天」不当总天数；「10天假期想去北京上海广州，成都出发」命中并解析出 3 城、10 天、成都）。

### 1.6 验收

- 3 城 10 天 3/3/4：6 条路线、18 + 11 次查询、一张 `route-compare` 卡片，总价最低的排第一，每城有攻略线索或「暂无采集攻略」。
- 缺天数时本轮以 `need_input` 结束，选项是具体分配方案。
- 没有任何路径把缺失或失败的航段算成 0 元，或把报错显示成「没有航班」。
- 后端全量测试通过；既有测试的失败集合与改动前一致。

## 第 2 部分：路线草稿、续答与缺航段卡片（后端）

### 2.1 草稿落库

- `scripts/migrations/016_route_draft.sql`：`ALTER TABLE conversations ADD COLUMN route_draft JSON NULL`。
- `MySQLConversationStore` 加 `get_route_draft` / `set_route_draft` / `clear_route_draft`（按 `user_id` + `conversation_id` 归属，跨用户读不到）；`tests/agent_fakes.py` 的 `MemoryStore` 同步。
- `router.py` 把草稿和保存回调放进 `run_context`（`route_draft`、`save_route_draft`）；关闭决策卡片的接口在清 `pending_need_input` 的同时清草稿。

### 2.2 续答状态机（`AgentRunner.run` 开头，main）

- 草稿由 `context["route_draft"]` 传入，由 `context["save_route_draft"]`（异步回调，参数是草稿 dict 或 `None`）保存；回调不存在时跳过保存。
- `run` 开头（main）：草稿有 `pending` 时，用 `parse_answer` 解析本轮用户文本：
  - 解析得出 → 合并进草稿，注入一次 `delegate_route_planner` 宿主调用（`constraints` 用合并后的草稿），由 `_run_route_planner` 继续：还缺别的就问下一个；齐了就跑。
  - 解析不出（用户换了话题）→ `save_route_draft(None)`，按正常流程走。
- 草稿没有 `pending`（上一次已出结果）时不做续答；只有当模型再次调用委派、且出发地和目的地集合与草稿相同时，才继承草稿里模型没给的字段（第 1 部分已实现这段继承）。
- `_run_route_planner` 在三种时候保存草稿：返回问题前（`pending` 设为对应 kind 或 `leg`）；出卡后还有要问的（`pending` 设为 `leg`，`pending_leg` 是航段 key）；出卡且没有要问的（`pending` 清空，保留最近一次请求供追问继承）。
- resolver（`src/agent/resolver.py`）：`pending_need_input.slot` 以 `route_` 开头时，本轮意图只标成 `answer_pending`（`rewritten` 用原文，`slot_answers` 留空），不调用 `apply_topic_state`、不改话题、不建新话题。现有逻辑会把「北京 3 天 · 上海 3 天 · 广州 4 天」当成 `days=3` 写进当前行程，必须避免。
- 每次回答后只重查受影响的键：本轮结果表直接复用；跨轮靠宿主缓存（第 4 部分已开 5 分钟）；「稍后重试」只对要重查的键传 `refresh=True`（给 `_RouteQuerySpec` 加 `refresh` 字段，`_call_route_query` 按键传，不要用整轮的 `context["refresh"]`）。
- 草稿在以下情况清除：用户换了话题；卡片被关闭；新的请求替换它。

### 2.3 缺航段卡片

- 先把能查的查完再问。对比卡上不完整路线标「不完整」并排在后面。
- 航段覆盖（`leg_overrides`，键是航段 key，值是 `{"mode": "train" | "user" | "skip", "price_cny": 800}`）在计价前生效：`skip` → 含该航段的路线整条放弃；`train` → 该航段用火车查询结果；`user` → 用给的价格，`source: "user"`，`message: "用户提供，非实时"`。覆盖只存在草稿里，不进任何缓存。
- 火车查询：`_perform_route_query` 加 `kind == "train"`（`train_args` + `tianyi_train_rows`，取最低价那趟）。只在航段缺失或用户选了「改用火车」时查。
- 任一航段鉴权失败：不弹选项，提示更新天翼出行的 Key，本轮不再调用（第 1 部分已短路）。
- 缺失航段 1–3 个：逐个问，选项随原因走（第一项是推荐）。价格不在选项里：用户直接在卡片输入框里填数字。

  | 原因 | 问题 | 选项（`标签｜说明`） |
  |---|---|---|
  | `empty` | 10月4日 北京→上海 没查到航班。要改用火车、放弃，还是直接输入这一段的价格？ | 「改用火车｜¥553 · 2 小时」「放弃含这一段的路线｜共有 2 条」 |
  | `error` / `timeout` | 10月4日 北京→上海 查询失败（超时）。要稍后重试、改用火车、放弃，还是直接输入这一段的价格？ | 「稍后重试｜只重查这一段」「改用火车｜…」「放弃含这一段的路线｜…」 |

  火车也查不到时，「改用火车」的说明写「暂未查到火车」；没有火车工具时不出现这个选项。
- 缺失航段超过 3 个：只问一次，「有 M 个航段没查到（原因：…），要怎么处理？」，选项「全部改用火车｜逐段查火车」「稍后重试｜只重查缺失的航段」「先看已有结果｜不再询问」。「先看已有结果」清掉 `pending`，保留草稿，不再提问。
- 同一个草稿最多逐个问 3 个航段（`asked_legs`），之后不再逐个问，只在卡片上列出缺失航段。
- `parse_answer` 的 `leg`：选项按标签匹配（文本里含「改用火车」「稍后重试」「放弃」「全部改用火车」「先看已有结果」）；自由输入里的正数（1–50000）当用户估价；「重试」「再查一次」「再查」当重试；其他文本解析不出。
- 酒店缺失（`stays[].status` 不是 `ok`）不做逐个提问：对比卡上列出缺失的城市和原因，问一次「有 K 个城市的酒店没查到」，选项「稍后重试｜只重查缺失的酒店」「先看已有结果｜不再询问」。酒店和航段同时缺失时先问航段。
- 每次回答后用已有数据重算总价并重新出卡。被放弃的路线不再出现。

### 2.4 测试

- `tests/test_route_resume.py`（API 级，`MemoryStore` + `ScriptedLLM`）：缺天数 → 卡片 → 回答 → 出对比卡；缺日期 → 回答 → 再缺天数 → 回答 → 出卡；回答「3 3 4」这种 resolver 认不出的文本也能续上；换话题会清草稿；关闭卡片会清草稿；跨用户的草稿读不到。
- 缺航段各路径：改用火车（重算总价）、补充价格（标「用户提供」且不进缓存）、稍后重试（只重查那一段且 `refresh=True`）、放弃（路线被排除）；超过 3 个缺失航段只问一次；同一草稿最多逐个问 3 个航段。每次都断言重新出了卡。
- 鉴权失败时不弹选项、不再调用。
- MySQL 可用时跑一遍落库版本（迁移、草稿列读写）。

### 2.5 验收

- 从「我有 10 天假期，想去北京上海广州玩一下，成都出发」到出对比卡，中间最多问两次（日期、天数），每次都是带具体选项的卡片。
- 缺航段时对比卡和提问卡片同时可见；各选项行为正确。
- 后端全量测试通过；既有测试的失败集合与改动前一致。

## 第 3 部分：路线对比卡（前端）

### 3.1 改法

- `frontend/src/types/chat.ts`：`cardKindForRenderer` 加 `route-compare` → `'route'`。
- 新增 `frontend/src/components/cards/RouteCompareCard.vue`，在 `ArtifactCard.vue` 里按 `kind === 'route'` 渲染；演示数据沿用 `ArtifactCard` 的演示横幅。
- 卡片内容（数据契约见附录 A）：
  - 顶部：路线摘要（成都 → 北京 → 上海 → 广州 → 成都）、日期区间、人数、参考总价。
  - 路线列表：每条一行摘要（顺序、总价、「不完整」标记），可展开看各航段（日期、航司或车次、起降时间与地点、时长、价格、预订链接）和各城住宿（入住/离店、晚数、参考价、前 3 家酒店及链接）。
  - 用户提供或火车兜底的航段有明确标记；缺失航段显示原因（没查到 / 查询失败 / 超时）。
  - 攻略线索：每个城市的笔记标题、作者、链接；没有笔记时写「暂无采集攻略」。
  - 底部固定说明：价格为参考价、实时变动、以预订链接页为准；抓取时间。
- 不在本部分做「选这条」按钮和保存到工作区。

### 3.2 测试

- `frontend/src/components/routeCompareCard.test.ts`：完整路线、含缺失航段、含用户提供价格、演示数据四种数据都能渲染；链接可点击且带 `rel="noopener noreferrer"`；字段缺失时不崩溃。

### 3.3 验收

- `npm test`、`vue-tsc --noEmit`、`vite build` 通过。
- 5174 端口的临时页面里卡片渲染正常（不要动 5173）。

## 第 4 部分：录制/回放、运行时缓存与真实数据核对

### 4.1 改法

- **录制**（生产代码，只写不读）：`PluginHost.call` 返回前，若设置了环境变量 `TRIPFLOW_CAPTURE_DIR` 且插件是 `tianyi-travel`，把 `{tool, args, status, error_code, content, artifact, duration_ms, captured_at}` 追加到该目录下的 `capture.jsonl`。不记录请求头、凭据、`user_id`。未设置环境变量时不做任何事。
- **回放**（只在 `tests/`）：`tests/route_replay.py` 的 `ReplayHost` 按 `(tool, canonical args)` 返回录制的 `ToolOutcome`；没有录到的键抛异常（测试因此失败），绝不返回空。
- **捕获脚本** `scripts/capture_route.py`：参数 `--origin --destinations --days --start-date --split [--user-email]`，用第 1 部分的 `build_candidates` / `query_plan` 生成查询，经真实 `PluginHost` 调用并录制。复用 `src/agent/router.py` 里构造 `PluginHost` 和凭据存储的方式，不要另写一套凭据读取；不打印任何密钥。
- **运行时缓存**：天翼的 `check_flight` / `check_hotel` / `check_train` 在 `ai.TripFlow/plugin.json` 里加 `"cache": {"ttlS": 300}`（它们已是 `idempotent: true`）。真实使用仍是实时查询；缓存只在 5 分钟内复用，并带「N 分钟前取得」的标注；「稍后重试」用 `refresh=True` 绕过。
- `.gitignore`：加一行不带斜杠的 `data/xhs_travel_dataset`（现有规则带斜杠，不匹配软链），加 `data/tianyi_capture/`。
- `scripts/link_dataset.sh`：worktree 里没有 `data/xhs_travel_dataset` 时建软链指向主检出（路径可用环境变量覆盖），已存在则跳过。
- 明确不做：生产代码里没有任何读取快照或录制文件返回给用户的路径。

### 4.2 需要用户做的一步（Codex 不做）

真实录制要用用户的账号和天翼 Key（存在 MySQL 的插件凭据里），worktree 没有 `.env`。用户在本 worktree 配好 `.env` 后运行捕获脚本（命令写进交付说明），得到 `data/tianyi_capture/capture.jsonl`。

### 4.3 测试与验收

- 录制：设 `TRIPFLOW_CAPTURE_DIR` 时写文件，内容不含凭据；不设时不写。
- 回放：用录制文件跑第 1 部分的关键用例（第 2 部分完成后再补它的用例）；未录制的键使测试失败。
- 用真实快照核对三个行提取器（尤其火车），字段对不上就修提取器，再跑一轮。

## 附录 A：`route-compare` 卡片数据契约

```json
{
  "request": {
    "origin": "成都",
    "destinations": ["北京", "上海", "广州"],
    "days_total": 10,
    "start_date": "2026-10-01",
    "end_date": "2026-10-10",
    "nights": 9,
    "days_per_city": {"北京": 3, "上海": 3, "广州": 4},
    "return_to_origin": true,
    "travelers": 1,
    "rooms": 1
  },
  "routes": [
    {
      "index": 0,
      "rank": 1,
      "complete": true,
      "order": ["北京", "上海", "广州"],
      "flight_cny": 2500,
      "hotel_cny": 1620,
      "total_cny": 4120,
      "partial_cny": 4120,
      "legs": [
        {
          "key": "成都-北京-2026-10-01",
          "date": "2026-10-01",
          "origin": "成都",
          "dest": "北京",
          "mode": "flight",
          "status": "ok",
          "price_cny": 760,
          "carrier": "中国国航 CA1234",
          "dep_time": "08:00",
          "arr_time": "10:50",
          "dep_place": "双流T2",
          "arr_place": "首都T3",
          "duration_min": 170,
          "url": "https://…",
          "source": "tianyi-travel",
          "demo": false,
          "cached": false,
          "message": ""
        }
      ],
      "stays": [
        {
          "city": "北京",
          "checkin": "2026-10-01",
          "checkout": "2026-10-04",
          "nights": 3,
          "status": "ok",
          "price_cny_per_night": 540,
          "total_cny": 1620,
          "hotels": [
            {"name": "…", "price_cny_per_night": 520, "rating": 4.7, "star": 4, "area": "…", "url": "https://…"}
          ],
          "source": "tianyi-travel",
          "demo": false,
          "cached": false,
          "message": ""
        }
      ],
      "missing": []
    }
  ],
  "guides": [
    {
      "city": "北京",
      "status": "ok",
      "snapshot_date": "2026-11-01",
      "notes": [
        {"title": "…", "author": "…", "url": "https://…", "likes": 123, "excerpt": "…"}
      ]
    }
  ],
  "stats": {
    "flight_queries": 18, "hotel_queries": 11, "train_queries": 0,
    "failed": 0, "dropped_routes": 0, "elapsed_ms": 41234
  },
  "generated_at": "2026-12-21T15:30:00+08:00",
  "notes": ["价格为参考价，实时变动，以预订链接页为准。", "酒店参考价取返回列表每晚价的中位数。"]
}
```

- `legs[].mode`：`flight` | `train` | `user` | `missing`。`legs[].status`：`ok` | `empty` | `error` | `timeout` | `auth`。非 `ok` 时 `message` 写给用户看的原因。
- 用户估价的航段：`mode: "user"`、`source: "user"`、`message: "用户提供，非实时"`。火车航段：`mode: "train"`、`carrier` 是车次、`dep_place` / `arr_place` 是车站。
- `stays[].status`：`ok` | `empty` | `error` | `timeout` | `skipped`（0 晚）。
- `guides[].status`：`ok` | `empty` | `error` | `unavailable`。
- 不完整路线：`complete: false`，`total_cny: null`，`partial_cny` 是已知部分之和，`missing` 列出缺失航段的 `key`；酒店缺失只体现在 `stays[].status` 和 `message` 里。
- 被放弃的路线不出现在 `routes` 里，数量记在 `stats.dropped_routes`。

## 附录 B：这一版不做

- 4 个及以上目的地；把天数分配也纳入搜索；同一航段机票与火车比价；大巴；逐日行程；把路线保存到工作区；用记忆做个性化。
