# 多城行程合并：宿主生成一份跨城市逐日行程，面板按城市分段

> For: 执行 Agent（MiniMax Code）. Author: MiniMax Code（方案）. Date: 2026-12-22.
> 一个方案，后端与前端一起做。做完不提交，留在工作区等验收。

## 背景

用户实测「成都出发，10 天，北京 + 上海 + 广州」路线比价后，对 Agent 说「可以」生成逐日行程。结果右侧「行程」面板只显示《北京五日·古都漫步与烟火食记》，没有广州和上海。

查了主检出库里的真实会话（conversation `1c2ff320-7a96-4d5e-8daf-e65923ec811c`，turn 9）与代码，原因有三层：

1. 主 Agent 调了 **3 次** `delegate_trip_planner`：第 1 次其实已经带上了完整的整条路线约束（`order`、`days_per_city` 对象、起止日期、出发地、偏好），但它仍先后按城市又调了上海、北京两次，产生 3 个独立 `itinerary` 卡片（《广州3日…》《上海2日…》《北京五日…》）。
2. 后端 `delegate_trip_planner` 只支持单目的地：`Itinerary`/`DayPlan` 没有城市字段，`_run_trip_planner` 每次跑一城、产出一张卡。
3. 前端右侧面板一次只展示一个 `detailArtifact`；同一轮里最后一个 `artifact` 事件（北京）覆盖前两个（`frontend/src/App.vue` 约 498 行）。标题栏「展开」取最近一张行程卡，也是北京。广州、上海卡还在对话里，能点各自的预览按钮打开，但面板里没有切换入口。

用户已拍板**方案 A**：宿主确定性生成**一份**多城行程，前端面板加城市分段与跨全行程日期条。不要只做前端聚合。

## 目标行为（用户视角）

- 路线比价确认后，用户同意生成逐日行程，最终只有 **1 张行程卡片**、**1 个 `itinerary` artifact**，标题含路线（如 `广州→上海→北京 · 10 天行程`）。
- 卡片里是连续的第 1–10 天：每天带 `city` 与 `date`（`2026-12-22` … `2026-12-31`），天数按已确认路线顺序与每城天数接起来：广州 12-22~12-24、上海 12-25~12-26、北京 12-27~12-31。
- 右侧行程面板顶部出现城市分段（`广州 3 天`、`上海 2 天`、`北京 5 天`）；下面是跨全行程的 10 天日期条（`第 N 天` + `MM-DD`）。点城市跳到该城第一天；点任意一天，城市分段选中项自动跟随到当天所在城市。
- 「地图」标签沿用同一条城市分段 + 日期条与同一个选中天：地图始终画选中天的坐标点；点某城跳到该城第一天，地图随之切到该城。
- 旧的单城市行程卡片（天里没有 `city`）界面保持现状，不显示城市分段。

## 通用约束

- 只在当前 worktree `/Users/xiaoxin/orca/workspaces/TripFlow/插件工具开发`（分支 `xx-Jiangwen/插件工具开发`，起点 `0411487`，已快进到主检出本地 main）工作。不碰主检出 `/Users/xiaoxin/Developer/TripFlow` 和其他 worktree，不碰共享 stash 栈，不用裸 `git stash`。
- 不提交、不暂存、不推送。改完留在工作区等复审；之后若被要求提交，提交信息不得带任何署名行。
- 不改 `config/models.yaml`、`.env`，不打印密钥。不启动、停止或重启 8000/5173/MySQL/Redis/ES 等共享服务；验证需要起前端时用 5174 并用完关闭。
- `data/xhs_travel_dataset` 是指向主检出数据集的软链，测试依赖它，不要删改。
- 后端测试在 worktree 根目录跑：`/Users/xiaoxin/Developer/TripFlow/.venv/bin/python -m pytest`。涉及 MySQL 的测试只用测试库（先设测试库 DSN），只清自己建的数据。
- 前端：`export PATH="$HOME/.local/node/bin:$PATH"`，在 `frontend/` 里跑 `npm test`、`npx vue-tsc --noEmit`、`npx vite build`，三者都必须通过。
- 本 worktree 没有 `.env`/真实模型/天翼 Key；所有自动测试用假宿主和脚本化 LLM，不要发真实网络请求。
- 不要顺手重构无关代码，不改与本次无关的提示词措辞。
- 每条硬约束都要有代码校验与测试，不能只写在提示词或工具描述里。失败、缺失要显式报出，不能沉默或编造。

