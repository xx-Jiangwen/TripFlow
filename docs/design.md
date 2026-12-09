# WorkBuddy 桌面应用 设计规范（App UI Extract）

> **本版范围**：仅针对**本地安装的 WorkBuddy 桌面客户端**（macOS v5.9.3）。已移除上一版混入的官网营销站规范（1200px 容器、88px Hero 标题、玻璃导航等）——官网与应用是两套不同的视觉体系，不可混用。
>
> 参考截图：[`workbuddy-app-ui.png`](./workbuddy-app-ui.png)（同目录，取自运行中应用窗口）
> 提取日期：2026-11-10
>
> **文档用途**：第 1–11 章是设计语言与组件规范；**附录 A 是「照着这份文档把网页版 1:1 重建出来」的完整实现规格**（DOM 骨架、实测坐标、逐字文案、交互状态机、验收清单）。配套成品见 `index.html`，浅色/深色效果见 `workbuddy-web-preview.png` / `workbuddy-web-dark.png`。

---

## 0. 它长什么样（一句话）

**一个「IDE 式」的 AI 工作台**：浅灰窄侧栏（会话与导航）+ 纯白对话主区 + 底部悬浮的大圆角输入框。整体近乎无彩色、无渐变、无重阴影，靠**灰度分层、1px 细线、细线图标和极小圆角**建立层级；品牌青绿只在头像、选中态标记、加载指示等极少数位置出现。

设计关键词：`紧凑 / 高密度 / 克制 / 中性灰 / 工具感 / 无装饰`。

> 与官网的关键差异：官网是「大留白 + 超大标题 + 渐变插图 + 玻璃导航」的营销叙事；应用是「13px 正文 + 32px 控件 + 8px 圆角」的高密度生产力界面。**不要用官网的尺度来做应用风格。**

---

## 1. 来源与验证

| 来源 | 提取内容 |
| --- | --- |
| `app.asar` → `renderer/assets/*.css`（解出 150 个样式文件，约 8.2 MB） | 侧栏、会话列表、Home Composer、消息气泡、面板等真实组件规则与数值 |
| `app.asar` → `renderer/assets/tokens-Df-i-zsO.css` | 官方 `--wb-*` token：约 1920 个变量，`:root` 浅色 + `[data-theme=dark]` 深色双主题 |
| `app.asar` → `renderer/index.html` | 根字体、初始背景、骨架屏（骨架屏注释明确写着「参照真实 UI 布局」） |
| 运行中应用窗口截图 | 校验布局结构、配色观感、图标与文字层级 |
| `conversation-report.html` | 辅证深色语义色 |

**核心实测数值均来自 CSS 规则原文**，例如侧栏 `264px` 来自 `--im-conversation-list-width` 与 `contexts-*.css` 的 `width:264px;max-width:264px`；输入框 `24px` 圆角与阴影来自 `.wb-home-composer__input-slot`。

---

## 2. 窗口骨架与布局

```
┌──────────────────────────────────────────────────────────────┐
│ titlebar 38px   🚦  │  侧栏顶部：Logo/版本 / 发现应用      │  任务标题 + 搜索/分享/面板 │
├──────────────┬───────────────────────────────────────────────┤
│              │  主内容区（纯白）                              │
│ 侧栏 264px   │  · 用户消息：右对齐浅灰胶囊                   │
│ #f7f7f7      │  · AI 回复：头像 + 名称 + 耗时 + 步骤文本     │
│              │  · 引用块 / 灰字说明 / 状态图标               │
│ 导航 / 任务  │                                               │
│ 列表 / 空间  │  ┌─────────────────────────────────────────┐  │
│              │  │ 悬浮输入框  24px 圆角  1px 边框 + 软阴影 │  │
│ 底部用户信息 │  │ placeholder / + / 权限 / 模型 / 麦克风/发送│  │
├──────────────┴───────────────────────────────────────────────┤
│ statusbar 22px        「内容由 AI 生成，请核实重要信息」      │
└──────────────────────────────────────────────────────────────┘
```

| 尺寸 | 值 | 出处 |
| --- | --- | --- |
| 侧栏宽 | `264px`（`max-width:264px`，骨架屏近似值 220px） | `--im-conversation-list-width`、`contexts-*.css` |
| 右侧详情/抽屉面板 | `264px` | `.claw-sidebar-drawer`、`--sidebar-next-sidebar-content-min-width:248px` |
| Titlebar 高 | `38px` | 骨架屏 `--sk-titlebar-h` |
| Statusbar 高 | `22px` | 骨架屏 `--sk-statusbar-h` |
| 顶部导航条 | `36–40px` | `--sidebar-next-top-rail-height` |
| 主区最大内容宽 | 约 `780px`（输入框左右留白后居中） | 截图测量 |
| 输入框最大高 | `320px`（可编辑区 `max-height:252px`） | `.wb-home-composer__input-slot` |
| 侧栏展开动效 | `.2s` / `cubic-bezier(.2,0,0,1)` | `--wb-sidebar-motion-*` |

---

## 3. 分区细节

