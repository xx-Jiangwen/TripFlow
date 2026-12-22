# 多城路线交互与图文行程增强方案（人数房型可调 / 一键选方案 / 行程图文描述）

日期：2026-12-22
工作树：`/Users/xiaoxin/orca/workspaces/TripFlow/插件工具开发`（分支 `xx-Jiangwen/插件工具开发`）
前置：当前工作树已有未提交的「多城行程合并」实现（见 `docs/superpowers/plans/2026-12-22-multicity-itinerary-merge.md`）。本方案在它之上继续做，不要回退、覆盖或重写已有实现。

## 背景（已核实的现状）

1. **默认 1 人 / 1 间房**：`src/agent/route_plan.py` 的 `RouteDraft.travelers` 默认 `1`，`rooms = ceil(travelers / 2)`（`build_candidates` 内），`next_question()` 与主 Agent 提示词都不问人数，卡片上的「1 人 · 1 间房」是静默默认值。用户要求：**保留默认值，但在卡片上提供可修改按钮**（例如默认 1 人 1 间大床房，可改为 2 人 1 间双床房）。
2. **只能手动输入「就选某方案」**：`RouteCompareCard.vue` 每条路线只有展开/收起，没有选择按钮；用户需在输入框打字让主 Agent 调 `delegate_trip_planner`，模型还可能把约束抄错。
3. **真实会话暴露的日期草稿不一致**：会话 `44db001a-2489-4991-a7ed-fe5bfba6af2d` 中用户把 9 天改成 10 天（`days_mismatch` 选择「按 10 天」），路线卡按 `start + days_total - 1` 显示 12-23 至 2027-01-01，但存进 `conversations.route_draft` 的 `end_date` 仍是 `2026-12-31`；下一轮主 Agent 抄成 `days_total=10, start_date=2026-12-23, end_date=2026-12-31`（9 天），约束自相矛盾。`src/agent/route_plan.py` 的 `request_payload` 用公式算卡片 `end_date`，但没有同步回草稿。这是必须一起修的根因。
4. **行程只是计划表**：`PlanItem` 只有 `type/name/time/duration/cost/lat/lng/source`，没有描述/图片字段；`src/agents/plan_agent.py` 的 SYSTEM_PROMPT JSON Schema 也没有描述字段；前端 `TripDetailPanel.vue` 只渲染时间+名称+类型标签。本地小红书快照已有配图（已确认：北京 34 张、上海 58 张、广州 50 张，`.webp`，按 `province/city/images/note_id/` 存放），目前未被使用。
5. **当前 8000/5173 服务运行的是主检出旧代码**（`/Users/xiaoxin/Developer/TripFlow`），所以之前会话仍看到单城卡。本方案不负责重启/合并服务，只在工作树实现与测试。

## 总则与硬约束（沿用上一份）

- 只在当前工作树修改；不碰主检出 `/Users/xiaoxin/Developer/TripFlow` 与其他 worktree；不提交、不暂存、不推送；若之后要求提交，提交信息不得带任何署名行。
- 不改 `config/models.yaml`、`.env`；不打印密钥；不启动/停止/重启 8000/5173/MySQL/Redis/ES 等共享服务。
- `data/xhs_travel_dataset` 是指向主检出数据集的软链，只读，不删改；图片接口只读、白名单路径、防目录穿越。
- 后端测试：在工作树根目录运行 `/Users/xiaoxin/Developer/TripFlow/.venv/bin/python -m pytest`；涉及 MySQL 的只用测试库，只清自建数据。**全量 pytest 不要与其他会话并发运行**（共享 `tripflow_test` 库，并发会互相清表导致假失败；运行全量前先 `ps aux | grep pytest` 确认没有其他 pytest）。新增功能测试优先用假 LLM/脚本化 LLM/临时目录，不依赖真实模型、真实网络、天翼 Key。
- 前端：`cd frontend && export PATH="$HOME/.local/node/bin:$PATH"`，运行 `npm test`、`npx vue-tsc --noEmit`、`npx vite build`。临时前端验证只用 5174 并关闭。
- 每条硬约束要有代码校验与测试，不能只写提示词；失败要显式报出（明确错误码/错误文案），不静默降级或编造数据。

---

## 一、人数与房型：默认值 + 可编辑按钮（含路线草稿日期一致化）

### 1.1 数据契约

`src/agent/route_plan.py`

