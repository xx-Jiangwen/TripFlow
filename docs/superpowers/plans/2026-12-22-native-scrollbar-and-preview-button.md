# 消息区换原生滚动条 + 结果预览按钮移到标题行（2026-12-22）

> For: Codex. Author: Claude (plan). Date: 2026-12-22

基线：`main@8ecd87b`。分支 `xx-Jiangwen/feat-chat-polish-5`（worktree `trout`），在 8ecd87b 之上继续。

用户反馈两条：
1. 消息区的滚动条样式改成参考图那样——一条较宽、圆角、浅蓝灰的滑块，没有上下箭头按钮，没有细轨道。
2. 右侧中间那个带面板图标的悬浮按钮（`App.vue` 的 `.reopen-preview`，「打开结果预览」）挪到对话区右上角，和对话标题同一排靠右，不要贴着滚动条。用户已确认选「移到右上角」。

## 1. 消息区换成原生风格的滚动条（MessageList.vue）

**现状**：`.messages` 用 `scrollbar-width: none` 和 `::-webkit-scrollbar { width: 0 }` 藏掉了原生滚动条，右侧另画了一条 `.scroll-rail`：上下各一个翻页箭头按钮、一条 18px 宽的轨道、一个 6px 宽的自定义滑块，带拖动逻辑（`scrollTrack` / `overflowing` / `thumbHeight` / `thumbOffset` / `draggingThumb` / `trackHeight` / `updateScrollMetrics` / `scrollByPage` / `beginThumbDrag` / `dragThumb` / `endThumbDrag`）。

**改法**

- 删掉 `.scroll-rail` 的模板、样式和上面列的滚动条逻辑；`@scroll="updateScrollMetrics"` 一并去掉。
- 保留：`scroller` 本身、`releaseScrollPin` 及 wheel / touchmove / keydown 上的解绑（用户手动滚动后不再自动贴底）、ResizeObserver 的贴底逻辑、提问卡出现时滚到底的逻辑。
- `.messages` 改用原生滚动条，样式按参考图：
  - `overflow-y: scroll`；去掉 `scrollbar-width: none` 和 `::-webkit-scrollbar { width: 0 }`。
  - `scrollbar-width: thin`、`scrollbar-color: <滑块色> transparent`（Firefox）。
  - `::-webkit-scrollbar { width: 14px }`；`::-webkit-scrollbar-track { background: transparent }`；`::-webkit-scrollbar-thumb` 用 `border-radius: 999px`，颜色 `color-mix(in srgb, var(--app-info) 28%, var(--app-bg-content))`，hover 时加深到 45% 左右。滑块占满 14px 宽，不要加透明边框收窄。
  - `overscroll-behavior: contain` 保留。
- `.messages` 的 `role="region"`、`tabindex="0"` 保留，键盘仍可滚动。

**测试**：`messageScroll.test.ts` 去掉滚动条相关的断言（`overflowing`、滑块高度、翻页按钮、拖动），保留「新消息滚到底」「提问卡出现时滚到底」；加一条断言 `.scroll-rail` 不再渲染。

## 2. 「打开结果预览」按钮移到标题行（TopBar.vue、App.vue）

**现状**：按钮在对话视图里 `position: absolute; top: 50%; right: 30px`，显示条件是 `!conversationLoading && !detailArtifact && !mapArtifact && previewArtifact`。它从 d974c15 起就在这个位置，没有改过；用户看到它贴着滚动条，像是滚动条的一部分。

**改法**

- `TopBar.vue`：新增 prop `previewAvailable?: boolean`（默认 false）和事件 `openPreview: []`。在 `<h1>` 之后（地图关闭按钮之前）渲染一个 `icon-button`：`title` / `aria-label` 都是「打开结果预览」，图标 `PanelRightOpen`。样式沿用 TopBar 现有的 `.icon-button`。
- `App.vue`：把显示条件和点击处理传给 `TopBar`（`:preview-available="view === 'conversation' && !conversationLoading && !detailArtifact && !mapArtifact && Boolean(previewArtifact)"`、`@open-preview="reopenPreview"`）；删掉对话视图里的 `.reopen-preview` 按钮和它的两段样式。
- 窄屏（≤860px）不需要特殊处理，跟着 TopBar 走。

**测试**：给 TopBar 加用例（有现成的 shell 组件测试就并进去）：`previewAvailable` 为真时渲染按钮、点击发出 `openPreview`、为假时不渲染。

## 不做的事

- 不改后端；不动 `config/models.yaml`；不新增依赖；不碰 8000 / 5173。
- 不改滚动行为本身（贴底、解绑、提问卡滚到底）。

## 测试与检查

- 前端：`npm test`、`npx vue-tsc --noEmit`、`npx vite build`（Node 在 `~/.local/node/bin`）。
- 后端不动，跳过。

## 约束

- 只在本 worktree 改；不提交、不推送；不动主检出 `/Users/xiaoxin/Developer/TripFlow` 和其他 worktree。

## 交付

回报：改了哪些文件、测试结果（数字）、哪些没验。