## 现状（已核对，行号基于 `0411487`）

- 主 Agent 只能看到 `DELEGATE_SPECS`：`src/agent/subagents.py` 的 `trip_planner`（`delegate_trip_planner`，`request` + `constraints`）。`AgentRunner._execute`（`src/agent/loop.py` 约 3431 行）按 `spec.target == "trip_planner"` 调到 `_run_trip_planner`（约 1987 行）。
- `_run_trip_planner`：取 `constraints`，处理 `planner_snapshot` 续答，用 `orchestrator_factory` 或 `Orchestrator(disable_thinking=cfg.disable_thinking)` 建编排器，`with use_model_purpose("planner"): asyncio.create_task(orch.run(...))` 跑 `orch.run(request, accumulated_params=constraints, previous_itinerary=..., user_id=..., session_id=..., request_id=rid, travel_state=..., skip_transport=True, thread_id=thread_id)`，轮询 `get_progress(rid)` 发 `ev.PROGRESS`，到期取消并返回 `TIMEOUT`；成功时用 `Itinerary.model_dump()` 建 `Artifact(renderer="itinerary")`，设 `outcome.extra["artifact_already_emitted"] = True`，发一个 `ev.ARTIFACT`，内容追加 `_itinerary_digest(itinerary)`（约 623 行）。
- `cfg = AgentConfig.load("trip_planner")`；`AgentConfig` 可读 `route_plugin_parallel` 等，不需要新增配置项。
- `src/models.py`：`PlanItem`（类型/名称/时间/坐标/来源）、`DayPlan`（`day_index, theme, date, cost_estimate, items`）、`Itinerary`（`title, total_cost_estimate, days, status`）。
- `src/agent/route_plan.py` 的 `RouteDraft`：`origin, destinations, days_total, start_date, end_date, preferences, days_per_city(list，与 destinations 对齐), order, return_to_origin, travelers, pending, ...`。日期语义：`days_total = (end_date - start_date).days + 1`（含首尾），例如 12-22 至 12-31 = 10 天；只回答出发日期时 `end_date` 可以为 None。路线比价完成时宿主把草稿落库（`_save_route_draft`），下一轮 `src/agent/router.py` 约 1366 行把它放进 `context["route_draft"]`。草稿里的 `days_per_city` 是按 `destinations` 顺序的列表，**不是**按 `order` 顺序。
- 主 Agent 提示词 `BASE_PROMPT`（`src/agent/loop.py` 约 217 行）：「逐日行程交给 `delegate_trip_planner`」。
- 右侧面板：`frontend/src/App.vue` 约 498-501 行收到 `artifact` SSE 就把 `detailArtifact` 换成新卡；`detailArtifact.renderer === 'itinerary'` 时渲染 `TripDetailPanel`（`frontend/src/components/panels/TripDetailPanel.vue`）。面板已支持 `expanded`、三个标签「行程/地图/酒店」、标题、横向天数 chips（`第 N 天`）、逐日列表（`day-badge`、主题、条目时间/类型/备注）、`TripMap`、酒店列表。它只读单张 `artifact.data.days`，类型里没有 `city`。
- 聊天里的行程卡：`frontend/src/components/cards/ItineraryCard.vue`，默认显示前 3 天，header 是 `第 N 天` + `day.date` + `day.theme`。
- `frontend/src/utils/mapRoute.ts` 已有 `dayStops(days, dayIndex)`、`conversationHotels(feed)` 等纯函数。
- 现有测试：`frontend/src/components/tripDetailPanel.test.ts`（无 `city` 的单城夹具）、`frontend/src/utils/mapRoute.test.ts`、`tests/test_step2_agent.py`（Planner 假实现、`delegate_trip_planner` 单城）、`tests/test_route_resume.py` / `tests/test_route_delegate.py`（路线提问与比价）。

## 数据契约

