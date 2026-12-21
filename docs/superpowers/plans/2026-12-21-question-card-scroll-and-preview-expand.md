# 提问卡不再挤掉聊天记录 + 结果预览面板加展开（2026-12-21 第二轮实测反馈）

> For: Codex. Author: Claude (plan). Date: 2026-12-21

基线：`main@7561242`（上一轮已合进本地 main）。分支 `xx-Jiangwen/feat-chat-polish-5`（worktree `trout`），在 7561242 之上继续。

用户 22:11 重启后端和前端后实测。反馈 1、2（标题还带括号、只有第一项有依据）经核对是重启前截的图：后端进程 22:11:17 才启动，合并在 22:06:16，重启后的截图已是新行为，不需要改。本轮只做反馈 3、4。

## 1. 提问卡放进对话滚动区，历史不再被挤掉（反馈 3、4-1）

**现状**

- `Composer.vue` 在输入框上方渲染 `<DecisionCard class="composer-question">`；`App.vue` 的 `.main-content.conversation-view` 是 `grid-template-rows: minmax(0, 1fr) auto auto`，消息区可以被压到 0。
- 卡片有 6 个选项（偏好题）时高度约 560px，把消息区挤到几乎为 0：历史看不到、滚不动，消息区自带的滚动条（`.scroll-rail`）只剩一小截。
- 用户要求：历史要能看到、页面能滑，滚动条要贯通整个页面。

**改法**

- `MessageList.vue`：新增 prop `question?: Extract<ChatItem, { kind: 'need_input' }> | null`（默认 `null`），新增事件 `answer: [value: string]`、`dismiss: []`。把提问卡渲染到 `.messages-inner` 的末尾（在思考块之后），类名保留 `composer-question`，宽度 100%。
- 选项解析沿用现在 `Composer.vue` 里 `questionOptions` 的逻辑（按第一个 `｜` 拆 label / description），抽成一个共享函数，两处不再各写一份。
- `question` 从无到有时，`await nextTick()` 后把 `scroller` 滚到底并 `updateScrollMetrics()`，保证卡片出现在视野里。已有的 ResizeObserver 负责更新滚动条。
- `Composer.vue`：删掉 `DecisionCard`、`question` prop、`answer` / `dismiss` 事件、`questionOptions` 和 `.has-question` 相关样式。
- `App.vue`：把 `:question="pendingQuestion"`、`@answer="answerNeedInput"`、`@dismiss="dismissNeedInput"` 从两个 `Composer` 移到 `MessageList`。首页没有 `MessageList`，提问卡只会出现在对话视图里。
- 卡片宽度跟 `.messages-inner` 的内容宽度走（和输入框同宽）；卡片底边和输入框之间保留 `.messages` 现有的 24px 下内边距。
- 日历弹层向上展开，会被 `.messages` 的滚动容器裁掉顶部：打开弹层后 `nextTick` 里对弹层调用一次 `scrollIntoView({ block: 'nearest' })`。

不做：不给卡片加最大高度和内部滚动；不改消息区滚动条的实现。

**测试**

- `messageScroll.test.ts`（或新文件）：有 `question` 时卡片渲染在 `.messages-inner` 里；`question` 出现后 `scroller.scrollTop` 到底；`answer` / `dismiss` 事件能发出。
- `composerButtons.test.ts`：`Composer` 不再渲染 `.composer-question`。
- 现有 `decisionCard.test.ts`、`dateRangeCalendar.test.ts` 保持通过。

## 2. 结果预览面板也加「展开 / 显示对话」（反馈 4-2）

**现状**：`ArtifactPanel.vue`（RESULT PREVIEW）头部只有关闭按钮；`App.vue` 里 `detailExpanded` 在 renderer 不是 `itinerary` 时会被复位，所以这个面板永远展不开。

**改法**

- `ArtifactPanel.vue`：新增 prop `expanded?: boolean`（默认 `false`）、事件 `toggle-expand`。头部在关闭按钮左侧加和 `TripDetailPanel` 一样的按钮：未展开「展开」、展开后「显示对话」，同样的 `aria-label` / `aria-expanded` / `title`。根元素加 `expanded` class（`width: auto; max-width: none; flex: 1 1 0`）。≤860px 隐藏该按钮。样式直接沿用 `TripDetailPanel` 的 `.panel-actions` / `.panel-expand`。
- `App.vue`：`ArtifactPanel` 传 `:expanded="detailExpanded"`、`@toggle-expand="detailExpanded = !detailExpanded"`、`@close="closeDetailPanel"`。把复位条件从「renderer 不是 itinerary」改成「`detailArtifact` 为空或 `mapArtifact` 有值」。
- 地图面板（`MapPanel`）不加。

**测试**：新增 `artifactPanel.test.ts`：按钮文案随 `expanded` 切换、点击发出 `toggle-expand`、展开时根元素有 `expanded` class。

## 不做的事

- 不改后端；不动 `config/models.yaml`；不新增依赖；不碰 8000 / 5173。
- 不做展开状态的持久化。

## 测试与检查

- 前端：`npm test`、`npx vue-tsc --noEmit`、`npx vite build`（Node 在 `~/.local/node/bin`）。
- 后端不动，跳过。

## 约束

- 只在本 worktree 改；不提交、不推送；不动主检出 `/Users/xiaoxin/Developer/TripFlow` 和其他 worktree。

## 交付

回报：改了哪些文件、测试结果（数字）、哪些没验。