- 新增房型字面量：`RoomType = Literal["大床房", "双床房"]`（放在模块级，Pydantic 可复用）。
- `RouteDraft` 新增字段 `room_type: RoomType = "大床房"`；`travelers` 仍默认 `1`，`rooms = ceil(travelers / 2)`（1–2 人 1 间，3–4 人 2 间，依次类推）。`RouteDraft` 校验非法 `room_type`（Pydantic Literal 会报 ValidationError，保留现有行为）。
- `RouteCandidate` 新增 `room_type: RoomType = "大床房"`；`build_candidates` 构造时传入 `room_type=draft.room_type`。
- 路线卡 artifact 的 `data.request` 增加 `"room_type": draft.room_type`（现有 `travelers`、`rooms` 已存在）。注意 `route_payload` 仍排除 `travelers/rooms/return_to_origin` 等字段，可保持排除列表语义，不必把 room_type 塞进每条 route。
- 现有酒店查询接口（mock/tianyi）没有房型参数，**不要伪造房型报价**：房型只用于记录、展示、后续行程提示；人数变化影响机票（每人价 × 人数）与房间数（每间每晚价 × 房间数），房型不改变当前参考价。

### 1.2 路线草稿日期一致化（修真实会话 bug）

`src/agent/route_plan.py`、`src/agent/loop.py`

- 抽出唯一公式函数（名字可自定，例如 `draft_end_date(start, days_total, return_to_origin) -> date`）：
  `start + timedelta(days=max(0, days_total - (1 if return_to_origin else 0)))`（与现在 `request_payload` 里算 `end_date` 的公式一致）。
- `request_payload` 改用该函数（行为不变）。
- 在 `_merge_route_answer` 合并回答后（`src/agent/loop.py`），以及 `parse_answer`/`check_date_answer` 能改变 `days_total`/`start_date`/`return_to_origin` 的路径上，让草稿的 `end_date` 始终等于该函数结果（当 `start_date` 与 `days_total` 都有值时）。彻底杜绝「用户选 10 天但草稿 end_date 仍是 12-31」。
- 如果已有 `RouteDraft` 模型验证器适合做归一化（例如 `@model_validator(mode="after")`），优先集中在那里，但不要破坏现有 `date_range` / `start_date` / `end_date` 问题流程与测试（`check_date_answer` 会同时给出 start/end/days_total）。必须保证：
  - 真实会话路径：草稿 `start_date=2026-12-23, end_date=2026-12-31, days_total=9, days_per_city=[3,2,5], return_to_origin=true` → 回答 `days_mismatch`「按 10 天」→ 草稿 `days_total=10, end_date=2027-01-01`；持久化的 `route_draft` 与 artifact `request.end_date` 都是 `2027-01-01`。
  - 现有 date_range 测试全部保持通过；不允许把用户显式填写的合法日期改错。
- 相关测试：`tests/test_route_plan.py`（或现有 route 测试文件）新增上述真实会话回归用例；如 `tests/test_agent_host.py` 有草稿持久化断言一并补。

### 1.3 后端编辑动作：`party`（结构化、非 LLM 回合）

`src/agent/router.py`、`src/agent/store.py`、`src/agent/route_plan.py`

- `AgentChatRequest`（`model_config = ConfigDict(extra="forbid")`）新增：
  ```python
  class PartyEditAction(BaseModel):
      model_config = ConfigDict(extra="forbid")
      artifact_id: str = Field(min_length=1, max_length=128)
      travelers: int = Field(ge=1, le=9)
      room_type: Literal["大床房", "双床房"]
  ```
  字段 `party: PartyEditAction | None = None`；必须加入 `_exactly_one` 校验（`message / confirm / lock / resume / route_choice / party` 恰有其一；`party` 与 `route_choice` 见第二、三节）；`party` 必须提供 `session_id`；非法 `travelers`/`room_type` 由 Pydantic 返回 422，不产生副作用。`request_kind` 记为 `"party"`。