1. `src/models.py` 的 `DayPlan` 增加可选字段：
   `city: Optional[str] = None`（默认 None，旧卡片与单城行程不受影响）。`date` 继续用 `YYYY-MM-DD` 字符串。
2. 多城合并后的 `Itinerary` 仍是现有结构，不新增必填字段：
   - `title`：`f"{'→'.join(order)} · {total_days} 天行程"`（例：`广州→上海→北京 · 10 天行程`）。
   - `days`：按路线顺序把每城每一天拼起来，`day_index` 全局重编为 1..N；每天 `city` = 所属城市，`date` = `start_date + (全局日序-1) 天` 的 ISO 日期（宿主覆盖模型给的值）；其余 `theme/cost_estimate/items` 保留该城 planner 的结果。
   - `total_cost_estimate` = 各城 `total_cost_estimate` 之和。
   - `status`：任一所城为 `partial` 则 `partial`，否则 `ok`。
3. Artifact：`renderer="itinerary"`，`title=itinerary.title`，`data=itinerary.model_dump()`，`provenance={"plugin": "trip_planner", "tool": "route_plan", "demo": False, "fallback": False}`。

## 一、后端：`delegate_trip_planner` 的多城模式（宿主执行）

### 1.1 触发识别（代码判定，不靠提示词）

在 `_run_trip_planner` 里，先处理完 `constraints` 与 `planner_snapshot` 取值后判断是否多城请求。**满足任一条件**即进多城模式：

- `constraints` 是对象，且 `order` 或 `route_order` 是非空数组、城市数 ≥ 2；
- `destinations` 是数组且城市数 ≥ 2；
- `days_per_city` 是对象且键数 ≥ 2。

**实例（真实会话里模型给出的三种调用形态，都必须进多城模式）：**

```json
// 第 1 次（完整）
{"origin":"成都","destinations":["广州","上海","北京"],"order":["广州","上海","北京"],
 "start_date":"2026-12-22","end_date":"2026-12-31","days_total":10,
 "days_per_city":{"广州":3,"上海":2,"北京":5},
 "preferences":"走走吃吃","travelers":1,"return_to_origin":true}
// 第 2、3 次（按城市，但带了 route_order）
{"city":"上海","start_date":"2026-12-25","end_date":"2026-12-26","days":2,
 "route_order":["广州","上海","北京"],...}
{"city":"北京","start_date":"2026-12-27","end_date":"2026-12-31","days":5,
 "route_order":["广州","上海","北京"],...}
```

没有上述多城键时，保持现有单城 `_run_trip_planner` 路径完全不变。

### 1.2 新纯逻辑模块 `src/agent/route_itinerary.py`

把约束解析、日期切分、合并校验做成不依赖 LLM/网络的纯函数/数据类，便于单测；`loop.py` 只负责并发调度与事件。

- `@dataclass(frozen=True) CitySegment`：`city: str`、`days: int`、`start_date: date`、`end_date: date`、`start_index: int`（0 起）、`end_index: int`（含）。
- `@dataclass(frozen=True) RouteItineraryPlan`：`origin: str | None`、`order: list[str]`、`days_per_city: dict[str, int]`、`start_date: date`、`end_date: date`、`total_days: int`、`preferences: str | None`、`travelers: int`、`return_to_origin: bool`，以及 `segments() -> list[CitySegment]`。
- `is_multi_city_request(constraints: Any) -> bool`：按 1.1 判定。
- `resolve_plan(constraints: Any, route_draft: Any, today: date) -> tuple[RouteItineraryPlan | None, list[str]]`：
  - `constraints` 不是对象 → 错误「多城行程的 constraints 必须是对象」。
  - **取城市顺序**：`order` 优先，否则 `route_order`；去首尾空白、去「市」后缀、保留顺序去重。缺失 → 错误。必须是 2–3 个不同城市（与路线比价 v1 上限一致），超出报明确错误。
  - **取每城天数**：模型参数 `days_per_city` 只接受「城市→正整数」对象（布尔、字符串、0、负数都算错，报「每城天数必须是正整数」）。缺失时从已确认 `route_draft` 的 `destinations + days_per_city` 列表转成映射。
  - **取日期/总天数**：模型参数与 `route_draft` 的 `start_date`、`end_date`、`days_total` 合并（见 1.3 交叉校验）。`days_total` 可由 `start_date`/`end_date` 推出；`end_date` 也可由 `start_date + days_total - 1` 推出。最终校验：`sum(days_per_city.values()) == total_days`、`end_date == start_date + (total_days - 1)`、`1 <= total_days <= 30`、`start_date >= today`（早于今天报「出发日期不能早于今天」）。
  - 每城天数键集合必须与 `order` 完全一致（缺失/多出城市都报出）。
  - `preferences` 取字符串或 None（去首尾空白）；`origin` 取字符串或 None（去「市」）；`travelers` 默认 1，必须 1–9 整数；`return_to_origin` 默认 True，必须布尔。
  - 所有问题一次性收集进 `errors` 返回；有错返回 `(None, errors)`，不要静默丢约束。
