# 提问卡停靠底部并补上「输入你的想法」（2026-12-22）

> For: Codex. Author: Claude (plan). Date: 2026-12-22

基线：`main@0a0aadc`。分支 `xx-Jiangwen/feat-chat-polish-5`（worktree `trout`），在 `0a0aadc` 之上继续。

## 背景

用户实测截图（路线比价第一问「哪天出发、哪天返程？」）提了两条：

1. **卡片里没有「其他输入」选项。** 现状：`DecisionCard.vue` 的自由输入行是 `v-if="inputType === 'text' && freeText"`，日期 / 日期区间题走 `v-else-if` 的日历分支，所以日期题只能点日历。参考的 Orca 提问卡每张都有「输入你的想法」。
2. **卡片出现在 agent 回复里，不在底部。** 现状：第三轮（`aad0864`）卡片出现时已经隐藏了原始输入框，但第二轮（`f737886`）为了修「历史聊天不见了、页面不能滑」把卡片放进了消息滚动区末尾（`MessageList.vue` 的 `.messages-inner` 尾部），所以它现在挂在 agent 回复下面，底下留着一大片空白。

用户要的是最初说好的样子：卡片替换原始输入框，停在底部。

## 改法

### 1. 卡片停靠在输入框的位置（前端）

- `App.vue` 对话视图（`.main-content.conversation-view`，grid 三行 `minmax(0, 1fr) auto auto`）：`MessageList`、`PausedTaskCard` 之后加一个提问卡槽位，`pendingQuestion` 存在时渲染 `DecisionCard`；`Composer` 保持 `v-show="!pendingQuestion"`。卡片是 `MessageList` 的兄弟节点，不再是它的子节点。
- `MessageList.vue`：删掉 `.messages-inner` 末尾的提问卡，以及 `--card-max-h` 的 JS（`updateCardMaxHeight` 和 `ResizeObserver` 里对它的调用）。`question` prop 只保留「有新问题就滚到底」的行为（改成只传 id 也可以）。
- 槽位宽度和 `Composer` 的 `.composer` 一致：`width: min(var(--app-content-max), calc(100% - 48px)); margin: 0 auto;`，≤860px `calc(100% - 32px)`，≤480px `calc(100% - 20px)`。输入框和卡片切换时左右边界不跳。
- 底部「内容由 AI 生成，请核实重要信息」在两种状态下都要在（现在它写在 `Composer` 里，输入框隐藏时也跟着没了）：槽位里补一行同样式、同样高度的说明文字。
- **卡片高度上限**：不超过对话区可视高度的六成（用 `vh` 之类稳妥的写法），超出时卡片内部滚动——头部和底部按钮固定，选项区（`.decision-options`）滚动，`min-height: 0`。保证卡片再高，历史消息区也留得住、还能滚。
- 卡片出现时消息区要贴底（沿用现有 pin 逻辑），最新一条回复和工具步骤不被卡片挡住。
- 外观：保留现在的头部（问号气泡图标、收起 / 关闭）、边框、圆角；因为现在浮在底部，阴影用 `--app-shadow-md`。日历弹层仍然向上弹（`bottom: calc(100% + 8px)`），不被槽位裁掉（`overflow: visible` + z-index）。
- 收起状态：只剩头部一行，停在底部。

### 2. 每张提问卡都有「输入你的想法」（前端）

- `DecisionCard.vue`：自由输入行对 `text` / `date` / `date_range` 都显示（`freeText` 为 false 的确认卡不显示）。位置在选项或日期字段下面、底部按钮上面。
- 占位符统一「输入你的想法」；日期题给个格式例子，例如区间题「输入你的想法，例如：1月10日出发，1月15日返程」、单日题「输入你的想法，例如：1月10日」。
- 提交规则（谁最后动谁生效）：
  - 输入框有非空文字 → 提交文字，日期字段和选项忽略。
  - 在日历里选了日期 → 清掉输入框文字，提交 ISO 日期（保持现在 `YYYY-MM-DD 至 YYYY-MM-DD` 的格式）。
  - 文字为空 → 和现在一样：日期题要求日期合法，文字题要求选了选项或写了文字。
  - 输入框里按 Enter 提交（已有）。
  - `canSubmit` = 文字非空，或日期合法 / 选项已选。
  - 「返程日期不能早于出发日期」的报错只在没有文字时显示。

