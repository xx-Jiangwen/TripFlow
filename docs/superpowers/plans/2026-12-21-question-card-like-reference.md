# 提问卡对齐参考卡片 + 卡片出现时收起原始输入框（2026-12-21 第三轮反馈）

> For: Codex. Author: Claude (plan). Date: 2026-12-21

基线：`main@f737886`。分支 `xx-Jiangwen/feat-chat-polish-5`（worktree `trout`），在 f737886 之上继续。

参考图是 Orca 聊天里的提问卡：头部（图标 + 问题，右侧收起箭头 + 关闭）、选项（序号 + 标题 + 说明）、一行「输入你的回答」（铅笔图标）、右下角「跳过」。用户的要求：卡片出现后原始输入框要取消，因为卡片里已经有输入框。

## 1. 卡片出现时隐藏原始输入框

**现状**：`App.vue` 对话视图里 `MessageList`（含提问卡）和 `Composer` 同时显示。

**已查实**（`src/agent/resolver.py` 的 `TurnResolver.resolve`）：有待答问题时，从原始输入框发的消息会被当成该问题的答案。`route_` 开头的问题（日期、偏好、天数分配）无条件当作答案并清掉待答问题；其他问题如果文本不匹配答案格式，就按新消息处理并清掉待答问题。两个输入框并存时，用户以为在发新需求，其实是在回答卡片。

**改法**：`App.vue` 对话视图的 `Composer` 加 `v-show="!pendingQuestion"`。用 `v-show`，草稿内容不丢，卡片消失后输入框回来。首页的 `Composer` 不动。`Composer` 里的排队列表和停止按钮随 `Composer` 一起隐藏；卡片只在非忙状态出现，此时没有排队消息。

不要改后端的答案逻辑。

**测试**：`App.vue` 没有组件测试基建，不强求；`messageScroll.test.ts` 保持通过。

## 2. 提问卡对齐参考卡片

**现状**：`DecisionCard.vue` 头部只有问题和关闭；选项、输入行（`MessageSquare` 图标）、右下角「提交」。

**改法**（`DecisionCard.vue`）

- 头部：左侧加一个小图标（参考图是带问号的对话气泡，用 `@lucide/vue` 已有的 `MessageCircleQuestion`）。右侧在关闭按钮左边加「收起 / 展开」箭头按钮（`ChevronUp` / `ChevronDown`，`aria-label` 分别为「收起」和「展开」，带 `aria-expanded`）。收起时只留头部，再点恢复。
- 输入行：图标换成铅笔（`Pencil`），占位文案保持「输入你的回答」。
- 底部：右下角加「跳过」按钮（次要样式），点击等同关闭（`emit('dismiss')`）。「提交」保留为主按钮。日期类卡片（`date` / `date_range`）提交前需要确认，行为不变。
- 样式按参考图调：卡片圆角和内边距沿用现有变量；选项的序号徽标、标题、说明层级保持；「跳过」用次要按钮样式（描边或文字按钮），和「提交」区分开。
- 确认卡（`MessageList.vue` 里的 `confirm`，`free-text=false`、没有输入行）共用这个组件：收起按钮和「跳过」照常出现，「跳过」触发 `dismiss`，和现在点关闭一样。

**不做**

- 不做参考图里的回形针（TripFlow 没有附件功能）。
- 不做单击选项直接提交。路线比价一次会发几十个真实查询，误点代价大，保留「选中 → 提交」。

**测试**：`decisionCard.test.ts` 加：头部有收起按钮，点击后卡片体隐藏、再点恢复；「跳过」触发 `dismiss`；输入行图标是铅笔；日期卡片仍能通过「提交」发出答案。

## 不做的事

- 不改后端；不动 `config/models.yaml`；不新增依赖；不碰 8000 / 5173。

## 测试与检查

- 前端：`npm test`、`npx vue-tsc --noEmit`、`npx vite build`（Node 在 `~/.local/node/bin`）。
- 后端不动，跳过。

## 约束

- 只在本 worktree 改；不提交、不推送；不动主检出 `/Users/xiaoxin/Developer/TripFlow` 和其他 worktree。

## 交付

回报：改了哪些文件、测试结果（数字）、哪些没验。