### 3.1 左侧栏（`#f7f7f7`）
- **顶部**：macOS 红黄绿窗口按钮；`WorkBuddy` 文字标 + `V5.9.3` 小字；「发现应用」带下拉箭头的胶囊按钮。
- **主导航**（线性图标 + 13px 文字，行高 32px）：新建任务 / 助理 `BETA` / 专家·技能·连接器 / 定时任务 / 资料库 / 更多。
- **分组标题**：`任务 (9)`、`空间 (0)`，11–12px 浅灰，字母间距略宽。
- **会话项**：单行 13px，右侧 11px 相对时间；当前项为浅灰圆角高亮块（约 8px 圆角）+ 右侧青绿色状态小图标；下方「查看更多 (4)」。
- **底部**：圆形品牌头像 + 用户名，右侧通知/消息线性图标。
- 侧栏背景 token：`--wb-sidebar-bg: var(--wb-palette-gray-2)` = `#f7f7f7`（深色 `#1f1f1f`）；右边框 `--wb-sidebar-border` = `#ebebeb`。

### 3.2 主内容区（纯白）
- **顶部条**：当前任务名（14px 常规偏中），右侧 3 个线性图标（搜索 / 分享 / 侧栏切换），无边框无底色。
- **用户消息**：右对齐的浅灰胶囊（约 `#f2f2f2`、16px 圆角、8px 12px 内距），**无头像、无描边、无阴影**。
- **AI 回复**：左侧 20–24px 深色圆形品牌头像 → 「WorkBuddy」14px → 「已处理 22s」12px 灰字；正文 13–14px；过程文本用更浅的灰，配极小的线性状态图标；引用块用 1px 左侧竖线 + 浅灰文字。
- **留白策略**：消息流与输入框之间是大块空白，内容垂直方向不铺满；输入区固定在视口底部附近。

### 3.3 底部输入区（辨识度最高的组件）
`.wb-home-composer__input-slot` 实测：

```css
.wb-home-composer__input-slot {
  border-radius: 24px;
  min-height: 50px;
  padding: 2px 2px 4px;
  background: var(--wb-bg-input-slot-gradient);   /* linear-gradient(180deg,#f0f0f0,#f5f5f5) 的浅灰插槽 */
  /* 内层 .cr-input-box__main */
  border-radius: 24px;
  border: 1px solid var(--wb-color-border-primary, #e6e6e6);
  box-shadow: 0 16px 32px -8px rgba(0,0,0,.03), 0 2px 4px -4px rgba(0,0,0,.06);
}
```

- placeholder：`今天帮你做些什么？@ 添加上下文，/调用技能与指令` —— 14px 浅灰，`@` 与 `/` 是可交互提示。
- 底部工具栏：左侧 `+`（圆形按钮）、「默认权限 ⌄」、彩色功能图标；右侧圆形加载/状态点、`Hy4 ⌄` 模型选择、麦克风、**黑色实心圆形发送/停止按钮**（唯一的高对比实心元素）。
- 图标按钮统一 `border-radius:50%`，尺寸 28–32px。
- 最底部：`内容由 AI 生成，请核实重要信息` 11px 极浅灰居中。

### 3.4 快捷标签（Home 首屏）
`.quick-actions__item` / `.wb-home-composer__chip`：

| 属性 | 值 |
| --- | --- |
| 高度 | `32px` |
| 圆角 | `100px`（胶囊）/ 另一变体 `8px` |
| 边框 | `0.5px solid #dedede` |
| 背景 | `#f7f7f7`（`--wb-palette-gray-2`），hover `#f2f2f2` |
| 文字 | `14px / 400`，`padding: 0 12px`，`gap: 4px` |
| 选中 | 深色底（`#1f1f1f`）+ 白字、无边框无阴影 |

---

## 4. 色彩（应用专属）

### 4.1 浅色主题（默认，IDE Light）

| 角色 | 值 | 说明 |
| --- | --- | --- |
| 主内容底 | `#ffffff` | `--wb-bg-primary` |
| 侧栏底 | `#f7f7f7` | `--wb-sidebar-bg` / `--wb-palette-gray-2` |
| 页面灰底 / Home | `#f2f2f2` | `--wb-home-bg-primary` |
| 悬停 / 选中底 | `#f2f2f2` → `#ebebeb` | `--wb-bg-hover` / `--wb-bg-item-selected: #f4f5f5` |
| 卡片底 | `#ffffff`，强卡 `#f5f5f5` | |
| 边框 | `#e6e6e6`（主）/ `#ebebeb`（次）/ `#dedede`（实线） | 统一 1px，弱分隔用 4–8% 黑叠加 |
| 主文字 | `#000000` | 实际观感 `#1a1a1a`–`#3b3b3b` |
| 次文字 | `rgba(0,0,0,.7)` → `#5d5d5d` | |
| 弱文字 / 时间 | `rgba(0,0,0,.5)` → `#8a9099` | placeholder `#8a9099` |
| 禁用 | `rgba(0,0,0,.3)` | |
| 品牌强调 | `#00c29a` | 仅：头像、选中态标记、加载指示、进度条 |
| 品牌文字 / 按下 | `#009273` | |
| 品牌浅底 | `#dff7f2` / `#00c29a1f` | |
| 链接蓝 | `#0052d9`（默认链接 `#1470b4`） | |
| 成功 / 警告 / 错误 / 信息 | `#0cbf5b` / `#ff7800` / `#f64041` / `#2563eb` | 软底 `#e8f5e9` / `#fff8e6` / `#fef2f2` / `#eff6ff` |

**灰阶阶梯**：`#fafafa` `#f7f7f7` `#f2f2f2` `#ebebeb` `#e6e6e6`（浅色）；`#141414` `#1f1f1f` `#242424` `#292929` `#3a3a3a`（深色）。