- 新增纯函数（`route_plan.py`，便于测试与复用）计算「按人数/房型重算路线卡」：
  输入 artifact `data`（route-compare）+ `travelers` + `room_type`；输出新的 `data`（深拷贝，不改入参）。规则必须与现有 `_apply_price_result`/`rank` 口径一致：
  - 更新 `request.travelers`、`request.rooms = math.ceil(travelers / 2)`、`request.room_type`。
  - 每条 route：从 `legs` 的 `status == "ok"` 的 `price_cny` 求和得 `flight_total`（注意缺价/失败 leg 按现有逻辑计入 missing/failed）；从 `stays` 中 `nights > 0` 且 `status == "ok"` 的 `price_cny_per_night * nights` 求和得 `hotel_total`；`partial_cny = _money(flight_total * travelers + hotel_total * rooms)`；若路线原本/重算后完整（所有 leg 与 stay 都 ok 且价格存在）则 `flight_cny = _money(flight_total * travelers)`、`hotel_cny = _money(hotel_total * rooms)`、`total_cny = partial_cny`；否则 `flight_cny = hotel_cny = total_cny = None`（保留原 missing 字段）。`complete` 按上述条件判定（不要放大小题：原 route 的 `complete` 只可能因 ok 状态重算一致）。
  - 重排 `rank`：与现有 `rank()` 排序一致（完整优先，`total_cny` 升序，再按 `index` 升序），更新每条 `rank`，route 列表按新排名排序；`stats`/`guides`/`notes`/`generated_at` 等保持（可保留 `generated_at` 或更新为当前时间，二选一并测试）。若某 route 无 `legs/stays` 可算，保留原值不崩。
  - 写测试：2 人时机票 ×2、房间 `ceil(2/2)=1` 酒店 ×1；3 人时酒店 ×2；房型改变不影响价格；不完整路线保持不完整且 `partial_cny` 正确；入参不被修改；排名随总价重新排序。
- Router 新增 `req.party is not None` 分支（参考现有 `req.lock` 分支的 SSE/落库结构，但不调 LLM）：
  1. 取 artifact：使用 session 归属校验（`store.get_artifact_for_conversation(principal, session_id, artifact_id)` 或等价接口），必须属于该用户该会话且 `renderer == "route-compare"`；否则返回明确错误 envelope（例如 `ArtifactNotFound` / 404，或 409 明确 code；不要静默成功），HTML 不写库。
  2. 计算新 data；写回 artifacts 表原记录（**同一个 artifact id**，新增/复用 store 方法更新 `data`，校验 user_id + conversation_id，注意 fence/事务；不能插入新 id、不能产生重复卡片）。如果 `conversations.route_draft` 存在，读取并更新 `travelers`、`room_type`（保持其它字段与一致化后的日期），通过 `store.set_route_draft` 保存；读取失败/草稿不存在时仅更新卡片，不报错。
  3. 新建 turn：`store.begin_turn(principal, session_id, f"改为 {travelers} 人 · {rooms} 间{room_type}")`；通过 `finish` 持久化一条助手消息（例如 `已更新为 {travelers} 人 · {rooms} 间{room_type}，参考价已重新计算。`）；SSE 依次发 `SESSION`（新 session_id/turn 信息，沿用现有事件格式与 helper）、`ARTIFACT`（更新后的完整 artifact，id 不变，字段与 artifact 事件格式一致）、`TEXT_DELTA`（同助手消息，agent="host"）、`DONE`（`{"reason": "completed"}`）；trace/recorder 正常结束，取消处理可参考 lock 分支。前端 reducer 已按 artifact.id 原位替换（`frontend/src/stores/chat.ts` `case 'artifact'`），不要新增重复卡片。
- 测试：router/API 层用 fake store/runner（参考现有 lock/confirm 测试模式）覆盖：成功更新 artifact 原 id 数据与 route_draft（若存在）；SSE 事件序列与消息；artifact 不属于该会话/用户、renderer 不对、artifact 不存在 → 明确错误且不改库；非法 travelers/room_type → 422；跨会话访问拒绝。

### 1.4 前端

`frontend/src/components/cards/RouteCompareCard.vue`

