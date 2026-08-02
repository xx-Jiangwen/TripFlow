# Phase 1 Web 前端设计文档

> 对应 PRD：TripFlow 产品需求文档 v0.1
> 日期：2026-08-02
> 状态：已批准待实现

## 1. 项目结构

```
TripFlow/
├── frontend/                     # Vue3 前端工程
│   ├── package.json
│   ├── vite.config.ts            # 代理 /api → FastAPI:8000
│   ├── index.html
│   ├── tsconfig.json
│   └── src/
│       ├── main.ts
│       ├── App.vue               # 主布局：左右分栏
│       ├── components/
│       │   ├── InputPanel.vue    # 左栏：输入框 + 示例按钮 + 进度
│       │   ├── ItineraryCard.vue # 右栏：逐日行程卡片
│       │   ├── PlanItemRow.vue   # 单项行程
│       │   ├── ItineraryMap.vue  # 底部：Leaflet 地图
│       │   └── ExportButton.vue  # 导出 Markdown
│       └── types/
│           └── itinerary.ts      # 前端类型定义
├── src/
│   ├── api.py                    # 新增：FastAPI 应用
│   ├── orchestrator.py           # 不变
│   └── ...                       # 其他不变
```

## 2. 技术栈

| 层 | 选型 |
|----|------|
| 前端框架 | Vue 3 + TypeScript |
| 构建工具 | Vite |
| UI 组件库 | Element Plus |
| 地图 | Leaflet + vue-leaflet + OpenStreetMap（免 Key） |
| HTTP 客户端 | Axios |
| 后端框架 | FastAPI（Python，新增 `src/api.py`） |
| 跨域 | FastAPI CORSMiddleware |

## 3. 后端 API

### 3.1 src/api.py

```python
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from src.orchestrator import Orchestrator

app = FastAPI(title="TripFlow API")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


class PlanRequest(BaseModel):
    raw_query: str


@app.post("/api/plan")
async def plan(req: PlanRequest):
    orch = Orchestrator()
    result = await orch.run(req.raw_query)
    return result.itinerary.model_dump() if result.itinerary else {"error": "生成失败", "errors": result.errors}


@app.get("/api/health")
async def health():
    return {"status": "ok"}
```

### 3.2 启动方式

```bash
# 后端
cd /home/xiaoxin/TripFlow && uvicorn src.api:app --reload --port 8000

# 前端（另一个终端）
cd /home/xiaoxin/TripFlow/frontend && npm run dev
```

Vite 配置代理 `/api` → `http://localhost:8000`，开发时无需处理跨域。

## 4. 前端布局

### 4.1 页面整体布局

```
┌──────────────────────────────────────────────────────────────┐
│  🧳 TripFlow  ·  说一句话，出行程单                           │
├──────────────────────┬───────────────────────────────────────┤
│  📝 输入需求          │  📅 行程单                           │
│  ┌────────────────┐  │  ┌─────────────────────────────────┐ │
│  │ 文本框          │  │  │ 第1天 · 下町风情 🏮            │ │
│  └────────────────┘  │  │  ├─ 🏯 浅草寺 10:00 (免费)      │ │
│  [示例按钮] [示例]   │  │  ├─ 🍜 仲见世小吃 12:00 (¥120)  │ │
│                      │  │  │   来源: 东京攻略.md           │ │
│  ⏳ 进度条           │  │  ├─ 🏨 浅草超级酒店 (¥350)      │ │
│  ✅ 解析意图          │  │  └─────────────────────────────── │ │
│  ✅ 搜索比价          │  │  ┌─────────────────────────────────┐ │
│  ✅ 生成行程          │  │  │ 第2天 · 海鲜盛宴 🐟            │ │
│                      │  │  └───────────────────────────────── │ │
│  [💾 导出 Markdown]  │  │                                     │ │
├──────────────────────┴───────────────────────────────────────┤
│  🗺️ 地图（点击行程项，地图飞到对应 POI）                      │
│  ┌──────────────────────────────────────────────────────────┐ │
│  │                   Leaflet 地图                            │ │
│  │     📍浅草寺     📍筑地市场     📍涩谷                    │ │
│  └──────────────────────────────────────────────────────────┘ │
└──────────────────────────────────────────────────────────────┘
```