### 4.2 深色主题（等价一等公民）
`[data-theme=dark]` / `.vscode-dark`：页面 `#1f1f1f`、侧栏 `#1f1f1f`、卡片 `#242424`、次级面 `#292929`、主文字 `#fff`、次文字 `rgba(255,255,255,.65)`；边框改为白色 8–14% 叠加；**品牌色提亮为 `#4cf0ce`**（hover `#22cba8`），并非简单反色。

> 应用默认主题是 IDE Light，且**皮肤与系统明暗解耦**（`index.html` 注释明确说明背景兜底刻意不跟随 `prefers-color-scheme`，避免骨架屏到主题 CSS 生效之间闪一帧深色）。

---

## 5. 字体与信息密度

```css
/* index.html 根定义（原文） */
body {
  font-family: var(--vscode-font-family, "PingFang SC", -apple-system,
               BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", sans-serif);
  font-size: var(--vscode-font-size, 13px);
  color: var(--vscode-editor-foreground, #3b3b3b);
  -webkit-font-smoothing: antialiased;
}
body[data-vscode-theme-name="IDE Light"] {
  --vscode-font-size: 13px;
  --vscode-editor-font-family: Menlo, Monaco, "Courier New", monospace;
  --vscode-editor-font-size: 14px;
}
```

- **基准 13px**（不是官网的 14/16px）。字号阶梯 `8/10/11/12/13/14/16/18/20/24/28/32 px`；行高 `16/18/20/22/24/28/32/40 px`。
- 常用：导航/会话 13px、正文 13–14px、说明 12px、分组/时间 11px、状态栏 11px。
- 字重 `400`（默认）/ `500` / `600`（标题与强调）/ `700`（数字）。**标题不加粗到 700+**。
- 代码：`ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace`，13px。
- 滚动条：`10px` 宽，thumb `rgba(100,100,100,.4)`，hover `.7`，active `rgba(0,0,0,.6)`；部分面板内滚动条收窄为 `6px`、圆角 `999px`。

---

## 6. 形状、边框、阴影（应用尺度）

| Token | 值 | 应用位置 |
| --- | --- | --- |
| `--wb-radius-xs/sm/md/lg/xl/2xl/3xl/4xl/full` | `2/4/6/8/12/16/20/24/9999 px` | 全组件 |
| 导航项 / 列表项 | `8px` | 侧栏选中高亮 |
| 按钮（中） | `8px`，小 `6px`，大 `12px`，pill `9999px` | |
| 输入框（通用） | `8px`（large `12px`）；**主对话输入框 `24px`** | 例外，属于「悬浮卡片」 |
| 消息气泡 | `16px`（`padding: 8px 12px`） | |
| 快捷标签 | `100px` 胶囊 或 `8px` | |
| 图标按钮 / 头像 / 发送键 | `50%` | |
| 卡片 / 弹窗 / Popover | `12px` / `24px` / `16px` | |
| 卡片软阴影 | `0 16px 32px -8px rgba(0,0,0,.03)`；主区 `+ 0 2px 4px -4px rgba(0,0,0,.06)` | 输入框、悬浮卡 |
| 阴影阶梯 | `0 1px 2px 8%` → `0 2px 8px 12%` → `0 4px 16px 16%` → `0 8px 32px 20%` | |
| 焦点环 | `0 0 0 2px rgba(26,121,255,.10)` | |

**观感**：几乎看不到阴影；卡片多靠 1px 边框 + 底色差分层。输入框是界面里唯一「浮起来」的物件。

---

## 7. 组件规范速查（应用实测）

| 组件 | 规格 |
| --- | --- |
| 导航项 | 32px 行高、13px/400、线性 16px 图标、gap 8px、hover 浅灰底、选中 8px 圆角灰块 |
| 会话列表项 | 单行省略、13px、右侧 11px 时间灰字、选中态浅灰 + 品牌色状态点 |
| 主按钮 | 品牌绿 `#00c29a` 白字 / 8px 圆角 / 32px 高 / 14px·500；hover `#40d1b3`；次按钮白底 + `#e6e6e6` 1px 边框 |
| 发送按钮 | 黑色实心圆（约 32px）、白色线性图标，唯一高对比实心元素 |
| 输入框（通用） | 白底、`#e6e6e6` 1px、8px 圆角、14px、placeholder `#8a9099` |
| 主对话输入框 | 24px 圆角、min-height 50px、1px `#e6e6e6`、浅灰渐变插槽底、`0 16px 32px -8px` 软阴影、最大 320px |
| 用户消息气泡 | 浅灰 `#f2f2f2`、16px 圆角、`8px 12px`、右对齐、无头像 |
| AI 回复 | 20–24px 深色圆头像 + 14px 名称 + 12px 耗时；步骤文本浅灰 + 线性图标；引用块 1px 左竖线 |
| 标签 / Chip | 32px 高、胶囊、0.5px `#dedede`、`#f7f7f7` 底、14px、padding 0 12px；选中反白 |
| 弹窗 | 24px 圆角、遮罩 `rgba(0,0,0,.4)` + `blur(6px)`、宽度 480/640/960px |
| 消息 Toast | 12px 圆角，加载图标品牌绿 `#00c29a`、成功 `#059465`、错误 `#c64751` |
| Tooltip | 8px 圆角、最大宽 320px、z-index 10200 |

---

## 8. 动效

应用内动效**比官网更短、更克制**：