- `RequestView` 增加 `roomType`；解析 `request.room_type || '大床房'`。
- 摘要区 meta 显示 `{{ travelers }} 人`、`{{ rooms }} 间{{ roomType }}`（旧数据无 room_type 时显示「大床房」，无 travelers/rooms 时维持不显示）。在 meta 旁放一个「修改」按钮（type="button"，`aria-label="修改人数和房型"`，点击不触发展开其它区域）。
- 点击「修改」在卡片内展开内联编辑区（不新建全局弹窗）：人数 1–9 的减/加步进器（或 select，必须可键盘/点击操作，显示当前值）；房型分段按钮「大床房」「双床房」（aria-pressed）；小字提示「房型仅用于记录和后续行程，当前酒店参考价不区分房型」（诚实说明）；「取消」「应用」按钮；「应用」在值未变化或人数非法时禁用。点「应用」触发事件 `party-edit`，payload `{ travelers, room_type }`（组件不直接发请求）。
- `ArtifactCard.vue`：`<RouteCompareCard :data="artifact.data || {}" @party-edit="emit('party', { artifact_id: artifact.id, ...$event })" />`（事件名自定但要一致）。
- 事件冒泡：依次在每个中间组件声明并转发（不要漏掉侧栏与聊天两处）：`ArtifactCard` → `components/chat/ToolNode.vue` / `ToolSteps.vue` / `MessageList.vue` → `App.vue`；`components/panels/ArtifactPanel.vue` → `App.vue`（参考现有 `lock`/`map`/`refresh` 的逐层写法）。
- `App.vue`：新增 `editRouteParty(value)`：若 `chatState.value.busy` 直接忽略（或沿用现有提示方式）；否则 `await settleRun(await executeTurn({ party: value }, { localUser: `改为 ${value.travelers} 人 · ${Math.ceil(value.travelers / 2)} 间${value.room_type}` }))`——`localUser` 文案必须与后端持久化的用户消息一致，避免刷新后重复/不一致。检查 `executeTurn`/`runStream` 对 ``localUser`` 与后端 SSE `SESSION` 的处理，确保不出现重复用户气泡；实现后跑现有相关前端测试。
- 测试（`routeCompareCard.test.ts` 等）：默认显示 `1 人 · 1 间大床房`；点修改打开编辑区、取消关闭且不 emit；改为 2 人 + 双床房后应用 emit 正确 payload；步进器边界 1–9；无变化时应用禁用；旧数据缺 room_type 默认大床房；现有 `1 间房` 断言同步更新。添加事件冒泡/App 处理测试（至少覆盖 RouteCompareCard emit 与 ArtifactCard 包装出 artifact_id；App 层如难以单测，用现有测试模式补最小覆盖）。同步更新受影响的既有测试夹具（fixture request 可加 `room_type`）。

---

## 二、路线卡「用这个方案做行程」按钮

### 2.1 推荐链路（结论与理由）

**采用「前端结构化选择 → 后端构造确定性约束 → 主 Agent 同一回合内由宿主合成一次 `delegate_trip_planner` 调用 → 子 planner 生成 → 主 Agent 给用户收尾」**。不采用「按钮直接绕过主 Agent 调子 Agent」：

- 主 Agent 仍是会话与最终答复的负责人（能看到工具结果摘要、生成自然的收尾回答、处理失败/超时并向用户如实说明）。
- 子 Agent 的入参不经过主 LLM 复述，而是后端从路线卡 artifact 精确取出，避免真实会话中 `end_date` 抄错、按城拆三次的问题。
- 复用已有'宿主注入调用'机制：`src/agent/loop.py` 的 `_route_resume_call` / `prefetch_call` 已经在主 Agent LLM 之前直接注入一次 delegate 调用；本功能新增同类的 `route_choice_call` 预取调用即可，无需另起一套绕过主 Agent 的运行路径。

### 2.2 前端按钮与事件

`RouteCompareCard.vue`

- 每条路线（`article.route-item`）增加按钮「用这个方案做行程」（type="button"，`@click.stop` 防止触发 `toggleRoute`；`aria-label="用这个方案做行程：广州 → 上海 → 北京"`；可放在线路摘要下方或展开区顶部，保证折叠/展开状态都可见或至少每条方案都能选；不完整路线也允许选择但按钮旁保留「不完整」标记）。
- 点击 emit `choose-route`，payload `{ route_index, order }`（route_index 就是 `payload.routes` 中的下标，`order` 为该路线城市顺序数组）。
- `ArtifactCard.vue` 中转：`{ artifact_id: artifact.id, route_index, order }`，向上通过 ToolNode/ToolSteps/MessageList/ArtifactPanel 冒泡到 `App.vue`。
- `App.vue`：`chooseRoute(value)`：`chatState.value.busy` 时忽略（不排入或沿用现有冲突提示均可，但不能并发发第二次）；构造 `localUser = `选择方案：${value.order.join('→')}，生成逐日行程``；`await settleRun(await executeTurn({ route_choice: { artifact_id: value.artifact_id, route_index: value.route_index } }, { localUser }))`。SSE 收到 itinerary artifact 时现有逻辑自动打开详情面板（确认仍生效）。
- 测试：每条路线渲染一个选择按钮；点击不会展开/收起路线；emit payload 的 route_index/order 正确；ArtifactCard 添加 artifact_id；中间组件转发；App 层调用参数正确（busy 时不发请求）。

### 2.3 后端 `route_choice` 动作

`src/agent/router.py`、`src/agent/loop.py`

- `AgentChatRequest` 新增：
  ```python
  class RouteChoiceAction(BaseModel):
      model_config = ConfigDict(extra="forbid")
      artifact_id: str = Field(min_length=1, max_length=128)
      route_index: int = Field(ge=0, le=20)
  ```
  字段 `route_choice: RouteChoiceAction | None = None`，加入 `_exactly_one` 校验（`message / confirm / lock / resume / party / route_choice` 恰有其一）；要求 `session_id`；`request_kind="route_choice"`。