- `city_request(plan, segment) -> str`（给单城 planner 的自洽中文请求）：包含城市、本城天数、本城起止日期、它是整趟行程的第 N–M 天、出发地、人数、偏好。不要写入航班/酒店/城际交通价格（沿用「机酒保持未知」的 planner 边界）。示例：
  `为「广州」安排 3 天逐日行程（本趟共 10 天，第 1–3 天，2026-12-22 至 2026-12-24）。出发地：成都；同行：1 人；偏好：走走吃吃。`
- `city_params(plan, segment) -> dict`（作为 `orch.run` 的 `accumulated_params`）：`{"dest": city, "days": n, "start_date": seg_start.isoformat(), "interests": [preferences] if preferences else []}`，有 `origin` 时带 `"origin"`。**必须用 `dest` 而不是只写 `city`**，因为下游 `ParsedConstraint` 读的是 `dest`。
- `merge_itineraries(plan, results: dict[str, Itinerary]) -> tuple[Itinerary | None, list[str]]`：
  - 对每个城市校验：结果存在、`status != "error"`、`len(days) == plan.days_per_city[city]`。任一不满足记入错误（写明城市与实际/预期天数等），返回 `(None, errors)`。
  - 通过后按 `plan.order` 拼 `days`：深拷贝各城 day，写 `day_index=i+1`、`city=city`、`date=(start_date + timedelta(days=i)).isoformat()`；`title/total_cost_estimate/status` 按「数据契约」。不修改传入对象。

### 1.3 与已确认路线草稿的交叉校验

`context["route_draft"]` 若存在（dict，可能是路线比价完成后落库的草稿）：

- 用 `RouteDraft.model_validate` 校验，失败当作无草稿（不要因坏草稿崩掉，记录错误也行，返回明确错误更稳：草稿结构非法报错）。
- 草稿 `destinations` 非空时：`order` 必须是它的一个排列（未知/缺失城市报错，复用「已忽略无效顺序」的警告**不适用于这里**，必须是硬错误）。
- 草稿有成套 `destinations + days_per_city` 时：模型给的 `days_per_city`（若给）逐城必须与草稿映射一致，不一致报错列出城市与两边数值；模型没给就用草稿。
- 草稿 `start_date/end_date/days_total` 非空时：模型给了不同值就报错（不要悄悄选一边）；模型没给就用草稿。
- 草稿没有的字段（如只答了「10 天假期」+ 出发日期时 `end_date` 为 None）按 1.2 的公式补全。

草稿不存在时允许独立调用（模型必须给齐 `order`、`days_per_city`、日期信息），同样按 1.2 校验。

### 1.4 `_run_trip_planner` 里的多城执行 `_run_route_itinerary`