```css
--wb-motion-duration-instant: .1s;
--wb-motion-duration-fast:    .15s;
--wb-motion-duration-base:    .2s;
--wb-motion-duration-gentle:  .3s;
--wb-motion-duration-slow:    .4s;
--wb-motion-easing-standard:    cubic-bezier(.4, 0, .2, 1);
--wb-motion-easing-decelerate:  cubic-bezier(0, 0, .2, 1);   /* 入场 */
--wb-motion-easing-accelerate:  cubic-bezier(.4, 0, 1, 1);   /* 出场 */
--wb-motion-easing-emphasized:  cubic-bezier(.2, 0, 0, 1);   /* 侧栏展开 */
```

- 侧栏展开 `.2s`，`grid-template-columns` 过渡 `.22s cubic-bezier(.2,0,0,1)`；面板 `.3s cubic-bezier(.4,0,.2,1)`。
- 组件 hover 统一 `.15s`（chip 原文 `transition: all .15s`）；抽屉入场 `.28s` / 出场 `.22s`。
- 骨架屏 shimmer `rgba(0,0,0,.04)`；加载 spinner `.7s`；卡片骨架 `1.4s ease-in-out`。
- **没有**官网那种 1.15s 大位移 + blur 的入场动画——应用里动效只服务于状态切换。

---

## 9. 可直接复制的主题变量（应用语义）

```css
:root {
  /* App chrome */
  --app-titlebar-h: 38px;
  --app-statusbar-h: 22px;
  --app-sidebar-w: 264px;
  --app-detail-w: 264px;
  --app-content-max: 780px;

  /* Surfaces */
  --app-bg-content: #ffffff;
  --app-bg-sidebar: #f7f7f7;
  --app-bg-page: #f2f2f2;
  --app-bg-hover: #f2f2f2;
  --app-bg-selected: #f4f5f5;
  --app-bg-card: #ffffff;
  --app-bg-bubble: #f2f2f2;
  --app-bg-input-slot: linear-gradient(180deg, #f0f0f0 0%, #f5f5f5 100%);

  /* Text */
  --app-text-primary: #1a1a1a;
  --app-text-secondary: #5d5d5d;
  --app-text-tertiary: #8a9099;
  --app-text-disabled: rgba(0,0,0,.3);
  --app-text-inverse: #ffffff;

  /* Line */
  --app-border: #e6e6e6;
  --app-border-subtle: #ebebeb;
  --app-border-solid: #dedede;
  --app-focus-ring: 0 0 0 2px rgba(26,121,255,.10);

  /* Brand — 只做点缀 */
  --app-brand: #00c29a;
  --app-brand-hover: #40d1b3;
  --app-brand-deep: #009273;
  --app-brand-soft: #dff7f2;
  --app-link: #0052d9;
  --app-success: #0cbf5b;
  --app-warning: #ff7800;
  --app-error: #f64041;
  --app-info: #2563eb;

  /* Geometry (应用尺度，非官网尺度) */
  --app-radius-sm: 4px;
  --app-radius-md: 6px;
  --app-radius-lg: 8px;
  --app-radius-xl: 12px;
  --app-radius-2xl: 16px;
  --app-radius-3xl: 20px;
  --app-radius-4xl: 24px;
  --app-radius-pill: 9999px;
  --app-control-h: 32px;
  --app-space-1: 2px;  --app-space-2: 4px;  --app-space-3: 8px;
  --app-space-4: 12px; --app-space-5: 16px; --app-space-6: 20px;
  --app-space-7: 24px; --app-space-8: 32px;

  /* Elevation */
  --app-shadow-sm: 0 1px 2px rgba(0,0,0,.08);
  --app-shadow-md: 0 2px 8px rgba(0,0,0,.12);
  --app-shadow-lg: 0 4px 16px rgba(0,0,0,.16);
  --app-shadow-float: 0 16px 32px -8px rgba(0,0,0,.03), 0 2px 4px -4px rgba(0,0,0,.06);

  /* Motion */
  --app-dur-fast: .15s;
  --app-dur-base: .2s;
  --app-ease: cubic-bezier(.4, 0, .2, 1);
  --app-ease-decelerate: cubic-bezier(0, 0, .2, 1);

  --app-font: "PingFang SC", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", sans-serif;
  --app-font-size: 13px;
  --app-font-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}

[data-theme="dark"] {
  --app-bg-content: #1f1f1f;
  --app-bg-sidebar: #1f1f1f;
  --app-bg-page: #141414;
  --app-bg-hover: rgba(255,255,255,.06);
  --app-bg-selected: #292929;
  --app-bg-card: #242424;
  --app-bg-bubble: #292929;
  --app-bg-input-slot: #292929;
  --app-text-primary: #ffffff;
  --app-text-secondary: rgba(255,255,255,.65);
  --app-text-tertiary: #727882;
  --app-border: rgba(255,255,255,.14);
  --app-border-subtle: rgba(255,255,255,.08);
  --app-brand: #4cf0ce;
  --app-brand-hover: #22cba8;
  --app-brand-deep: #7cf0d8;
  --app-brand-soft: #0e2520;
  --app-link: #4d80ef;
  --app-shadow-float: 0 16px 32px -8px rgba(0,0,0,.3);
}
```

---

## 10. Do / Don't（复刻这套风格时）

