# 聊天区滚动条改成中性灰、细一些（2026-12-22）

> For: Codex. Author: Claude (plan). Date: 2026-12-22

基线：`main@b005a76`。分支 `xx-Jiangwen/feat-chat-polish-5`（worktree `trout`），在 b005a76 之上继续。

## 背景

上一轮把聊天区滚动条做成了参考图的样子：14px 宽、浅蓝（`color-mix(in srgb, var(--app-info) 28%, var(--app-bg-content))`）的实心圆角滑块。用户问它和整页设计协不协调，结论是不协调：

- **颜色**：TripFlow 的主色是青绿（`--app-brand-deep: #009273`），主按钮是深色（`--app-bg-strong: #1f1f1f`），其余是中性灰。蓝色（`--app-info: #2563eb`）只在行程面板的日期徽标和地图序号上用，聊天页没有蓝色。浅蓝滑块是聊天页唯一的蓝色元素。
- **粗细**：14px 实心滑块比页面其他元素都重。全局滚动条（`styles/tokens.css`）是 10px 轨道、约 4px 可见宽度的中性灰圆角滑块。
- **一致性**：左侧栏、插件面板等用的都是全局那一条，聊天区这条和它们不是一套。

用户选择：改成中性灰、细一些，和左侧栏、插件面板的滚动条一套，比全局略粗（约 8px 可见宽度），保留圆角、无轨道、无箭头。

## 改法

- `styles/tokens.css`：把全局滚动条滑块的颜色提成变量，例如 `--app-scrollbar-thumb: rgba(100, 100, 100, 0.35)` 和 `--app-scrollbar-thumb-hover: rgba(100, 100, 100, 0.55)`（亮暗两套主题都定义，取值和现在全局规则里的字面量一致），全局 `::-webkit-scrollbar-thumb` 改用变量。全局规则的其他部分（10px 宽、3px 透明边）不动。
- `MessageList.vue` 的 `.messages`：
  - `::-webkit-scrollbar { width: 12px }`；轨道透明。
  - 滑块：`border: 2px solid transparent`、`border-radius: 999px`、`background: var(--app-scrollbar-thumb)`、`background-clip: content-box`（可见宽度约 8px）；hover 用 `--app-scrollbar-thumb-hover`。去掉蓝色 `color-mix`。
  - Firefox 块（`@supports not selector(::-webkit-scrollbar)`）里改成 `scrollbar-width: thin`、`scrollbar-color: var(--app-scrollbar-thumb) transparent`。
  - 保留：原生滚动条、无自绘轨道和箭头、贴底与提问卡滚到底的行为。
- 其他滚动区域（侧边栏、面板）不改，只是颜色换成变量。

## 测试

- `messageScroll.test.ts` 的样式契约用例跟着更新：基础规则和 WebKit 规则里不再出现 `--app-info` / 蓝色 `color-mix`；Firefox 属性仍只在 `@supports not selector(::-webkit-scrollbar)` 块里。
- 现有用例保持通过。

## 不做的事

- 不改后端；不动 `config/models.yaml`；不新增依赖；不碰 8000 / 5173。
- 不改滚动行为，不动预览按钮。

## 测试与检查

- 前端：`npm test`、`npx vue-tsc --noEmit`、`npx vite build`（Node 在 `~/.local/node/bin`）。
- 后端不动，跳过。

## 约束

- 只在本 worktree 改；不提交、不推送；不动主检出 `/Users/xiaoxin/Developer/TripFlow` 和其他 worktree。

## 交付

回报：改了哪些文件、测试结果（数字）、哪些没验。
