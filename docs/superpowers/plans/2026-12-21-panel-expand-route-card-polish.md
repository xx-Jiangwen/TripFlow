# 右侧面板展开、路线提问卡修整、天翼限流（2026-12-21 实测反馈 7 项）

> For: Codex. Author: Claude (plan). Date: 2026-12-21

用户在本地 `main`@6998070 上用真实模型实测后提了 7 条反馈。本文件是修改方案，代码与测试由 Codex 写，Claude 验收。

- 基线：本地 `main`@6998070（= `origin/main`@8c19992 + 右侧功能区 0f7d61f + 两个合并提交）。
- 分支：`xx-Jiangwen/feat-chat-polish-5`（worktree `trout`）。
- 参考图：`/private/tmp/claude-501/-Users-xiaoxin-orca-workspaces-TripFlow-trout/6f7ae66a-3bf4-450f-97f0-8edb3730bfcd/images/` 下的 `7.png`–`12.png`，按顺序对应反馈里的图 1–图 6。图 1、图 2、图 6 是参考产品的界面，图 3、图 4、图 5 是 TripFlow 自己的路线提问卡。不要求像素级一致，按下面写的结构做。

## 1. 右侧面板「展开 / 显示对话」（反馈 1、2）

**现状**：`frontend/src/components/panels/TripDetailPanel.vue` 的工具条只有标签页和关闭按钮；面板宽度 `clamp(300px, 34vw, var(--app-detail-w))`，和对话列（`App.vue` 里的 `.main-content`）并排。

**改法**

`TripDetailPanel.vue`：

- 新增 prop `expanded?: boolean`（默认 `false`），新增事件 `toggle-expand`。
- 工具条在关闭按钮左侧加一个按钮：
  - 未展开：图标 + 文案「展开」，`aria-label="展开行程面板"`，`aria-expanded="false"`。
  - 展开：图标 + 文案「显示对话」，`aria-label="显示对话"`，`aria-expanded="true"`。
  - 图标只用 `@lucide/vue` 里已有的（如 `PanelRightOpen` / `Maximize2` 和 `PanelLeftOpen` / `MessageSquare`），不新增依赖。
- 根元素加 class `expanded`：`flex: 1 1 0; width: auto; max-width: none`。
- ≤860px 时面板本来就是全屏固定定位，展开按钮在该断点隐藏。

`App.vue`：

- 新增 `detailExpanded = ref(false)`；`TripDetailPanel` 传 `:expanded="detailExpanded"`、`@toggle-expand="detailExpanded = !detailExpanded"`；`@close` 时同时置回 `false`。
- 面板展开时隐藏对话列（两个 `.main-content`）：`v-show="!detailExpanded"`。
- 面板类型切走时不能让对话列藏着：`detailArtifact` 变成 `null` 或 renderer 不是 `itinerary` 时，`detailExpanded` 置回 `false`（用 watch）。
- 展开状态不写 localStorage。

地图页已有 `ResizeObserver`，展开后地图会自己跟随尺寸，不用另做。

**测试**：`tripDetailPanel.test.ts` 加用例：未展开时按钮文案是「展开」，展开时是「显示对话」；点击触发 `toggle-expand`；展开时根元素有 `expanded` class。`App.vue` 没有组件测试基建，不强求。

## 2. 路线提问卡去掉问号图标（反馈 3）

**现状**：`frontend/src/components/chat/DecisionCard.vue` 头部有 `<CircleQuestionMark :size="16" aria-hidden="true" />`（约第 131 行）。

**改法**：删掉图标和对应 import，标题文字左对齐。确认卡（`MessageList.vue` 里的 `confirm`）共用这个组件，会一起变。

**测试**：`decisionCard.test.ts` 断言 `.decision-question svg` 不存在。

## 3. 提问标题不显示括号里的解释（反馈 4）

**现状**：`src/agent/route_plan.py` 的 `next_question`：

- `too_few_days`（约第 428 行）：`"只有 N 天，不够每个城市至少 1 天，要玩几天？（N 天按 N−1 晚、最后一天返程理解）"`
- `days_per_city`（约第 449 行）：`"每个城市各玩几天？（共 N 天；N 天按 N−1 晚、最后一天返程理解）"`

**改法**：标题只留问句本身——「只有 N 天，不够每个城市至少 1 天，要玩几天？」和「每个城市各玩几天？」。括号里的内容不要挪到别处展示。

**测试**：`test_route_plan.py` 里断言标题的用例改成新文案，并加一条断言标题不含「N−1 晚」。

## 4. 每个选项都要有推荐依据（反馈 5）

**现状**：