**Do**
- 13px 基准字号、32px 控件高、8px 常规圆角、`4/8/12/16/24px` 间距——保持桌面工具的高密度。
- 用 `#fff / #f7f7f7 / #f2f2f2` 三级灰底 + 1px `#e6e6e6` 边框分层。
- 全线性单色图标（16px、等线宽、圆角端点），默认灰，激活才上品牌色。
- 品牌绿只出现在头像、选中态、加载与发送等关键动作；其余一律黑白灰。
- 输入框做成「悬浮卡片」：24px 圆角 + 1px 边框 + 极软阴影 + 底部工具栏。
- 明暗双主题通过变量切换，深色下品牌色必须提亮。

**Don't**
- 不要用官网的 88px/60px 大标题、1200px 容器、96px 区块间距、玻璃拟态导航。
- 不要大面积渐变、彩色背景块、玻璃拟态或重投影。
- 不要给每个卡片加阴影；不要 700+ 粗标题；不要用圆润粗体图标。
- 不要把用户消息做成带阴影的彩色气泡（它是朴素的浅灰胶囊）。
- 不要让品牌绿铺满按钮以外的区域。

**若目标是「做一个网站」**：保留上述视觉语言（灰阶分层、13–14px 密度、8px 圆角、线性图标、克制品牌色），但把固定 264px 侧栏改为可折叠的响应式抽屉，把 24px 悬浮输入框改为文档流中的固定底部栏，并放宽正文行高到 1.6 以适应 Web 阅读——这是从「桌面工具」迁移到「网页」时唯一需要调整的尺度。

---

## 11. 与官网规范对照（防混淆）

| 维度 | 桌面应用（本文档） | 官网营销站（已弃用） |
| --- | --- | --- |
| 布局 | 固定侧栏 264px + 对话主区 | 1200px 居中容器 + gutter 120px |
| 基准字号 | 13px | 14–16px，Hero 88px |
| 圆角 | 6/8/12/24px，输入框 24px | 16/20px 面板，pill 胶囊 |
| 标题 | 14px 常规，几乎不放大 | 60px/400、52px、88px/500 |
| 色彩 | 黑白灰为主，品牌绿点缀 | 白底 + 青绿渐变插图 + 柔光 |
| 导航 | 不透明窄侧栏 | 64px 玻璃拟态顶栏 |
| 动效 | .1–.3s 状态过渡 | 1.15s 位移+模糊入场、5.5s 呼吸 |
| 主题 | 皮肤与系统明暗解耦，默认 IDE Light | 跟随站点明暗 + 性能分级降级 |

---

# 附录 A：网页版 1:1 还原规格（Web Replica Spec）

> 本附录的唯一目标：**拿到这一份文档，不打开 `index.html`，也能重建出同一个网页**。
> 参考视口 `1249 × 848`（即应用窗口截图的尺寸）；所有坐标均为 `getBoundingClientRect()` 实测值，单位 px。

## A.1 目标与边界

| 项 | 规定 |
| --- | --- |
| 复刻对象 | 本地 WorkBuddy 桌面客户端 v5.9.3 窗口，即 `workbuddy-app-ui.png` 这一屏 |
| 交付形态 | 单文件 `index.html`：内联 `<style>` + 内联 `<script>` + 内联 SVG symbol sprite，**零外部依赖**，直接 `file://` 打开可运行 |
| 尺度原则 | **照抄应用尺度，不做网页适配换算**：13px 基准字、32–34px 控件、6/8px 常规圆角、4/8/12px 间距。上一轮提到的「网页应放大到 15–16px / 40–44px 触控」在本项目中**不适用** |
| 唯一例外 | `<860px` 时侧栏改抽屉；此为浏览器必需，不算破坏 1:1 |
| 后端 | 无。发送后由本地脚本模拟回复，接真实模型时替换 `send()` 内的模拟流程 |
| 明确禁止 | 官网的 1200px 容器、88px Hero、玻璃拟态导航、大面积渐变、彩色背景块、重投影、700+ 粗标题 |

## A.2 DOM 骨架（照此建树）