- **入口**：`_run_trip_planner` 在 `resume_snapshot` 约束合并之后，若 `is_multi_city_request(constraints)` 就转 `_run_route_itinerary(spec, args, constraints, context, parent_call_id, deadline=deadline)`（方法可独立，测试直接驱动 `runner.run` 或 `_run_trip_planner` 均可）。
- **约束解析**：`resolve_plan(constraints, context.get("route_draft"), _route_today(context))`。有错 → 返回 `failure(ToolStatus.ERROR, "多城行程约束有问题：" + "；".join(errors), code="bad_constraints")`，不产生 artifact，不调 planner。不要用 NEED_INPUT（正常流程的参数来自路线草稿，缺参是调用错误）。
- **按城市并行调现有 planner**：
  - 对 `plan.segments()` 的每个城市：用与单城路径同样的方式创建**独立**编排器实例（`orchestrator_factory(disable_thinking=cfg.disable_thinking)` 或 `Orchestrator(disable_thinking=cfg.disable_thinking)`；可抽公共 helper 复用），每个城市独立 `rid = f"planner_{uuid.uuid4().hex[:12]}"`、独立 `thread_id = f"{base_thread}_{index}"`。
  - 调用 `orch.run(city_request(plan, seg), accumulated_params=city_params(plan, seg), previous_itinerary=None, user_id=context.get("user_id"), session_id=context.get("conversation_id"), request_id=rid, travel_state=None, skip_transport=True, thread_id=...)`；在协程内部 `with use_model_purpose("planner"):` 再执行，确保每个任务都带 planner 用途上下文。
  - 每城创建独立 `asyncio.Task` 同时运行（最多 3 个），不要串行。
- **进度事件**：仿 `_run_route_planner` 的 steps 结构，一城一步：
  `{"step": i, "name": city, "desc": f"正在生成{city}行程", "status": "pending|active|done"}`；任务启动时 active、完成时 done（失败也标 done，desc 可写「{city}生成失败」），每次变化发 `(ev.PROGRESS, {"call_id": parent_call_id, "steps": ...})`，同内容不重复发。
- **超时/取消**：共用本轮 `deadline`。轮询等待（如 `asyncio.wait(tasks, timeout=min(0.05, remaining), return_when=FIRST_COMPLETED)`）；剩余时间 ≤ 0 时取消全部任务、`await asyncio.gather(..., return_exceptions=True)`、清理各 `rid` 的 progress，返回 `failure(ToolStatus.TIMEOUT, "多城行程生成超过本轮剩余时间，已取消", code="turn_timeout")`，不产生 artifact。无论成功失败都要 `cleanup_progress(rid_i)`。
- **逐城结果检查**：任务抛异常 → 记为「{city}：行程生成失败」；`result.param_result` 存在且 `complete is False` → 「{city}：{reply 或 行程参数不完整}」；`result.itinerary` 为 None 或 `status == "error"` → 「{city}：{首条 errors 或 行程生成失败}」；其余交给 `merge_itineraries` 校验天数。
- **失败策略（显式、全有或全无）**：任一城市失败或天数不对 → 返回 `failure(ToolStatus.ERROR, "多城行程生成失败：" + "；".join(错误列表), code="route_itinerary_failed")`，**不发** `ev.ARTIFACT`，不静默漏城，也不要用空日程凑数。日志记录各城失败类型。
- **成功输出**：
  - 一个 `Artifact`（renderer `itinerary`，title/data/provenance 按「数据契约」），`SubAgentReport(status="PARTIAL" if merged.status=="partial" else "OK", summary=f"已生成{plan.total_days}天多城行程（{'→'.join(plan.order)}）", artifacts=[artifact_id])`。
  - `out = self._delegate_outcome(report)`；`out.artifact = artifact`；`out.extra["artifact_already_emitted"] = True`；`out.duration_ms = ...`；`out.content = f"{out.content}\n\n{_itinerary_digest(merged)}"`（digest 已显示日期；可顺带在 city_request/digest 中保证模型能看到每天城市：digest 里 day 行可加城市前缀，但不改单城输出格式的话至少多城要带城市，二选一，测试可断言城市出现）。
  - 只发 **一个** `(ev.ARTIFACT, {**artifact.to_event(), "call_id": parent_call_id, "parent_call_id": parent_call_id})`。
  - 不写 `planner_snapshot`/checkpoint 相关上下文，不设置 `context["planner_snapshot"]`。
- **本轮重复调用拦截**：`_TurnCallState` 增加 `route_itinerary_cities: list[str] = field(default_factory=list)`（在 `run()` 主 Agent 开头与其它 call_state 一起清空）。多城成功后写入 `plan.order`。同一轮里再次调用 `delegate_trip_planner` 且（是多城请求，或单城 `city/dest` 在这种已生成城市里，或请求文字包含其中城市）时，直接返回 `ToolOutcome(ToolStatus.SKIPPED, "[SKIPPED] 本轮已生成完整的多城行程卡片，不要按城市重复生成；直接使用已展示的行程。", extra={"summary": "本轮已生成多城行程，跳过重复的城市行程"})`，不调 planner、不发 artifact。用户不同城市的独立请求（不在列表里）仍走原单城路径。