- `src/agent/route_split.py` 的 `suggest_split` 只让模型给一个分法（`days` + 逐城 `reasons`）。
- `src/agent/loop.py` 的 `_route_split_question`（约第 2133 行）：有模型建议时，第 1 个选项带理由，其余来自 `propose_splits` 的固定分法且不带理由；没有建议时只有第 1 个带「均分，未参考攻略」。
- `_route_split_option` 把「标签｜说明」整串截到 80 字符，截图里第 1 项的说明被截断。

所以只有第 1 个选项有依据，是后端只给第 1 个选项生成了理由。

**改法**

`route_split.py`：

- 改成一次返回最多 3 个分法，每个都带逐城理由，例如 `{"options":[{"days":[...],"reasons":[...]}, ...]}`，第 1 个是最推荐的。函数改名为 `suggest_splits`，返回 `list[tuple[list[int], list[str]]] | None`。
- 提示词可以改，但校验必须在代码里：每个分法的 `days` 是整数数组、每项 ≥ 1、长度等于城市数、总和等于总天数；`reasons` 是字符串数组（不足补空、超长截到 40 字）；分法之间按 `days` 去重并保留顺序，最多 3 个。某一项不合法就丢掉那一项；全部不合法返回 `None`。
- 兼容旧形状：顶层就是 `days` / `reasons` 时，当作一个选项。

`loop.py::_route_split_question`：

- 有模型建议时，建议的分法排前面，其余用 `propose_splits` 补足到最多 3 个。
- 补足的固定分法和没有模型建议时的选项，用确定性的规则说明，不允许留空。例如「按城市均分，多出的 N 天给最后一个城市」「按城市均分，多出的 N 天给第一个城市」「前 N 个城市各多 1 天」——按 `propose_splits` 实际生成的规则写。攻略不可用时在说明里明说「未参考攻略」。
- 保证每个选项都含 `｜说明`。说明单独限长（建议 160 字符），不要再把「标签 + 说明」一起截到 80。
- 答案解析（`route_plan.py` 里按第一个 `｜` 切分再 `parse_days_per_city`）要能吃下更长的说明，补一个用例。

前端：

- `Composer.vue` 的 `questionOptions` 仍按第一个 `｜` 拆分。
- `DecisionCard.vue` 的 `.option-description` 最多显示 3 行，超出用 CSS 省略号（`-webkit-line-clamp`），不要在数据里硬截断。

**测试**：

- `test_route_split.py` 按新契约重写：多选项、逐项丢弃非法项、去重、全部非法返回 `None`、旧形状兼容。
- loop 级用例：无论模型建议可用与否，`days_per_city` 问题的每个选项都含 `｜`。
- `decisionCard.test.ts`：三个选项都渲染 `.option-description`。

## 5. 天翼「授权已失效」：先看清原因，再限流（反馈 6）

**现状（已查实）**：

- `src/plugin_host/runtime.py` 的 `_remote_session_call` 挂了 httpx 钩子 `check_status`，对任何 ≥400 的响应 `raise RemoteHTTPError(response.status_code)`（约第 72 行定义，只带状态码），响应体被丢掉。
- 工具调用处（约第 905 行）把 401/403 一律映射成 `NEEDS_AUTH`「授权已失效，请重新连接」，日志只记异常类型。
- 路线比价（`loop.py` 约第 2513 行）用 `Semaphore(min(4, max_parallel_tool_calls))` 并发查同一插件；一旦出现 `NEEDS_AUTH`，`plugin_blocks` 把该插件后续查询全部短路。
- 用户两次实测（今天 17:23、20:51，MySQL 里 `route-compare` 卡片的数据）：第一次 18 个机票查询里 12 个成功，第二次 16 个成功，之后开始 401/403，剩余查询被熔断。两次都是开头能用、跑了一分钟左右才失败，Key 不像是过期，更像上游的频率或并发限制。

**改法**

诊断（`runtime.py`）：

- `RemoteHTTPError` 带上状态码和一段脱敏后的响应体摘要（≤300 字符，过 `redact_sensitive` 并传入凭据值）。
- `logger.warning` 打出状态码和摘要。
- 工具失败摘要里带上状态码（例如「上游返回 403：…」），摘要截断。下一次就能直接看出是限流还是 Key 问题。

分类（`runtime.py` 工具调用处）：

- 401 → 仍是 `NEEDS_AUTH` / `needs_auth`。
- 429，或 403 且响应体含限流特征（rate limit / too many requests / 频繁 / 限流 / 并发 / quota 等，大小写不敏感）→ `ToolStatus.ERROR` + `error_code="rate_limited"`，文案「请求太频繁，请稍后重试」。不要归到 `NEEDS_AUTH`。
- 其他 4xx/5xx 保持现状。
- 主循环同一轮内不得重试 `rate_limited`（和 `NEEDS_AUTH` 一样处理）。

