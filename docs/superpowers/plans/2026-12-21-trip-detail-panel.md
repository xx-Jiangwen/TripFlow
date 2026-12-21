# 右侧行程面板：行程 / 地图 / 酒店 三标签，地图编号加路线箭头

> For: Codex. Author: Claude (plan). Date: 2026-12-21.

## 背景与范围

用户给了三张参考图（行程、地图、酒店三个标签），要求右侧功能区按参考图的排列展示；并问地图能不能在编号之外，在路线上标出方向箭头（a 指向 b）。用户已定：

- 范围：**排列 + 地图**。做三个标签、标题行、天数 chips、行程列表、地图（编号、路线、箭头、底部站点条）、酒店列表。照片和没有数据源的按钮（原文、检查、撤销、分享、导出、酒店筛选、收藏、对比、添加日期）**不做**。
- 路线：按顺序连直线并标箭头，不接外部路径服务。
- 数据来源：当前对话里的卡片。行程 = 对话里的行程卡片（`renderer === 'itinerary'`）；地图 = 行程里带坐标的地点；酒店 = 对话里的酒店卡片。

参考图在本机代码里没有对应实现，按参考设计对齐。

## 现状（读代码核对过）

- `frontend/src/components/panels/ArtifactPanel.vue`：右侧面板，只有一个 "RESULT PREVIEW" 标题栏加对话里的同一张卡片。
- `frontend/src/components/panels/MapPanel.vue`：点「在地图中查看」后替换右侧面板的独立地图。只有 `L.circleMarker` 圆点和底部图例，**没有编号，没有路线，没有箭头**。
- `frontend/src/components/cards/ItineraryCard.vue`：按天列出项目（时间、名称、类型、时长、备注），默认只显示前 3 天。
- `frontend/src/utils/map.ts`：`artifactMapPoints(artifact)` 从 `data.pois/hotels/places` 或 `data.days[].items[]` 里取 `lat`/`lng` 有限的点。
- `frontend/src/utils/tianyiArtifact.ts::tianyiHotelRows(artifact)`：把天翼的酒店结果转成 `{name, area, rating, price_cny_per_night, star, link, image, summary, tags}`。
- `frontend/src/App.vue`：`detailArtifact` 是右侧面板当前展示的卡片；`mapArtifact` 打开 `MapPanel`；行程卡片和 POI 卡片的「在地图中查看」都走 `mapArtifact`。

## 改法

### 1. 什么时候显示新面板

只在打开的是行程卡片时显示新面板；其它卡片（航班、POI、天气、Markdown）继续用现有 `ArtifactPanel`，行为不变。行程卡片的「在地图中查看」改成打开新面板并直接停在地图标签；POI 卡片的地图按钮仍然打开 `MapPanel`。

### 2. 新组件 `frontend/src/components/panels/TripDetailPanel.vue`

Props：`artifact: Artifact`、`hotels: HotelRow[]`、`initialTab?: 'itinerary' | 'map' | 'hotels'`（默认 `'itinerary'`）、`lockedIndex?: number`。
Emits：`close`、`lock: [{ artifact_id: string; item_index: number }]`。

从上到下的排列：

1. **标签行**：左侧分段控件，三个标签「行程 / 地图 / 酒店」，图标用 `@lucide/vue` 的 `ClipboardList`、`Map`、`BedDouble`（已确认存在）。选中项是白底圆角胶囊。右侧是关闭按钮。标签用 `role="tablist"` / `role="tab"` / `aria-selected`。
2. **标题行**：行程标题，单行省略。只在「行程」标签显示。
3. **天数 chips**：横向可滚动，每项「第 N 天」。选中项深色底白字。只在「行程」标签显示；「地图」标签的 chips 浮在地图顶部（见第 4 点）。
4. **内容区**，按标签切换：
   - **行程**：列出全部天数（不再只显示前 3 天）。每一天：圆形徽标「第 N 天」加当天主题（`theme`）；下面每个项目两行，第一行 `{time} · {name 或 title}` 加粗，`type` 存在时作为小标签跟在后面；第二行是 `notes`。天与天之间一条分隔线。没有项目的天显示「这一天还没有具体安排。」点某个 chip 时滚动到那一天，并把选中状态切过去。
   - **地图**：`TripMap`（见第 3 点），chips 浮在地图顶部，共享同一个选中天。
   - **酒店**：标题「N 家酒店可探索」，下面是酒店列表，直接复用现有 `HotelListCard`（它已经处理图片安全链接、价格、锁定）。没有酒店时显示「本轮对话还没有酒店结果。」这个标签不显示标题行和 chips。

面板宽度沿用 `ArtifactPanel` 的规则，不改整体布局。

### 3. 新组件 `frontend/src/components/panels/TripMap.vue`

Props：`stops: MapStop[]`（已按顺序排好、带编号）、`selectedIndex: number | null`。
Emits：`select(index: number)`。