### 1.5 工具描述与主 Agent 提示词

- `src/agent/subagents.py` 的 `trip_planner` 描述改成包含多城约束键与一次传入的要求（≤1024 字符），例如：
  `根据已确认的目的地或路线、天数、偏好生成逐日行程。多城市路线时只调用一次并一次传入整条路线：constraints 至少传 order（按游玩顺序的城市列表）；还可传 days_per_city（城市→天数对象）、start_date、end_date、days_total、preferences、origin、travelers、return_to_origin；缺的会从已确认的路线草稿补齐并由宿主校验，宿主会按城市生成并合并成一份多城行程。不要按城市分多次调用。单城市仍传 city/dest、days、start_date 等。`
- `src/agent/loop.py` 的 `BASE_PROMPT`（约 217 行）在该条后补一句：多城市已确认路线后要生成逐日行程时，只调用一次 `delegate_trip_planner` 并传入整条路线（`order`、`days_per_city`、起止日期等），不要按城市拆成多次调用；宿主会合并成一张多城行程卡片。不改其它提示词行文。
- 注意：这些只是引导；真正的保证是 1.1–1.4 的宿主判定、校验、合并与重复拦截。

## 二、前端：行程面板城市分段与日期条

### 2.1 纯函数 `frontend/src/utils/mapRoute.ts`

新增并导出：

- `export interface ItinerarySegment { city: string; startIndex: number; endIndex: number; days: number; startDate?: string; endDate?: string }`
- `itinerarySegments(days: readonly unknown[] | null | undefined): ItinerarySegment[]`：从 `days` 读取每项的 `city`（非空字符串才有效）与 `date`；把**连续的同一城市**合并为一段（`startIndex/endIndex` 是 `days` 数组下标、endIndex 含；`days = endIndex-startIndex+1`；`startDate/endDate` 取该段首尾 `date`，没有则 undefined）。遇到没有 `city` 的天不产生段（并断开相邻段）。全都没有 `city` → 返回 `[]`。
- `shortDate(value: unknown): string`：合法 `YYYY-MM-DD` 返回 `MM-DD`（如 `12-22`），其它返回 `''`。
- 不改 `dayStops`/`conversationHotels` 行为。

### 2.2 `frontend/src/components/panels/TripDetailPanel.vue`

给 `ItineraryDay` 类型加 `city?: string`、`date?: string`（`ItineraryItem` 不变）。

- **城市分段条**（仅当 `itinerarySegments(rawDays)` 至少 2 段时渲染）：
  - 放在标题下、天数条上方（行程标签）以及地图标签的顶部浮层里。
  - 每段一个按钮：文案 `{{ seg.city }} {{ seg.days }} 天`（例：`广州 3 天`）；`type="button"`、`class="city-chip"`，选中时加 `selected`、`aria-pressed="true"`；容器 `.city-chips`，`aria-label="选择城市"（或地图里「选择地图城市」）`；横向可滚动、窄屏不溢出。
  - **选中态由当天推导**：`activeSegment = segments.find(s => selectedDay >= s.startIndex && selectedDay <= s.endIndex)`，不另设独立状态，避免城市与日期打架。
  - 点击城市按钮调用 `chooseDay(seg.startIndex)`：跳到该城第一天、重置 `selectedStop`（在行程标签会滚动到那一天；地图标签随选中天重画地图）。
- **天数 chips（跨全行程）**：
  - 行程标签保留 `.itinerary-chips .day-chip`；地图标签保留 `.map-chips .day-chip`，并把城市分段与天数条一起放进顶部浮层（可用 `.map-overlay` 包两层，保持 `.map-chips` 类名和现有行为）。
  - chip 仍显示 `第 {{ dayIndex + 1 }} 天`；当该天有合法 `date` 时追加小字 `<span class="day-chip-date">{{ shortDate(day.date) }}</span>`（如 `12-22`）；数量等于全部天数（10 天都要有，不能只显示当前城市的天）。`title`/`aria-label` 可带完整日期（如 `第 1 天 2026-12-22`），但 `textContent` 仍以 `第 N 天` 开头，避免破坏现有测试按文本找按钮。
  - 无 `date` 的单城旧数据渲染与现在完全一致（没有 `.day-chip-date`）。