- Router 分支（不是纯 assistant 文本，走完整主 Agent 回合；不要像 lock 那样跳过 LLM）：
  1. 归属校验 artifact（同 1.3），要求 `renderer == "route-compare"`，否则明确错误 envelope（不要开始 turn/调 planner）。
  2. 从 artifact `data` 解析：
     - `request`：`origin`、`destinations`、`days_total`、`start_date`、`days_per_city`（对象：城市→天数；若是旧数据为列表，可按 `destinations` 与列表配成映射，长度不等则报错）、`preferences`、`travelers`、`return_to_origin`、`room_type`。
     - 取 `routes[route_index]`，校验存在且 `order` 非空、是 `destinations` 的排列（不重复、不缺失）。
  3. 构造精确多城约束（**核心**）：
     ```python
     start = date.fromisoformat(request["start_date"])
     total = int(request["days_total"])
     end = (start + timedelta(days=total - 1)).isoformat()  # itinerary 覆盖 total 天（含首尾）
     constraints = {
       "origin": request["origin"],
       "destinations": list(request["destinations"]),
       "order": list(route["order"]),
       "start_date": request["start_date"],
       "end_date": end,
       "days_total": total,
       "days_per_city": dict(..., 城市->正整数),
       "preferences": request.get("preferences"),
       "travelers": int(request.get("travelers") or 1),
       "return_to_origin": bool(request.get("return_to_origin", True)),
     }
     ```
     以 `resolve_plan(constraints, None, today)`（`src/agent/route_itinerary.py`）预校验；失败时返回明确错误（例如 code `route_choice_invalid`，HTTP 409/422，按现有 TripError 风格），**不要开始 turn、不要调 planner、不要发 artifact**。注意 `end` 用 `start + total - 1`（真实会话 artifact：start=2026-12-23, total=10 → 2027-01-01，不能直接照抄可能不一致的旧 request.end_date；若 request 里的 `days_per_city` 是 `{广州:5,上海:2,北京:3}`，则 `resolve_plan` 校验 sum=10 与日期一致）。
  4. 会话状态：构造用户消息 `选择方案：{order 用 → 连接}，生成逐日行程`；`store.begin_turn(principal, session_id, message)`；读取现有 `route_draft`（若存在）：用 `RouteDraft` 校验后设置 `order=route.order`，清空 `pending/pending_leg/pending_legs/pending_hotel_keys`，并按 1.2 一致化 `end_date`（最好同时同步 travelers 等与卡一致），保存 `store.set_route_draft`；若草稿不存在可不新建（但若无草稿且后续需要，可由 artifact 构造临时草稿；本轮约束不依赖它）。若该草稿校验失败，明确清理/忽略并继续（不要静默带入坏草稿）。
  5. 构造宿主预取工具调用并注入上下文：
     ```python
     route_choice_call = {
       "id": f"host_route_choice_{uuid.uuid4().hex[:12]}",
       "name": "delegate_trip_planner",
       "arguments": json.dumps({
         "request": f"按已确认路线生成逐日行程：{ '→'.join(order) }，{start} 至 {end}，共 {total} 天（每城天数 {...}），{travelers} 人。",
         "constraints": constraints,
       }, ensure_ascii=False),
     }
     ```
     在现有正常 message 回合调用 `runner.run(...)` 时把 `route_choice_call` 放进 context（同时 `user_text=message`；若现有上下文还带 `route_draft`、`save_route_draft` 回调等继续带上）。正常落库/SSE 流式链路与外层 `finish` 保持不变。
  6. `src/agent/loop.py` 的 `AgentRunner.run()`：在 main agent 选择 `prefetch_call` 的位置（现有优先级：`_route_resume_call` → `planner_snapshot` → `_route_prefetch_call`），最优先检查 `context.get("route_choice_call")`：若是合法 dict 且 `name == "delegate_trip_planner"`，直接作为 `prefetch_call` 在 LLM 步骤前执行一次 `run_tool_calls([prefetch_call])`；若是坏结构，忽略或显式失败（按现有风格），不要崩溃。此时不要触发 `_route_resume_call` 或 `_route_prefetch_call`（避免二次调用/错误解析）。之后主 LLM 收到工具结果摘要（`_itinerary_digest`，已含城市/日期）并生成收尾回复；artifact 事件与详情面板效果与正常多城规划一致；多城分支的 `route_itinerary_cities` 在本轮开始时已清空。
  7. 测试（必须有）：
     - **真实会话回归夹具**：用 `44db001a` 形态的 route-compare artifact（request: origin 成都, destinations [北京,上海,广州], days_per_city {北京:3,上海:2,广州:5}, days_total 10, start 2026-12-23, end 2026-12-31（旧/不一致也可）, travelers 1, room_type 大床房; routes[0].order [广州,上海,北京]）执行 `route_choice`：构造的 constraints 必须是 `end_date=2027-01-01`、`days_per_city={广州:5,上海:2,北京:3}`（按选中的 route order 与 request 映射）、`start_date=2026-12-23`、`days_total=10`；经 fake planner 生成**唯一**一份 10 天合并 itinerary artifact（标题 `广州→上海→北京 · 10 天行程`），工具只调用一次 `delegate_trip_planner`（3 个城市并行，但主 Agent 仅一次委托），主 Agent 能看到摘要并输出收尾文本；持久化的 user 消息为「选择方案：广州→上海→北京，生成逐日行程」且不重复；route_draft.order 更新为 [广州,上海,北京] 且 pending 清空（若原草稿存在）。
     - 错误矩阵：artifact 不属于该会话/用户、renderer 不是 route-compare、route_index 越界、route.order 不是 destinations 的排列、days_per_city 缺失或与线路不匹配、start_date 早于 today、days_total 与日期非法 → 明确错误，无 turn、planner 调用次数为 0、无 artifact。
     - 结合 party 编辑：先用 `party` 把卡片改为 2 人/双床房，再对同一 artifact 发 `route_choice`，生成的 constraints travelers=2（room_type 如需可传但不影响 resolve_plan/plan 结果）。
     - 主 Agent 行为：预取调用返回 ERROR/TIMEOUT 时正常工具错误进入主 LLM，不生成编造行程；用户没有打字也能触发（无 message 字段）。
     - `_exactly_one` 规则：`route_choice` 不能与 message/lock/party/confirm/resume 同时出现；`route_choice` 必须带 session_id。