```
div.app#app                          grid: 264px | 1fr, height:100dvh, overflow:hidden
├─ svg.sprite                        所有 <symbol> 图标定义，position:absolute;width:0;height:0
├─ aside.sidebar#sidebar             background:#f7f7f7; border-right:1px #ebebeb; overflow:hidden
│  └─ div.sidebar__inner             固定 width:264px（收起时防挤压），flex column, height:100%
│     ├─ div.sidebar__titlebar        flex:0 0 38px
│     │  ├─ div.traffic               3× span.traffic__dot（#ff5f57 / #febc2e / #28c840），12px 圆，gap 8px
│     │  └─ div.sidebar__titlebar-actions   3 个 .icon-btn：面板 / 搜索 / 漏斗
│     ├─ div.sidebar__brand          padding:10px 16px 16px；左侧名称+V5.9.3，右侧「发现应用」胶囊
│     ├─ nav.nav                      6 个 button.nav__item，height:34px
│     ├─ div.sidebar__scroll         flex:1; min-height:0; overflow-y:auto; padding:4px 10px 10px
│     │  ├─ section.group            标题「任务 (9)」→ ul#convList → button.more-link「查看更多 (4)」
│     │  └─ section.group            标题「空间 (0)」→ div.empty「暂无任务」
│     └─ div.sidebar__footer         flex:0 0 52px；品牌头像 + 小新 + 铃铛 + 消息
├─ main.main                         flex column; background:#fff
│  ├─ header.main__titlebar          flex:0 0 38px; padding:0 20px 0 24px
│  │  ├─ button.mobile-menu          仅 <860px 显示
│  │  ├─ div.main__title#chatTitle    14px/600，单行省略
│  │  ├─ div.search-wrap#searchWrap  默认 display:none，含 input#searchInput
│  │  └─ div.main__actions           3 个 .icon-btn：搜索 / 分享 / 侧栏
│  ├─ div.conversation#conversation  flex:1; min-height:0; overflow-y:auto; padding:44px 0 24px
│  │  └─ div.conversation__inner#messages   width:min(784px,100%-48px); margin:auto; padding:0 18px
│  └─ div.composer-region            flex:0 0 auto; padding-bottom:14px
│     ├─ div.composer                24px 圆角 / padding:2px / 渐变 slot 底 / 软阴影
│     │  └─ div.composer__box        22px 圆角 / 1px 边框 / 白底 / min-height:129px / flex column
│     │     ├─ div.composer__input    flex:1; min-height:40px; position:relative
│     │     │  ├─ div.phantom#phantom        富文本 placeholder（输入为空时显示）
│     │     │  ├─ textarea#composerInput     自适应高度，max-height:252px
│     │     │  └─ div#attachments
│     │     └─ div.composer__toolbar  height:32px; margin-top:14px; 左右两组
│     └─ div.disclaimer              height:22px; margin-top:2px; 11px 居中
├─ div.scrim#scrim                 移动端抽屉遮罩，默认 display:none
├─ div.pop#pop                      浮层菜单，position:fixed; z-index:200; 默认 display:none
└─ div.toast#toast                  position:fixed; 底部居中; 默认 opacity:0
```

## A.3 实测坐标与关键数值（1249×848）

| 元素 | `[x, y, w, h]` | 说明 |
| --- | --- | --- |
| `.sidebar` | `[0, 0, 264, 848]` | 侧栏满高 |
| `.main__titlebar` | `[264, 0, 985, 38]` | 主区顶栏 |
| `.composer` | `[365, 677, 784, 133]` | **与原截图 y=677 / h=133 精确对齐** |
| `.disclaimer` | `[264, 812, 985, 22]` | 文字视觉中心 y≈823 |
| `.conv`（首项） | `[10, 352, 244, 34]` | 会话行高 34px |
| `.ai-avatar` | `[383, 166, 24, 24]` | AI 圆形头像 |
| `.msg-user__bubble` | `[877, 82, 254, 36]` | 右对齐浅灰胶囊 |
| 视口 | `[1249, 848]` | 参考尺寸 |

其他：`getComputedStyle(.composer).borderTopLeftRadius = 24px`；`body` 基准 `13px`；侧栏 `rgb(247,247,247)`、主区 `rgb(255,255,255)`。

**底部排布公式**（照抄即可复现 y=677）：
`848 − padding-bottom 14 − disclaimer 22 − margin-top 2 − composer 133 = 677`。

## A.4 关键 CSS 规格

变量表**直接使用第 9 章的 `:root` / `[data-theme="dark"]` 变量块**，无需改动。以下为骨架规则：

```css
/* 布局：整页不滚，只有侧栏列表与对话流各自滚 */
.app { display:grid; grid-template-columns:var(--app-sidebar-w) minmax(0,1fr);
       height:100dvh; overflow:hidden;
       transition:grid-template-columns .22s var(--app-ease-emphasized); }
.app.is-collapsed { grid-template-columns:0 minmax(0,1fr); }
.app.is-collapsed .sidebar { border-right-color:transparent; }
.sidebar__inner { width:var(--app-sidebar-w); height:100%; display:flex; flex-direction:column; }
.sidebar__scroll { flex:1; min-height:0; overflow-y:auto; padding:4px 10px 10px; }
.main { display:flex; flex-direction:column; min-width:0; background:var(--app-bg-content); }
.conversation { flex:1; min-height:0; overflow-y:auto; padding:44px 0 24px; }
.conversation__inner { width:min(var(--app-content-max),calc(100% - 48px)); margin:0 auto; padding:0 18px; }
.composer-region { flex:0 0 auto; padding-bottom:14px; }

/* 输入框：外层渐变 slot + 内层白卡（界面里唯一「浮起来」的物件） */
.composer { width:min(var(--app-content-max),calc(100% - 48px)); margin:0 auto;
            border-radius:24px; padding:2px;
            background:var(--app-bg-input-slot); box-shadow:var(--app-shadow-float); }
.composer__box { border-radius:22px; border:1px solid var(--app-border);
                 background:var(--app-bg-content); padding:20px 18px 12px;
                 min-height:129px; display:flex; flex-direction:column; }
.composer__input textarea { width:100%; height:40px; max-height:252px; resize:none;
                            border:0; outline:0; padding:0; background:transparent;
                            font:14px/22px var(--app-font); color:var(--app-text-primary); }
.phantom { position:absolute; inset:0 auto auto 0; font-size:14px; line-height:22px;
           color:var(--app-text-tertiary); pointer-events:none; }
.composer__toolbar { display:flex; align-items:center; justify-content:space-between;
                     height:32px; margin-top:14px; gap:8px; }
.icon-btn { width:28px; height:28px; border-radius:50%; display:grid; place-items:center;
            color:var(--app-text-tertiary); transition:background .15s var(--app-ease); }
.send-btn { width:30px; height:30px; border-radius:50%; background:var(--app-bg-strong);
            color:var(--app-text-inverse); display:grid; place-items:center; }

/* 消息流 */
.msg-user { display:flex; justify-content:flex-end; margin-bottom:48px; }
.msg-user__bubble { background:var(--app-bg-bubble); border-radius:16px; padding:8px 12px;
                    font-size:13px; line-height:20px; max-width:100%; }
.ai-meta     { font-size:12px; color:var(--app-text-tertiary); margin:14px 0 0; }
.ai-section  { font-size:13px; color:var(--app-text-tertiary); margin:18px 0 0; }
.ai-body     { font-size:13px; line-height:22px; margin:18px 0 0; }
.ai-step     { display:flex; gap:8px; font-size:13px; color:var(--app-text-tertiary); margin:22px 0 0; }
.ai-quote    { border-left:1px solid var(--app-border); padding-left:12px;
               font-size:12px; color:var(--app-text-disabled); margin:20px 0 0; }
.nav__item, .conv { border-radius:8px; font-size:13px; padding:0 10px; }
.nav__item { height:34px; }  .conv { height:34px; }

/* 应用内滚动条 */
::-webkit-scrollbar { width:10px; height:10px; }
::-webkit-scrollbar-thumb { background:rgba(100,100,100,.35); border-radius:999px;
                            border:3px solid transparent; background-clip:content-box; }
```