- **每日列表 header**：
  - 在 `.day-badge` 之后、主题之前，依次渲染 `<span v-if="day.city" class="day-city">{{ day.city }}</span>` 与 `<span v-if="day.date" class="day-date">{{ day.date }}</span>`（多城时显示城市与完整日期；单城无 city 的老数据不显示新元素）。主题、条目、空状态文案保持。
- **地图标签**：使用同一 `selectedDay` 与同一 `stops = dayStops(rawDays, selectedDay)`；城市按钮和日期 chip 都走 `chooseDay`。`TripMap` 组件不改。
- **酒店标签**：本轮不改（继续显示整段对话汇总的酒店；酒店卡片数据没有稳定的城市字段，不按当前城市过滤，避免编造归属）。
- 样式沿用现有 token 与胶囊风格（`.city-chip` 类似 `.day-chip`，选中态可用深色底或主色区分）；窄屏与展开模式不横向溢出。不改 `App.vue` 的 artifact 打开/覆盖逻辑（现在只会收到一个合并后的 artifact；旧会话的多卡行为不动）。

### 2.3 聊天里的行程卡 `frontend/src/components/cards/ItineraryCard.vue`

- `ItineraryDay` 类型加 `city?: string`；header 在 `第 N 天` 后显示 `city`（若有），再接日期（已有）与主题；summary 在 `{{ days.length }} 天` 后，若存在 ≥2 个城市则追加 `· {{ 城市数 }} 城`（可复用 `itinerarySegments` 的段数或去重城市数）。
- 其它行为（前 3 天折叠、展开全部、地图按钮）不变。

## 三、测试与验收

### 后端

新增 `tests/test_route_itinerary.py`（必要时补 `tests/test_step2_agent.py` / `tests/test_route_delegate.py`）：

1. **约束解析 `resolve_plan`**：
   - 完整参数（真实会话第 1 次调用形态，`days_per_city` 为对象）→ 正确的 `order/days/total=10/start=2026-12-22/end=2026-12-31`，段为 广州 12-22~12-24（3 天）、上海 12-25~12-26（2 天）、北京 12-27~12-31（5 天）。
   - 只给 `order` + 已确认 `route_draft`（destinations 顺序与 order 不同、days_per_city 是列表）→ 正确补齐并按 `order` 重排天数。
   - `route_order` + 单城 `city/days`（真实会话第 2/3 次形态）→ 能识别为多城；有草稿天数时解析出整条路线。
   - 无草稿独立调用：缺 `days_per_city` / 缺日期 / 只给 `end_date` 缺 `start_date` 等 → 明确错误列表。
   - 错误矩阵：城市数 1 或 >3、重复城市、顺序与草稿 cities 不一致、每城天数为 0/负数/布尔/字符串/非对象、每城天数缺城市或多城市、合计 ≠ 总天数、`end_date` 与 `start+total-1` 不一致、`days_total` 与日期不一致、总天数 >30、`start_date` 早于今天、`travelers` 非法、草稿与参数日期/每城天数不一致（列出两边值）。