### 3. 日期题的自由输入要真能用（后端）

路线日期题（`src/agent/route_plan.py`）现在只认 ISO 和「X月X日」：`_parse_date_range_answer` 的兜底 `_parse_dates` 不认「今天 / 明天 / 后天 / 大后天 / 周X」，而 `parse_date_value`（`src/agent/resolver.py`）认。区间题输入「下周五出发，下周日回」会解析失败。

- `_parse_date_range_answer`：ISO / 中文日期的逻辑不变；解析出的日期不足两个时，再按文本顺序用 `parse_date_value` 分段识别相对日期（按 `，,、；;` 和空白切段，逐段解析，按出现顺序取前两个）。「明天去，后天回」「下周五出发，1月15日回」都要能解析。
- 日期题解析不出任何日期时，现在会丢掉路线草稿、当成新需求重开（`src/agent/loop.py` `_route_resume_call` 里 "A reply that is not an answer to this question starts a fresh turn"）。从卡片提交的回答不应该这样：
  - 前端 `answerNeedInput` 带上 `answer_to: pendingQuestion.field`（如 `route_date_range`），要在清掉 feed 里的 `need_input` 之前取。
  - `AgentChatRequest`（`src/agent/router.py`）加可选字段 `answer_to: str | None`，只能和 `message` 一起用；放进 `run_context["answer_to"]`。
  - `_route_resume_call`：`answer_to` 等于当前 `draft.pending`、且是日期题（`route_date_range` / `route_start_date` / `route_end_date`）、`parse_route_answer` 和 `check_date_answer` 都没解析出来 → 保留草稿，带 `date_error` 反馈重问同一题（走现有 `checked.feedback` 那条重试路径）。反馈文案按题型：区间题「没认出出发和返程日期，请按「1月10日出发，1月15日返程」输入或用日历选择」；出发日 / 返程日类似。
  - `answer_to` 不匹配、为空、或不是日期题时，行为和现在完全一样。
- 只给了出发或返程其中一个日期时，现在已有反馈（「请同时提供出发和返程日期」），不变。

## 测试

前端：

- `decisionCard.test.ts`：日期题和区间题都渲染输入行；输入文字后提交的是文字；先选日历再打字、先打字再选日历的「最后动谁生效」；确认卡仍没有输入行。
- `messageScroll.test.ts`：删掉「卡片在消息内容末尾」「卡片高度上限来自消息区」的用例；改为「消息流里不再渲染提问卡」「新问题出现时滚到底」。
- 卡片槽位：加 App 级或组件级用例——有 `pendingQuestion` 时渲染卡片、隐藏输入框、说明文字仍在。

后端：

- `route_plan`：相对日期区间（「下周五出发，下周日回」「明天去，后天回」「下周五出发，1月15日回」）解析成正确的两个日期；ISO / 中文日期和只给一个日期的反馈不变。
- `loop`：带 `answer_to` 的日期题回答解析不出来时保留草稿并重问（`date_error` 带上、`pending` 清掉后由 planner 重新出题）；不带 `answer_to` 的同样输入仍然重开；`answer_to` 与当前 pending 不符时行为不变。
- `router`：`answer_to` 与 `message` 一起用通过；与 `confirm` / `lock` / `resume` 一起用 422。

## 不做的事

- 不改其他题型的「解析不出就重开」行为（出发地、目的地、偏好、天数分配等）。
- 不改通用（非路线）日期题的 slot 解析。
- 不做单击选项直接提交；不做附件；不做卡片入场动画。
- 不动 `config/models.yaml`；不新增依赖；不碰 8000 / 5173；不连真实天翼接口。
- 不提交、不推送。

## 测试与检查

- 前端：`npm test`、`npx vue-tsc --noEmit`、`npx vite build`（Node 在 `~/.local/node/bin`）。
- 后端：route_plan / loop / router 相关测试集。venv 在 `/Users/xiaoxin/Developer/TripFlow/.venv`，`TRIPFLOW_XHS_DIR=/Users/xiaoxin/Developer/TripFlow/data/xhs_travel_dataset`。