- Leaflet 的用法照 `MapPanel.vue`：动态 `import('leaflet')`，同一个瓦片源，卸载时 `map.remove()`，挂载后 `invalidateSize()`。
- **编号标记**：`L.divIcon` 圆形徽标，白边蓝底白字，里面是站点在当天里的序号。点标记触发 `select`。
- **路线**：`L.polyline` 按顺序连接所有站点，蓝色、线宽 4、圆角连接。
- **箭头**：相邻两站之间至少一个，方向从前一站指向后一站。位置和角度由第 4 点的纯函数算好，用 `L.marker` + `L.divIcon` 放一个旋转过的 SVG 箭头（`interactive: false`）。线段在屏幕上超过 240 像素时每约 120 像素放一个，每段最多 4 个。`zoomend` 时重算。
- **底部站点条**：浮在地图底部，横向滚动，每项是序号加站名。点某一项触发 `select`。
- 选中某站时地图平移到它并弹出名称和说明（`detail`）。
- `stops` 为空时显示「这一天没有带坐标的地点。」

### 4. 新工具 `frontend/src/utils/mapRoute.ts`（纯函数，不依赖 Leaflet）

- `dayStops(days, dayIndex): MapStop[]`：取第 `dayIndex` 天里 `lat`/`lng` 都有限的 `items`，保持原顺序，编号从 1 开始。`MapStop` 是 `{ index, name, lat, lng, detail? }`，`name` 取 `name || title`，`detail` 取 `type` 或 `notes`。
- `screenAngle(a, b): number`：a、b 是屏幕坐标（x 向右、y 向下），返回从 a 指向 b 的角度，单位度，正上方为 0，顺时针为正。
- `arrowPoints(a, b, minSpacingPx = 120, maxArrows = 4)`：返回该线段上箭头的位置和角度。数量是 `clamp(floor(长度 / minSpacingPx), 1, maxArrows)`，均匀分布在线段上。
- `conversationHotels(feed: ChatItem[]): HotelRow[]`：从对话 feed 里收集酒店。`renderer` 是 `hotel-list` 的卡片取 `data.hotels`；天翼的酒店结果用 `tianyiHotelRows`。保持出现顺序，按「名称 + 链接」去重。忽略其它卡片。

`App.vue` 里把 `map.latLngToLayerPoint` 的结果传给 `arrowPoints`，再用 `map.layerPointToLatLng` 转回经纬度放箭头。

### 5. `App.vue` 接线

- 加 `detailTab`（`'itinerary' | 'map' | 'hotels'`）。
- 打开行程卡片时用 `TripDetailPanel`，其它卡片仍用 `ArtifactPanel`。
- 行程卡片的地图按钮：`detailArtifact` 设为该卡片、`mapArtifact` 置空、`detailTab` 设为 `'map'`。
- `conversationHotels` 从 `chatState.feed` 算好传给面板。
- 关闭、重开预览的逻辑沿用现有写法，只是行程卡片要带上 `detailTab`。

## 不做的事

- 照片、原文、检查、撤销、分享、导出。
- 酒店筛选、收藏、排序、对比、添加日期。
- 真实路径服务。
- 滚动时自动切换选中的 chip（只做点 chip 滚动过去）。
- 任何后端改动。

## 测试

新增 `frontend/src/utils/mapRoute.test.ts`：

- `dayStops`：保持顺序、编号从 1 开始、跳过没有坐标的项、越界天返回空。
- `screenAngle`：正上方 0、正右方 90、正下方 180、正左方 -90 或 270。
- `arrowPoints`：短线段 1 个箭头且在中点；长线段按间距均匀分布；不超过 4 个。
- `conversationHotels`：`hotel-list` 卡片和天翼结果都能收集，其它卡片被忽略，重复项去重。

新增 `frontend/src/components/tripDetailPanel.test.ts`（照 `decisionCard.test.ts` 的挂载方式）：

- 三个标签，默认停在「行程」；切换后内容随之切换。
- 「酒店」标签不显示标题行和 chips；标题是「N 家酒店可探索」。
- chips 数量等于天数；点「第 2 天」后它是选中状态。
- 行程内容：徽标「第 1 天」、`{time} · {name}`、备注都渲染。
- 关闭按钮触发 `close`。
- 没有酒店时显示空状态文案。

## 约束

- 只在当前 worktree `/Users/xiaoxin/orca/workspaces/TripFlow/trout` 工作，分支 `xx-Jiangwen/feat-chat-polish-4`，起点 `1f683b2`。不要碰主检出和其他 worktree，不要用裸 `git stash`。
- 不提交、不暂存、不推送。
- 不加任何 npm 依赖。
- 只改前端，不改后端。
- 不要启动、停止或重启 8000 和 5173 上已有的服务。验证需要起服务时用 5174，并且用完就关。
- 前端：先 `export PATH="$HOME/.local/node/bin:$PATH"`，再在 `frontend/` 里跑 `npm test`、`npx vue-tsc --noEmit`、`npx vite build`，三者都要通过。

## 交付

代码留在工作区，不提交。报告：改动文件清单、三个命令的结果、新增测试名、没做完或有疑问的地方。