路线比价（`loop.py`）：

- 同一来源插件的并发上限降到 2：新增配置项 `route_plugin_parallel`（默认 2），写进 `config/agents.yaml` 的 `route_planner` 段。
- 同一插件两次调用之间至少间隔 250ms。
- 遇到 `rate_limited` 不熔断：整个插件暂停 10 秒（有 `Retry-After` 头就按它来，上限 30 秒），单个查询最多重试 2 次；仍失败就把该查询记为失败并继续其他查询。
- 真正的 `NEEDS_AUTH` / `quota_exceeded` 继续熔断。
- 卡片摘要区分两种情况：鉴权失败才说「请更新天翼出行的 Key」；限流说「请求太频繁，已暂停查询，请稍后重试」。

**测试**：

- runtime 单测：401→`needs_auth`；429→`rate_limited`；403 + 限流响应体→`rate_limited`；403 无特征→`needs_auth`；摘要和日志里带状态码且不含 Key。
- loop 单测：同一插件并发不超过 2；`rate_limited` 不触发 `plugin_blocks` 且会暂停重试；`NEEDS_AUTH` 仍熔断；摘要文案区分两种情况。

## 6. 日期选择改成双月日历（反馈 7）

**现状**：`DecisionCard.vue` 用原生 `<input type="date">`（单日期 1 个，日期区间 2 个）。后端 `_date_question` 给出 `min = 今天`、`max = 今天 + 365 天`。

**参考图格式（图 6）**：弹出层宽约 520px，左右两个月并排（如「2026年12月」「2027年1月」），两侧各一个翻月箭头（一次翻一个月）；星期表头「日 一 二 三 四 五 六」；早于今天的日期置灰不可选，今天浅灰底；底部左「清除」、右「完成」（黑色胶囊按钮）。

**改法**

新增 `frontend/src/components/chat/DateRangeCalendar.vue`（不新增依赖）：

- props：`mode: 'single' | 'range'`、`min?`、`max?`，以及当前值（单日期 `YYYY-MM-DD`；区间 `{ start, end }`）。
- 区间选择：第一次点选是开始，第二次点选是结束；点到早于开始的日期则重新开始；中间日期高亮。
- 翻月、置灰不可选（早于 `min` 或晚于 `max`）、今天标记、清除（清空并关闭）、完成（关闭）。
- 键盘可用：日期是 `button`，Tab / Enter / Space 可选；Esc 关闭。
- 容器宽度不够（<560px）时只显示一个月。

`DecisionCard.vue`：

- 把原生 input 换成触发按钮（「日期」或「出发」「返程」，未选时显示「添加日期」）加弹出的日历；弹层向上展开（卡片贴着输入框）。
- 「完成」只关闭弹层；答案仍由卡片右下角「提交」发出，提交值格式不变（单日期 `YYYY-MM-DD`；区间 `YYYY-MM-DD 至 YYYY-MM-DD`）。
- `min` / `max`、返程不早于出发、`canSubmit` 的现有规则保持。

**测试**：

- 新增 `dateRangeCalendar.test.ts`：两个月并排、置灰不可选、区间选择顺序、清除 / 完成、`min` / `max`。
- `decisionCard.test.ts` 改成通过日历选日期再提交，断言发出的值。

## 不做的事

- 不改酒店页（参考图里的「筛选 / 收藏 / 为你推荐 / 添加日期 / 你的偏好」不在这次范围）。
- 不做展开状态的持久化，不做面板拖拽调宽。
- 不改天翼插件本身，不改用户的 API Key，不连真实天翼接口做测试。
- 不动 `config/models.yaml`，不新增 npm / pip 依赖，不碰 8000 / 5173 上用户的服务。

## 测试与检查

- 后端：用 `/Users/xiaoxin/Developer/TripFlow/.venv/bin/python -m pytest` 跑 `tests/test_route_split.py tests/test_route_plan.py tests/test_route_resume.py tests/test_route_delegate.py tests/test_agent_host.py tests/test_plugin_defaults.py tests/test_ctrip_resilience.py`，再跑一次全量并把输出写到文件（不要用管道接 `tail`，会超时）。
- 前端：`npm test`、`npx vue-tsc --noEmit`、`npx vite build`（Node 在 `~/.local/node/bin`）。
- 浏览器走查由 Claude 做，Codex 不要起 8000 / 5173。

## 约束

- 不提交、不推送、不建 PR。
- 只在本 worktree（`xx-Jiangwen/feat-chat-polish-5`）改；不动主检出 `/Users/xiaoxin/Developer/TripFlow` 和其他 worktree。
- 约束写进代码和测试，不只写提示词。

## 交付

回报：改了哪些文件、每项对应哪条反馈、测试结果（数字）、哪些没验。