2. **合并 `merge_itineraries`**：三城夹具合并成 10 天，`day_index` 1..10、`city` 按顺序、`date` 逐日递增跨城连续；标题为 `广州→上海→北京 · 10 天行程`；总费用为三城之和；任一城 `partial` → 合并 `partial`；某城天数少/多 → 返回错误且无 Itinerary。
3. **`AgentRunner` 多城分支**（用假的 `orchestrator_factory`，每个 fake 记录 `query/accumulated_params/request_id/thread_id`）：
   - 主 LLM 调 `delegate_trip_planner`，`constraints` 为完整对象 → 只发一个 `itinerary` artifact，10 天、city/date 正确、`outcome.extra["artifact_already_emitted"] is True`，主 LLM 下一轮看到 digest（含城市/日期），没有其它 artifact。
   - 三个城市的 fake 都被调到：各自 `accumulated_params` 的 `dest` 为对应城市、`days` 为对应天数、`start_date` 为该城第一天的日期；`skip_transport=True`；`thread_id/request_id` 互不相同；fake 里有 `await asyncio.sleep(0.05)` 且共享计数器证明峰值并发 ≥ 2（确实并行）。
   - 只传 `order`、`route_draft` 在 context 中 → 补齐成功出卡。
   - `route_order` + 单城形态触发整条路线合并，不是只生成单城。
   - 某城抛异常 / 返回 status=error / 天数不符 → `ERROR` 结果、消息含该城市名、**没有** `itinerary` artifact、其它城市任务仍被正确清理（progress store 不残留）。
   - deadline 很紧 + 慢 fake → `TIMEOUT`（`turn_timeout`），任务被取消，无 artifact。
   - 去重：同一 runner 同一轮先多城成功后，再调单城市（该路线中的城市）→ 返回 `SKIPPED` 且 planner 调用次数不增加、不多出 artifact；换轮后（新 `run`）或规划路线外城市仍可正常。
   - 约束不合法 → `ERROR` 且不调 orchestrator、无 artifact。
4. **回归**：现有单城 `delegate_trip_planner` 测试（`tests/test_step2_agent.py` 等）与路线相关测试全部通过；工具描述测试（参照 `test_route_delegate_description_lists_constraint_keys_and_fill_rule`）断言新描述含 `order`、`days_per_city` 和不要按城市拆分的措辞。
5. 后端全量通过：`/Users/xiaoxin/Developer/TripFlow/.venv/bin/python -m pytest`。

### 前端

- `frontend/src/utils/mapRoute.test.ts`：`itinerarySegments`（连续分组、days/count、首尾日期、无 city 返回 []、跨城切换分组）、`shortDate`（合法/非法/空）。
- `frontend/src/components/tripDetailPanel.test.ts`：新增多城 10 天夹具（广州 3 + 上海 2 + 北京 5，含 date/city）：
  - 渲染 3 个 `.city-chip`，文案 `广州 3 天` / `上海 2 天` / `北京 5 天`；默认广州选中、第 1 天选中；共 10 个日期 chip 且每个有 `12-22` 这类日期。
  - 点 `上海 2 天` → 选中天变为第 4 天（`selectedDayIndex=3` 对应的 chip 选中）、上海选中；点 `第 8 天` → 北京选中、第 8 天选中；行程列表每天 header 有对应 `city` 与日期。
  - 切到「地图」标签：城市分段与 10 天日期条仍在；当前选中天保持；点城市 → 地图的 `stops`（`.stop-strip .stop-chip` 数量/编号）切到该城第一天；酒店标签不显示城市分段与日期条。
  - 旧单城夹具（没有 `city`/日期）：不渲染 `.city-chips`，chip 文本仍是 `第 N 天`，现有断言全部保持通过。
- 新增 `frontend/src/components/itineraryCard.test.ts`（或并入现有卡牌测试）：多城数据在 header 显示城市与日期、summary 显示城数；旧数据无城市的输出不变。
- `npm test`、`npx vue-tsc --noEmit`、`npx vite build` 全部通过。

## 不做的事

- 不做「选这条路线」按钮/路线卡片改造，不改路线比价逻辑与 `route_plan.py` 的草稿流程。
- 不做按城市过滤酒店、不做保存行程到「我的行程」、不做编辑日期/天数的交互卡片。
- 不生成或编造城际交通（机票/火车/大巴）条目；只合并各城 planner 的逐日内容。
- 不改 `App.vue` 的面板打开与 artifact 覆盖机制，不迁移旧会话已生成的三张单城卡。
- 不新增 npm 依赖、不新增后端依赖、不改模型配置。

## 交付

代码与测试留在当前 worktree 工作区，不提交、不暂存、不推送。报告需包含：

1. 改动文件清单（新增/修改）与每个文件做了什么。
2. 三个前端命令（`npm test` / `vue-tsc` / `vite build`）与后端全量 pytest 的实际结果数字。
3. 新增测试名与覆盖点。
4. 未完成、有歧义或与本方案不一致的地方（列明，不要隐瞒）。
