# 双月日历不再重复显示相邻月份的日期（2026-12-22）

> For: Codex. Author: Claude (plan). Date: 2026-12-22

基线：`main@74b7874`。分支 `xx-Jiangwen/feat-chat-polish-5`（worktree `trout`），在 `74b7874` 之上继续。

## 背景

用户实测截图：双月日历里选了 12月23日 到 12月31日，左边十二月的「31」是黑底，右边一月第一行的「31」也是黑底，看起来像 2027 年 1 月 31 日也被选中了。

不是选中逻辑的问题（`isSelected` / `isInRange` 比较的是完整 ISO 日期，没错），是显示重复：`DateRangeCalendar.vue` 每个面板都渲染 42 格，包含相邻月份的溢出日期；这些溢出格和本月日期一样带 `selected` / `in-range` / `today` 样式。于是同一个日期在两个面板里各出现一次：十二月面板最后一天「31」和一月面板第一行的「31」都是 2026-12-31。区间高亮也一样重复（十二月的 27–30 在一月面板第一行又灰了一遍）。

## 改法

`frontend/src/components/chat/DateRangeCalendar.vue`：

- **双月模式**（`compact` 为 false）：溢出格（`cell.inMonth === false`）渲染成不可交互的空占位——不显示数字，不带 `selected` / `in-range` / `today` / `outside` 样式，不带 `data-date`，不可聚焦，`aria-hidden="true"`。左面板尾部的下月日期已经在右面板显示，右面板头部的上月日期已经在左面板显示，所以两边都不再重复。
- 仍然渲染 42 格（6 行），只是溢出格为空：翻月时面板高度不跳。
- **单月模式**（`compact` 为 true）：保持现状，溢出日期仍然显示为灰色、可点选——这时相邻月份不在画面里，需要它们来补齐周首尾。
- 样式：占位用 `<span class="calendar-day placeholder" aria-hidden="true"></span>` 之类，`pointer-events: none`；`.calendar-day.outside` 的灰色样式留给单月模式。

## 测试

`frontend/src/components/dateRangeCalendar.test.ts`：

- 双月模式下每个 `data-date` 只出现一次：例如 `2026-12-31` 只在左面板，`2027-01-01` 只在右面板。
- 双月模式下溢出格是占位：没有 `[data-date]`、没有 `.selected` / `.in-range`；选中 12月23日–12月31日 后，带 `.selected` 的格子一共两个且都在左面板。
- 单月模式下溢出日期仍是可点的按钮。
- 现有用例（选区间、高亮中间、重开选择、清除 / 完成、宽度切换）保持通过。

## 不做的事

- 不改选中逻辑、区间逻辑、禁用规则和 `min` / `max`。
- 不改后端。
- 不动 `config/models.yaml`；不新增依赖；不碰 8000 / 5173；不提交不推送。

## 测试与检查

- 前端：`npm test`、`npx vue-tsc --noEmit`、`npx vite build`（Node 在 `~/.local/node/bin`）。
- 后端不动，跳过。