`--app-content-max` 在成品中取 **784px**（第 9 章写的是 780px，实测微调 4px）。

## A.5 图标规格

- 统一内联 `<svg class="icon"><use href="#id"></use></svg>`，`16×16`，`fill:none`、`stroke:currentColor`、`stroke-width:1.6`、`stroke-linecap/linejoin:round`；变体 `.icon--12/14/18`。
- symbol id 清单：`i-panel` `i-panel-right` `i-search` `i-filter` `i-plus` `i-chevron` `i-sparkle` `i-expert` `i-clock` `i-book` `i-more` `i-bell` `i-chat` `i-share` `i-mic` `i-send` `i-stop` `i-shield` `i-check` `i-copy` `i-up` `i-down` `i-menu` `i-sun` `i-moon` `i-file` `i-folder` `i-x`。
- 两处**非 sprite** 特例：
  - 用户头像：40×40 圆，渐变 `#0EC8A9 → #01C886`，内嵌白色虚线圆环 + 小白点。
  - AI 头像：24×24 圆 `#232536`，内嵌白色虚线圆环 + 小白点。
  - 工具栏技能图标：蓝绿渐变 `#3b82f6 → #00c29a` 双波浪线。
- 发送键图标为向上箭头（`.icon--send`），生成中切换为白色实心方块（`.icon--stop`）。

## A.6 逐字文案（还原时不要改字）

| 位置 | 文案 |
| --- | --- |
| 品牌 | `WorkBuddy` / `V5.9.3` / `发现应用` |
| 导航 | `新建任务` / `助理` + `BETA` / `专家·技能·连接器` / `定时任务` / `资料库` / `更多` |
| 分组 | `任务 (9)` / `空间 (0)` / `暂无任务` / `查看更多 (4)` |
| 会话 1–5 | `提取workbuddy应用设计风格文档` / `规划12月1日出发的墨尔本旅…`（19小时前）/ `查询成都到北京航班`（20小时前）/ `调研GitHub上轻量及类似项目`（昨天）/ `解析微信文章并写入Obsidian…`（5天前） |
| 隐藏 4 项 | `整理季度汇报要点`（6天前）/ `生成产品发布会 PPT`（1周前）/ `批量重命名设计稿`（2周前）/ `分析上月销售数据`（3周前） |
| 底部用户 | `小新` |
| 任务标题 | `提取workbuddy应用设计风格文档` |
| 用户气泡 | `继续 刚刚重新设置了权限 需要重启一下` |
| AI 名称 / 耗时 | `WorkBuddy` / `已处理 22s` |
| AI 段落 | `继续处理任务过程` |
| AI 正文 | `不用重启主应用（那会中断当前会话）。截图工具是独立进程，权限重置后新进程即可生效，我直接重试；同时继续解析已导出的应用样式。` |
| AI 步骤 | `容错解析应用入口 HTML` |
| AI 引用 | `固定工作目录，文件读写更稳定` |
| 输入框 placeholder | `今天帮你做些什么？ @ 添加上下文，/调用技能与指令`（`@` 与 `/` 用 `<em>` 略深一档） |
| 工具栏 | `默认权限 ⌄` / `Hy4 ⌄` |
| 免责声明 | `内容由 AI 生成，请核实重要信息` |
| Home 首屏 | `今天帮你做些什么？` / `从一个想法开始，或者选择下面的快捷任务`；chips：`写一份文档` `做一份 PPT` `分析表格数据` `生成图片` `深度研究` `搭建网页` |

## A.7 交互状态机

**State**：`currentId`（当前会话 id）、`isHome`（Home 首屏布尔）、`state.{permission, model, theme, chip}`、`busyTimer`（模拟回复定时器数组）、`popAnchor`（当前菜单锚点）、`toastTimer`。

**函数清单与职责**：