---

## 三、行程图文描述与本地面试配图

### 3.1 数据模型与规划提示词

`src/models.py`

- 新增：
  ```python
  class PlanImage(BaseModel):
      url: str
      alt: str = ""
      source: str = ""      # 例如：小红书《笔记标题》（作者）
      source_url: str = ""  # 原文链接
  ```
- `PlanItem` 新增（全部有默认值，旧数据/旧测试兼容）：
  `description: Optional[str] = None`
  `images: list[PlanImage] = Field(default_factory=list)`（如 models.py 未导入 Field 则用现有风格导入）
- 检查 `DayPlan`/`Itinerary` 无额外 strict schema 阻断；`model_dump()` 自然带出字段。不要移除/改名现有字段。

`src/agents/plan_agent.py`

- SYSTEM_PROMPT 的 JSON Schema `items` 增加：
  `"description": "1–2 句中文看点/玩法/实用贴士，基于攻略知识与景点信息，不得编造价格/开放时间/预约规则；没有信息时写简短稳妥描述"`；
  `"images": []` 不需要让模型生成（宿主配图；Schema 里可不出现，模型不要输出图片 URL）。
- 规则追加（只改必要行，保留机酒边界/来源等原有规则）：每个 `poi` 与 `meal` 条目必须填写 `description`（1–2 句，具体、有信息量、来源可核实，不编造）；`transport` 可省略或一句话；不得输出任何图片 URL/来源链接字段（配图由宿主确定性地从本地攻略快照附加）。
- 不要新增会让旧夹具大面积失败的强制校验（description 缺失不阻塞行程生成）；测试需断言 SYSTEM_PROMPT 包含 `description` 要求与不得编造/不得输出图片 URL 的措辞，并验证带 description 的 planner 输出可解析为 Itinerary。

### 3.2 宿主确定性配图（本地小红书快照，不调 LLM、不联网）

新增模块 `src/agent/guide_images.py`（纯函数/可单测）

