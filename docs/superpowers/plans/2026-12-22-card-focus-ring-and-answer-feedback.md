# 提问卡输入框去掉蓝色焦点框；答不上来的回答要有文字说明（2026-12-22）

> For: Codex. Author: Claude (plan). Date: 2026-12-22

基线：`main@0411487`。分支 `xx-Jiangwen/feat-chat-polish-5`（worktree `trout`），在 `0411487` 之上继续。

## 背景

用户实测（第七轮之后）提了两条：

1. **提问卡「输入你的想法」聚焦时出现一圈蓝色细线。** 已定位：`styles/tokens.css` 的全局规则 `:focus-visible { outline: none; box-shadow: var(--app-focus-ring); }`（`--app-focus-ring: 0 0 0 2px rgba(26, 121, 255, 0.1)`）。`DecisionCard.vue` 的 `.answer-row input` 只写了 `outline: none`，没清 `box-shadow`，全局焦点环就画在行内的裸输入框上（Chromium 156 实测 computed `box-shadow: rgba(26, 121, 255, 0.1) 0px 0px 0px 2px`）。这个输入框的焦点本来由外层 `.answer-row:focus-within` 的边框和底色表达。`Composer.vue` 的 textarea 已经写了 `box-shadow: none`，所以输入框没这个问题；侧边栏搜索框 `.conversation-search input`（`Sidebar.vue`）同样只清了 outline，是同一个毛病。

2. **故意输入错误日期「12月22号出发 32号回来」，agent 没有任何文字说明**，只有卡片标题里一句「请同时提供出发和返程日期，请重新选择。」，而且这句不准确（用户两个日期都给了，是「32号」不存在）。用户要求：答不上来时要有文字告知，并排查其他情景。

## 排查结果：现在哪些情况答不上来却没有文字说明

路线比价题（`route_*`；`route_plan.py` 状态机 + `loop.py` `_route_resume_call`）：

| 情况 | 现在的表现 |
|---|---|
| 日期题：返程早于出发 / 出发早于今天 / 超过 30 天 / 不够每城 1 天 / 只给了一个日期 / 卡片提交但没认出日期 | 草稿保留、同一题重问，反馈只写进卡片标题；聊天里没有任何文字 |
| 出发地 / 目的地 / 玩几天 / 每城几天 / 天数对不上 / 航段 / 酒店：回答解析不出来 | 路线草稿被丢掉，这句话被当成新需求重新处理，没有任何说明 |
| 日期里的无效日期（32号、2月30日） | 被当成「没给全」，反馈不指出哪里错 |

通用提问卡（非路线；`resolver.py` `_pending_answer` + `_parse_slot`，例如规划器问「哪天出发」「几个人」）：

| 情况 | 现在的表现 |
|---|---|
| 回答解析不出来（不在选项里，slot 也解析不出） | 待答问题被清掉，这句话交给模型当新消息处理，没有说明 |

已经有文字提示、不用动：工具超时 / 调用失败有宿主提示（「系统提示：…调用失败」）。

## 改法

### 1. 去掉蓝色焦点框（前端）

- `DecisionCard.vue`：`.answer-row input` 在 `:focus` / `:focus-visible` 下 `outline: 0; box-shadow: none;`（并入现有规则或加一条更具体的）。焦点只由 `.answer-row:focus-within` 的边框和底色表达，不给行加蓝色。
- `Sidebar.vue` `.conversation-search input`：同样在 focus 下 `box-shadow: none`（它也是靠 `.conversation-search:focus-within` 表达焦点）。
- 顺手排查其他「裸输入框放在行容器里、靠 `:focus-within` 表达焦点、只清了 outline」的地方（`grep "input {"`），一并处理。有自己边框的独立输入框（`AuthScreen`、`PluginPanel`、`CustomPluginEditor`）保留焦点环。

### 2. 路线题：答不上来就保留草稿、重问，并用一句文字说明（后端）

- **文字说明由宿主发一条 assistant 消息**（`ev.TEXT_DELTA` + `recorder.assistant(...)`），在 `need_input` 事件之前。不要靠主模型生成，保证每次都有。位置：`_route_resume_call` 走重试路径时把说明文字放进 context，`_run_route_planner` 把它带进 `outcome.extra`，主循环在 `yield immediate` 之前发文字。
- **触发范围**：
  - 日期题现有的所有反馈（返程早于出发、出发早于今天、超过 30 天、不够每城 1 天、只给了一个日期、没认出日期）都要发文字。
  - 其他题型（origin / destinations / too_many / days_total / too_few_days / days_per_city / days_mismatch / leg / hotel）：卡片提交的回答（`answer_to` 等于当前 `draft.pending`）解析不出来时，保留草稿、重问同一题并发文字，不再丢掉草稿。`answer_to` 为空或不匹配时行为不变（仍按新需求处理）。
  - 把 `_route_date_retry_feedback` 从「只管日期题」扩到全部题型。草稿上要有一个通用的「上次回答的反馈」字段（新增 `answer_error`，和 `date_error` 并存；持久化的旧草稿没有该字段时按 None 处理），`next_question` 对所有返回的题目都带上反馈（复用 `_with_date_feedback` 的拼接规则：反馈已含完整指示时不再追加「，请重新选择。」）。