| 函数 | 职责 |
| --- | --- |
| `esc(s)` | HTML 转义 |
| `aiHTML(m)` | 渲染单条 AI 消息：头像+名称 → meta → section → body → steps → quote → hover 操作条 |
| `renderMessages()` | Home 视图或当前会话全量渲染 |
| `renderConvList()` | 会话列表（含搜索过滤）；隐藏项需过滤掉已进入 `conversations` 的 id，避免重复渲染 |
| `selectConversation(id)` | 切换会话、更新标题、滚到底、关抽屉；隐藏项首次点击时补齐 messages 并追加 |
| `newTask()` | `isHome=true`、标题改「新建任务」、渲染 Home、聚焦输入框 |
| `syncInput()` | textarea 自适应高度（≤252px）、控制 `.phantom` 显隐 |
| `send()` | 空值聚焦；Home 时先建会话；追加用户气泡 → 追加 AI 占位 → 启动模拟回复 |
| `stopGenerating()` | 清定时器、AI meta 改「已停止」 |
| `openPop(key, anchor)` | 按 `menus` 配置生成菜单，按锚点 `getBoundingClientRect` 定位，越界时上翻/左移 |
| `handlePopItem(btn)` | 更新权限/模型标签、执行 `theme` / `toast:` / `attach:` 动作 |
| `toggleTheme()` | 切换 `document.documentElement.dataset.theme`，写 `localStorage['wb-theme']` |
| `toggleSidebar()` | 桌面切 `.is-collapsed`；移动端切 `.is-drawer-open` + `.scrim` |
| `toggleSearch()` | 展开 `#searchWrap` 并聚焦，关闭时清空重渲染 |
| `showToast(msg)` | 2.2s 自动消失 |

**发送后的模拟回复时序**（`send()` 内）：
1. `t=0`：追加用户气泡；追加 AI 消息 `{meta:'正在处理…'}`，`setBusy(true)`（发送键变停止方块）。
2. `t=650ms`：push 步骤 `解析任务上下文`，重渲染。
3. `t=1600ms`：`meta='已处理 2s'`，填 body（说明这是本地演示回复）、push 步骤 `整理输出`、填 quote，`setBusy(false)`。
4. 全程 `scrollTop = scrollHeight`。

**事件**：`document` 上一个 `click` 委托（依次处理 `[data-pop]` → `[data-pop-item]` → 点击外部关菜单 → `[data-conv]` → `[data-chip]` → `[data-msg-action]` → `[data-action]`）；`input` 事件 `syncInput`；`keydown`：`Enter` 发送 / `Shift+Enter` 换行 / `Esc` 关菜单与抽屉 / `⌘或Ctrl+J` 切主题 / `⌘或Ctrl+N` 新建任务；`resize` 时关闭抽屉与菜单。

**下拉菜单配置**：`permission`（默认权限 / 允许读写文件 / 仅只读 / 每次询问）、`model`（Hy4 / DeepSeek V3 / Claude Sonnet / GPT-4o）、`filter`、`discover`、`more`（含「切换深色 / 浅色主题」）、`attach`、`user`、`notify`、`message`、`assistant`、`expert`、`cron`、`library`。

## A.8 主题

- 默认 `data-theme="light"`，**刻意不跟随 `prefers-color-scheme`**（与应用一致，避免首屏闪一帧深色）；仅从 `localStorage['wb-theme']` 读取用户手动选择。
- 切换时只覆盖第 9 章 `[data-theme="dark"]` 里的语义变量，不改任何布局尺寸。
- 深色必做：页面/侧栏 `#1f1f1f`、卡片 `#242424`、主文字 `#fff`、边框改白色 8–14% 叠加、**品牌色提亮为 `#4cf0ce`**、`--app-bg-strong` 反转为 `#f5f5f5`（发送键变白底黑图标）。
- 补 `@media (prefers-reduced-motion: reduce)` 全局降级动效。

## A.9 响应式（唯一偏离 1:1 的部分）

| 断点 | 规则 |
| --- | --- |
| `≤860px` | grid 首列 0；`.sidebar` 改 `position:fixed` + `translateX(-100%)`，`.is-drawer-open` 时归零；出现汉堡按钮；`.composer__box` min-height 116px；容器宽 `100% - 32px`；`.composer-region` 底部 `max(14px, env(safe-area-inset-bottom))` |
| `≤480px` | 标题 13px；容器宽 `100% - 20px`；隐藏状态圆环与部分次要按钮 |
| 其他 | 桌面保持固定 264px 侧栏、784px 输入框，主区不设额外 `max-width` |

## A.10 验收清单（重建后逐条核对）

- [ ] 单文件、`file://` 直接打开可运行，控制台无报错。
- [ ] 参考视口 1249×848 下：侧栏 `264×848`、顶栏 `38px`、输入框 `[365,677,784,133]`、免责声明 `[264,812,985,22]`。
- [ ] 侧栏 `#f7f7f7` / 主区 `#ffffff` / body `13px` / 输入框圆角 `24px`。
- [ ] 默认一屏文字与 A.6 逐字一致，AI 正文换行位置接近截图。
- [ ] 品牌绿只出现在：选中态标记、用户头像、加载圆环、技能图标；其余全灰阶。
- [ ] 输入框是唯一有软阴影的悬浮物件，卡片无阴影、无渐变背景块。
- [ ] 会话切换 / 新建任务 Home / 发送 / 停止 / 各下拉 / 搜索 / 侧栏折叠 / 主题切换均可用。
- [ ] `⌘/Ctrl+J` 切深色后刷新仍保持；深色下品牌色为 `#4cf0ce`。
- [ ] 窄屏侧栏变抽屉，无横向溢出。
- [ ] 无官网遗留物：1200px 容器、88px 标题、玻璃拟态、彩色渐变插图。