- 数据源：`data/xhs_travel_dataset`（通过 `src.knowledge.paths.xhs_dir()` / `xhs_available()`；也允许测试传入 root 覆盖）。实际布局为 `<省>/<城市>/images/<note_id>/*.webp` 与 `<省>/<城市>/<城市>.md`，同时可能有 `posts.csv`（`src.knowledge.xhs_parser.load_xhs_docs()` 可读取元信息，如存在）。**不要修改/移动/写入数据集**；只读取图片与元信息。
- 提供：
  - `city_image_pool(city: str, *, root: Path | None = None, limit: int = 12) -> list[GuideAsset]`：
    - 城市名归一化（去首尾空白与末尾「市」；如「广州市」→「广州」）；在数据集中找到对应城市目录（遍历省目录下的 `<city>` 目录，匹配目录名或 `<city>.md`；找不到返回空列表，不报错）。
    - 每个笔记目录 `images/<note_id>/` 下取支持的后缀（`.webp/.jpg/.jpeg/.png`，按文件名排序），得到图片相对数据集根的路径；尽力从 `load_xhs_docs`/posts.csv 或 `<city>.md` 匹配笔记标题、作者、原文 URL（匹配不到时 source 用「小红书/城市」、source_url 空，不编造作者/标题）。可优先 likes 高的笔记或按标题/正文与条目名匹配（见 enrich）。
    - 确定性排序（避免不同运行结果漂移）；最多返回 limit 张。
  - `enrich_itinerary_guides(itinerary: Itinerary, *, city_fallback: str | None = None, root: Path | None = None) -> Itinerary`（可原地 enrich 新生成的 itinerary 或深拷贝；确保 artifact data 里生效）：
    - 按 `day.city`（多城合并后逐天有 city；单城无 city 时用 `city_fallback`，例如 `_run_trip_planner` 的 constraints city/dest；都没有则跳过该天）。
    - 对每天每个 type 为 `poi`/`meal` 的条目（`transport` 默认不配图；`stay` 若有也可不加），按池分配**最多 2 张**图片；若条目名在池对应笔记的标题/正文中出现（不区分大小写、核心词≥2字），优先匹配该笔记的图片；否则按池顺序循环取用；同一个池尽量不重复用图（池用完可停止或循环，二选一并测试）；每个城市总上限可设为 16 张，防止 artifact 过大。
    - 每个 `PlanImage.url` 设为相对 API 地址：`/api/knowledge/xhs-image?path=<urlencoded 相对数据集根的路径>`；`alt` 含条目名与笔记标题；`source` 形如 `小红书《标题》（作者）`（无标题时 `小红书/城市`）；`source_url` 为原文链接（若有，必须 http/https）。
    - 若没有数据集/城市无图：`images` 保持空列表，不报错、不编造图片。
  - 在 `src/agent/loop.py` 两个 itinerary artifact 构建点（单城 `_run_trip_planner` 约 2225 行与多城 `_run_route_itinerary` 约 2464 行）在 `model_dump()` 前调用 enrich（单城传 city_fallback=constraints 的 city/dest 或 context 已知城市；多城用 day.city；若已带 images 不重复覆盖）；修改的是 artifact 的 data，不要把图片写进 DB 新表；`total_cost`/`status`/天数字段不变。单城旧测试（无图/无 description）须继续通过；如 fake planner 返回的 items 无 description，images 仍应按城市附加（只要数据集有该城市图），或按测试可控制 root；为测试稳定性建议 enrich 支持注入 root 或在测试中用临时数据集/ monkeypatch `xhs_dir`，不要让单测依赖主检出大数据。
- 图片读取端点（`src/api.py` 或现有 knowledge/auth 路由挂载处，需要登录态 cookie）：
  - `GET /api/knowledge/xhs-image?path=<relative>`：依赖 `get_principal`（与其它 /api 一致，浏览器 `<img>` 同源请求会带 httpOnly cookie；如项目实际代理/鉴权不同，确保前端可加载且未登录不能读）。
  - 安全校验：只接受相对路径字符串；`(xhs_dir() / rel).resolve()` 必须位于 `xhs_dir().resolve()` 内（防 `..`/符号链接逃逸）；后缀白名单 `{.webp,.jpg,.jpeg,.png}`；必须是普通文件；不存在返回 404，非法路径/后缀返回 400/403；不要列出目录、不要允许任意文件读取。返回 `FileResponse`，正确 media_type（`image/webp` 等），可加 `Cache-Control: private, max-age=86400`。
  - 测试（临时目录 + 依赖覆盖/认证 fixture）：合法图片能取到且 content-type 正确；未登录拒绝；`../`、绝对路径、越界软链、非白名单后缀、目录、不存在文件全部拒绝/404。
- 测试 guide_images：临时目录构造 `<省>/<城市>/images/<note_id>/01.webp` 等：城市归一化、确定性顺序、poti/meal 每项最多 2 图、池不足时停止/循环符合断言、无图城市返回空不报错、source/alt/source_url 正确、匹配条目名优先、入参/数据集不被修改。集成测试：单城与多城 artifact 的 days[].items[].images 带正确 URL/来源，且标题/天数/费用等其它字段不变。

### 3.3 前端图文展示

`frontend/src/components/panels/TripDetailPanel.vue`