- **反馈文案要具体**，聊天里的文字用完整句：
  - 无效日期：识别文本里不存在的日期（`32号`、`2月30日` 这类，构造 `date` 时抛错的），指出是哪个：「「32号」不是有效日期，请重新输入」。识别放在 `route_plan.py`；`check_date_answer` 和 start_date / end_date 的解析失败都走它。
  - 只给了一个日期：「只认出了出发日期 12月22日，还缺返程日期」（按解析出的那个日期是出发还是返程措辞）。
  - 现有日期反馈保持原句。
  - 出发地 / 目的地：没认出城市 → 「没认出出发城市，请直接输入城市名」；认出了城市但不在支持范围 → 「暂不支持「乌鲁木齐」作为出发地，请换一个城市」。
  - 玩几天：「没认出要玩几天，请直接告诉我天数，例如「5 天」」。
  - 每城几天：「没认出每个城市各玩几天，请点上面的选项，或按「北京 3 天｜上海 2 天」输入」。
  - 天数对不上：「没认出要按几天分配，请点上面的选项」。
  - 航段 / 酒店：「没认出这条要怎么处理，请点上面的选项」。
- 卡片标题继续带简短反馈（现状），聊天里的文字是完整说明。

### 3. 通用提问卡：解析不出来就保留问题、重问，并说明（后端）

- `answer_to` 与当前待答问题的 slot / field 一致、且 `_pending_answer` 没解析出来时：不清掉待答问题，不交给模型当新消息；由宿主发一条文字说明并重新发同一个 `need_input`（走 `normalize_need_input`），本轮结束。
  - `resolver.py` `resolve()` 增加可选参数 `answer_to`；命中时返回一个新的意图类型（如 `answer_rejected`，trace 里带上被拒绝的回答和 slot），**不**调用 `clear_pending_need_input`。
  - `router.py` / 主循环：意图是 `answer_rejected` 时跳过主模型，直接发文字 + `NEED_INPUT` + `DONE`，并把文字持久化成 assistant 消息。
  - 说明文案：日期类 slot（start_date / date / 出发日期 / 日期）用无效日期的反馈；其他 slot 用「没看懂这个回答，请按「…」再答一次」，把原问题带上。
- `answer_to` 为空或不匹配时行为不变。
- memory 类待答问题（`pending.kind == "memory"`）不改。

## 测试

前端：

- `decisionCard.test.ts` 加样式契约：`.answer-row input` 的 focus 规则里有 `box-shadow: none`，不带蓝色；侧边栏搜索框同理（放 Sidebar 的测试或对应文件）。

后端：

- `route_plan`：无效日期 token 的识别和反馈（「12月22号出发 32号回来」→「「32号」不是有效日期」）；只给一个日期的新措辞；`answer_error` 在非日期题型上的展示；现有反馈不变。
- `route_resume` / loop：每种题型卡片提交解析不出的回答 → 草稿保留、同一题重问、产生说明文字；日期反馈路径也产生说明文字；事件顺序是文字在前、`need_input` 在后；`answer_to` 为空 / 不匹配时仍按新需求处理。
- `resolver` / `router`：通用提问卡带 `answer_to` 的解析不出回答 → 待答问题保留、重新发 `need_input`、有文字说明、不调用模型；可解析的回答仍走原路径；不带 `answer_to` 行为不变。
- 全量后端测试（不带 `-x`）。

## 不做的事

- 不改「非卡片消息在路线题待答时按新需求处理」的行为。
- 不改日历的客户端校验。
- 不动 `config/models.yaml`；不新增依赖；不碰 8000 / 5173；不连真实天翼接口；不提交不推送。

## 测试与检查

- 前端：`npm test`、`npx vue-tsc --noEmit`、`npx vite build`（Node 在 `~/.local/node/bin`）。
- 后端：venv 在 `/Users/xiaoxin/Developer/TripFlow/.venv`，`TRIPFLOW_XHS_DIR=/Users/xiaoxin/Developer/TripFlow/data/xhs_travel_dataset`。