### 4.2 组件划分

| 组件 | 职责 | Props |
|------|------|-------|
| `App.vue` | 主布局，管理状态 | — |
| `InputPanel.vue` | 输入框 + 示例按钮 + 进度展示 | `loading`, `onSubmit` |
| `ItineraryCard.vue` | 逐日行程卡片列表 | `itinerary` |
| `PlanItemRow.vue` | 单项行程条目 | `item`, `onClick` |
| `ItineraryMap.vue` | Leaflet 地图标注 | `items`, `center` |
| `ExportButton.vue` | 导出 Markdown 按钮 | `itinerary` |

### 4.3 状态管理

使用 Vue 3 的 `reactive` / `ref`（无需 Pinia，单页简单场景）：

```typescript
// App.vue 状态
const query = ref("")
const loading = ref(false)
const itinerary = ref<Itinerary | null>(null)
const activePOI = ref<PlanItem | null>(null)  // 当前选中的 POI，用于地图联动
const steps = ref(["解析意图", "搜索比价", "检索攻略", "生成行程"])
const activeStep = ref(0)
```

## 5. 前端 TypeScript 类型

```typescript
// frontend/src/types/itinerary.ts

interface PlanItem {
  type: "poi" | "transport" | "meal" | "stay"
  name: string
  time: string | null
  duration_min: number | null
  cost: number
  lat: number | null
  lng: number | null
  source: string
}

interface DayPlan {
  day_index: number
  theme: string
  date: string | null
  cost_estimate: number
  items: PlanItem[]
}

interface Itinerary {
  title: string
  total_cost_estimate: number
  days: DayPlan[]
  status: "ok" | "partial" | "error"
}
```

## 6. 交互细节

### 6.1 输入区
- 文本框 placeholder："输入你的旅行需求，比如：东京玩3天预算5000喜欢美食"
- 3 个示例按钮快速填入：
  - "东京玩3天预算5000"
  - "大阪4天美食购物游"
  - "京都2天文化之旅"
- 提交按钮：`el-button type="primary"`，带 loading 状态

### 6.2 进度展示
- 使用 `el-steps` 组件，4 个步骤
- 每步对应一个 Agent 节点
- 完成后显示 ✅，失败显示 ❌
- 整体完成后显示"行程已生成"

### 6.3 行程卡片
- 使用 `el-collapse` 可折叠
- 每项用 `el-tag` 显示类型标签（POI/美食/交通/住宿）
- 点击"来源"展开来源详情
- 花费用 `el-tag type="success"` 绿色显示

### 6.4 地图联动
- 点击某个 `PlanItemRow` → 地图 `flyTo(lat, lng, 15)`
- 该 POI 标记弹出窗显示名称 + 花费 + 来源
- 所有 POI 用蓝色圆形标记，选中的用金色高亮
- 无坐标的项（如交通、住宿）不显示在地图上

### 6.5 导出 Markdown
- 点击"导出"按钮 → 生成格式化的 Markdown 文本
- 复制到剪贴板 + 下载 `.md` 文件

## 7. 依赖安装

```bash
cd /home/xiaoxin/TripFlow/frontend
npm create vite@latest . -- --template vue-ts
npm install element-plus @element-plus/icons-vue
npm install leaflet vue-leaflet @types/leaflet
npm install axios
npm install marked  # 可选：Markdown 预览
```

## 8. 错误处理

| 场景 | 处理 |
|------|------|
| 请求超时（>30s） | 显示"请求超时，请重试" |
| 后端返回错误 | 显示错误详情，steps 标记失败步骤 |
| 网络断开 | 显示"无法连接服务器" |
| 行程生成失败 | 显示错误原因，保留上次成功结果 |
| 地图无坐标 | 隐藏该 POI 的标注，不影响其他 POI |
| 空输入提交 | 按钮禁用，提示"请输入旅行需求" |

## 9. 非功能需求

- 前端页面加载 < 2s
- 首屏无多余内容（输入框居中，生成后才显示行程）
- 响应式布局：桌面优先，1280px 以上双栏，以下单栏堆叠
- 所有文本中文

## 10. 后续扩展预留

- 预留 SSE 流式接口（Phase 2），当前用同步 POST
- 组件解耦，可复用
- 地图组件可替换为高德/百度（国内上线时）