- 扩展本地类型：`ItineraryItem` 增加 `description?: string`、`images?: Array<{ url: string; alt?: string; source?: string; source_url?: string }>`；解析时只接受对象/字符串字段，过滤空值，保持防御式写法（参考现有 record/string 处理）。
- 行程列表每个地点条目在现有时间/名称/类型行下方渲染：
  - 有 `description` → 一段说明文字（`.stop-desc`，次要文本色、行高舒适、保留换行/截断合理）。
  - 有 `images` → 图片条（最多展示 2 张，圆角缩略图，`width/height` 固定比例避免布局抖动，`loading="lazy"`，`:src="image.url"`，`:alt="image.alt || name"`）；图片加载失败时隐藏该图（例如维护 error set / `@error` 移除，不显示破图图标；加测试如果实现）；每张/每组下方显示来源署名（如「配图来源：小红书《标题》（作者）」，若有 `source_url` 用 `safeHref` 校验后 `target="_blank" rel="noopener noreferrer"` 外链；`url` 是本应用相对 API 路径直接用）。
  - 保持现有选中日/城市分段/地图 stops 行为不变（地图仍用原 dayStops 读取，忽略 images/description；酒店标签不改）。
- 样式参考用户给出的图文攻略：图片圆角、与文字留白清晰、层级分明、移动端自适应；不引入新的图片弹窗/lightbox（本轮不做）。
- `frontend/src/components/cards/ItineraryCard.vue`：聊天卡片在展开/折叠的条目行下若存在 `description`，显示一行紧凑描述（`.item-desc`，无图）；旧数据不显示，不影响已有测试。
- 测试：`tripDetailPanel.test.ts` 新增 fixture：带 description、1–2 张 images、source/source_url 的条目 → 文本/图片 src/alt/署名/外链正确；超过 2 张时只展示 2 张；缺字段/坏 URL 时不崩、不显示破图（若实现 error 处理）；旧单城 fixture 输出不变；多城 fixture 仍正常切换城市/日期/地图；`itineraryCard.test.ts` 断言 description 显示与旧数据兼容；如用到 `safeHref`，验证 javascript: 等非法外链被移除。

---

## 四、验收（交给实现者自测 + 本会话将独立复跑）

必须新增/更新并跑通以下测试（文件名按现有项目习惯放；下面列行为验收）：

后端：
1. 人数房型/日期：
   - 真实会话回归：9→10 天草稿答案合并后 `end_date=2027-01-01`（草稿、artifact request 一致）；旧 date_range/start/end 测试不回归。
   - `RouteDraft` room_type 默认/非法校验；`request_payload` 带 `room_type`、`rooms=ceil(travelers/2)`。
   - reprice 纯函数：1→2/3 人、房型不影响价、不完整路线、重排名、入参不变。
   - `party` 动作：成功更新 artifact 同 id + route_draft + SSE/消息；非法 artifact/归属/renderer/参数错误明确返回且无副作用。
2. 选方案：
   - `route_choice` 真实 artifact 夹具：constraints 精确（order/days_per_city/end_date 推导/travelers）、只调一次 delegate、只出一张 10 天合并卡、主 Agent 收尾、user 消息与 route_draft 更新、不重复落库。
   - 错误矩阵（归属/renderer/index/order 非法/days_per_city/过去日期）、party 后再选方案 traveler 生效、`_exactly_one` 校验。
3. 图文：
   - `plan_agent` prompt 包含 description 要求与禁止图片 URL/编造；示例带 description 输出可解析。
   - `guide_images` 纯函数与 enrichment（单城/多城 artifact、临时数据集、无图回退、来源字段）；
   - 图片 endpoint 鉴权/合法读取/路径穿越/后缀/缺失。
4. 既有测试：全部跑过，尤其 `tests/test_route_itinerary.py`、route/agent/router/plan 相关测试不回归。

前端：
- `npm test` 全绿（含新增 routeCompareCard 交互、事件链路、detailPanel 图文、itineraryCard description、旧测试更新），`npx vue-tsc --noEmit`、`npx vite build` 通过。

## 五、交付

完成后在工作树中报告：
1. 改动/新增文件清单（按后端/前端/测试分组，标出未跟踪新文件）。
2. 运行过的测试命令与结果（后端建议先跑新增/相关测试，再在确认无其他 pytest 进程时跑一次全量；如遇共享测试库并发失败要说明并单独复跑证据）。前端三个命令结果。
3. 与方案不一致/未完成/需要决策之处，逐条列出；不要声称未验证的事情通过。
4. 不提交、不暂存、不推送、不重启服务。保持已有未提交多城实现完整。
