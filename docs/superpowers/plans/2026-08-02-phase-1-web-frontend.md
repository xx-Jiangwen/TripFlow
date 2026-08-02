# Phase 1 Web 前端 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a web frontend (Vue 3 + Element Plus) with a FastAPI backend that exposes the existing Orchestrator, enabling users to input travel queries and view structured itineraries with maps.

**Architecture:** FastAPI backend (`src/api.py`) wraps the existing Orchestrator. Vue 3 SPA serves as a thin shell: input panel (left) + itinerary cards (right) + Leaflet map (bottom). Vite proxies `/api` to the backend during development. No Pinia needed — single-page state via `ref()`/`reactive()`.

**Tech Stack:** Python 3.12 / FastAPI / uvicorn / Vue 3 + TypeScript / Vite / Element Plus / Leaflet + vue-leaflet / Axios

## Global Constraints

- Python 3.12+ required
- All existing Phase 0 code must remain unchanged — `src/api.py` imports from `src.orchestrator` only
- Frontend directory: `frontend/` under the project root
- All frontend text in Chinese
- Vite proxy `/api` → `http://localhost:8000`
- No Pinia or Vue Router — single-page app with `ref()`/`reactive()`

---

### Task 1: FastAPI Backend

**Files:**
- Create: `src/api.py`

**Interfaces:**
- Consumes: `Orchestrator` from `src.orchestrator`
- Produces: `POST /api/plan` → `Itinerary` JSON, `GET /api/health` → `{"status":"ok"}`

- [ ] **Step 1: Write src/api.py**

```python
"""TripFlow FastAPI 后端 — 暴露 Orchestrator 为 HTTP API"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from src.orchestrator import Orchestrator

app = FastAPI(title="TripFlow API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class PlanRequest(BaseModel):
    raw_query: str


@app.post("/api/plan")
async def plan(req: PlanRequest):
    orch = Orchestrator()
    result = await orch.run(req.raw_query)
    if result.itinerary:
        return result.itinerary.model_dump()
    return {"error": "生成失败", "errors": result.errors}


@app.get("/api/health")
async def health():
    return {"status": "ok"}
```

- [ ] **Step 2: Test the API starts**

```bash
cd /home/xiaoxin/TripFlow && timeout 5 uvicorn src.api:app --port 8000 2>&1 || true
```

Expected: Uvicorn starts without import errors.

- [ ] **Step 3: Install uvicorn if missing**

```bash
pip install uvicorn
```

- [ ] **Step 4: Commit**

```bash
git add src/api.py
git commit -m "feat: add FastAPI backend for Phase 1 web frontend"
```

---

### Task 2: Vue3 前端脚手架

**Files:**
- Create: `frontend/package.json`
- Create: `frontend/tsconfig.json`
- Create: `frontend/tsconfig.node.json`
- Create: `frontend/vite.config.ts`
- Create: `frontend/index.html`
- Create: `frontend/src/main.ts`
- Create: `frontend/src/vite-env.d.ts`
- Create: `frontend/src/style.css`

- [ ] **Step 1: Create frontend directory**

```bash
mkdir -p /home/xiaoxin/TripFlow/frontend/src
```

- [ ] **Step 2: Write package.json**

```json
{
  "name": "tripflow-frontend",
  "private": true,
  "version": "0.1.0",
  "type": "module",
  "scripts": {
    "dev": "vite",
    "build": "vue-tsc --noEmit && vite build",
    "preview": "vite preview"
  },
  "dependencies": {
    "vue": "^3.5",
    "element-plus": "^2.9",
    "@element-plus/icons-vue": "^2.3",
    "leaflet": "^1.9",
    "vue-leaflet": "^0.10",
    "axios": "^1.7"
  },
  "devDependencies": {
    "@vitejs/plugin-vue": "^5.0",
    "typescript": "^5.5",
    "vite": "^5.4",
    "vue-tsc": "^2.0",
    "@types/leaflet": "^1.9"
  }
}
```

- [ ] **Step 3: Write vite.config.ts**

```typescript
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
    },
  },
})
```

- [ ] **Step 4: Write tsconfig.json**

```json
{
  "compilerOptions": {
    "target": "ES2020",
    "useDefineForClassFields": true,
    "module": "ESNext",
    "lib": ["ES2020", "DOM", "DOM.Iterable"],
    "skipLibCheck": true,
    "moduleResolution": "bundler",
    "allowImportingTsExtensions": true,
    "isolatedModules": true,
    "moduleDetection": "force",
    "noEmit": true,
    "jsx": "preserve",
    "strict": true,
    "noUnusedLocals": true,
    "noUnusedParameters": true,
    "noFallthroughCasesInSwitch": true,
    "paths": {
      "@/*": ["./src/*"]
    }
  },
  "include": ["src/**/*.ts", "src/**/*.tsx", "src/**/*.vue"]
}
```

- [ ] **Step 5: Write index.html**

```html
<!DOCTYPE html>
<html lang="zh-CN">
  <head>
    <meta charset="UTF-8" />
    <link rel="icon" type="image/svg+xml" href="/vite.svg" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>TripFlow - 旅行规划助手</title>
    <link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" />
  </head>
  <body>
    <div id="app"></div>
    <script type="module" src="/src/main.ts"></script>
  </body>
</html>
```

- [ ] **Step 6: Write src/main.ts**

```typescript
import { createApp } from 'vue'
import ElementPlus from 'element-plus'
import 'element-plus/dist/index.css'
import App from './App.vue'
import './style.css'

const app = createApp(App)
app.use(ElementPlus)
app.mount('#app')
```

- [ ] **Step 7: Write src/vite-env.d.ts**

```typescript
/// <reference types="vite/client" />

declare module '*.vue' {
  import type { DefineComponent } from 'vue'
  const component: DefineComponent<{}, {}, any>
  export default component
}
```

- [ ] **Step 8: Write src/style.css**

```css
* {
  margin: 0;
  padding: 0;
  box-sizing: border-box;
}

html, body, #app {
  height: 100%;
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
}

body {
  background-color: #f5f7fa;
}
```

- [ ] **Step 9: Install dependencies**

```bash
cd /home/xiaoxin/TripFlow/frontend && npm install
```

- [ ] **Step 10: Verify frontend starts**

```bash
cd /home/xiaoxin/TripFlow/frontend && timeout 10 npx vite --host 2>&1 || true
```

Expected: Vite starts without errors.

- [ ] **Step 11: Commit**

```bash
git add frontend/
git commit -m "feat: scaffold Vue3 frontend project"
```

---

### Task 3: TypeScript 类型定义

**Files:**
- Create: `frontend/src/types/itinerary.ts`

**Interfaces:**
- Consumes: nothing
- Produces: `PlanItem`, `DayPlan`, `Itinerary` interfaces used by all components

- [ ] **Step 1: Create types directory**

```bash
mkdir -p /home/xiaoxin/TripFlow/frontend/src/types
```

- [ ] **Step 2: Write types/itinerary.ts**

```typescript
export interface PlanItem {
  type: 'poi' | 'transport' | 'meal' | 'stay'
  name: string
  time: string | null
  duration_min: number | null
  cost: number
  lat: number | null
  lng: number | null
  source: string
}

export interface DayPlan {
  day_index: number
  theme: string
  date: string | null
  cost_estimate: number
  items: PlanItem[]
}

export interface Itinerary {
  title: string
  total_cost_estimate: number
  days: DayPlan[]
  status: 'ok' | 'partial' | 'error'
}
```

- [ ] **Step 3: Commit**

```bash
git add frontend/src/types/
git commit -m "feat: add frontend TypeScript types for itinerary"
```

---

### Task 4: InputPanel 组件

**Files:**
- Create: `frontend/src/components/InputPanel.vue`

**Interfaces:**
- Consumes: `Itinerary` type (from types/itinerary.ts)
- Props: `loading: boolean`, `steps: string[]`, `activeStep: number`, `error: string | null`
- Emits: `submit(query: string)`, `fill-example(query: string)`

- [ ] **Step 1: Write InputPanel.vue**

```vue
<template>
  <div class="input-panel">
    <h3 class="panel-title">📝 输入需求</h3>
    <el-input
      v-model="inputText"
      type="textarea"
      :rows="4"
      placeholder="输入你的旅行需求，比如：东京玩3天预算5000喜欢美食"
      :disabled="loading"
    />
    <div class="examples">
      <el-button
        v-for="ex in examples"
        :key="ex"
        size="small"
        @click="fillExample(ex)"
        :disabled="loading"
      >
        {{ ex }}
      </el-button>
    </div>
    <el-button
      type="primary"
      :loading="loading"
      :disabled="!inputText.trim()"
      @click="handleSubmit"
      class="submit-btn"
    >
      {{ loading ? '生成中...' : '生成行程' }}
    </el-button>

    <div v-if="loading || error" class="progress-section">
      <el-steps :active="activeStep" finish-status="success" align-center>
        <el-step
          v-for="(step, i) in steps"
          :key="i"
          :title="step"
          :status="stepStatus(i)"
        />
      </el-steps>
      <p v-if="error" class="error-text">{{ error }}</p>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue'

const props = defineProps<{
  loading: boolean
  steps: string[]
  activeStep: number
  error: string | null
}>()

const emit = defineEmits<{
  submit: [query: string]
  'fill-example': [query: string]
}>()

const inputText = ref('')
const examples = ['东京玩3天预算5000', '大阪4天美食购物游', '京都2天文化之旅']

function fillExample(ex: string) {
  inputText.value = ex
  emit('fill-example', ex)
}

function handleSubmit() {
  if (inputText.value.trim()) {
    emit('submit', inputText.value.trim())
  }
}

function stepStatus(index: number): '' | 'wait' | 'process' | 'finish' | 'error' | 'success' {
  if (props.error && index === props.activeStep - 1) return 'error'
  if (index < props.activeStep) return 'finish'
  if (index === props.activeStep) return 'process'
  return 'wait'
}
</script>

<style scoped>
.input-panel {
  padding: 20px;
}
.panel-title {
  margin-bottom: 12px;
  font-size: 16px;
}
.examples {
  margin: 12px 0;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.submit-btn {
  width: 100%;
  margin-bottom: 16px;
}
.progress-section {
  margin-top: 16px;
}
.error-text {
  color: #f56c6c;
  margin-top: 8px;
  font-size: 14px;
}
</style>
```

- [ ] **Step 2: Verify build**

```bash
cd /home/xiaoxin/TripFlow/frontend && npx vue-tsc --noEmit 2>&1 || true
```

Expected: No type errors (or minimal warnings about missing App.vue).

- [ ] **Step 3: Commit**

```bash
git add frontend/src/components/InputPanel.vue
git commit -m "feat: add InputPanel component with progress steps"
```

---

### Task 5: 行程卡片组件

**Files:**
- Create: `frontend/src/components/PlanItemRow.vue`
- Create: `frontend/src/components/ItineraryCard.vue`

**Interfaces:**
- Consumes: `PlanItem`, `DayPlan`, `Itinerary` from types
- `PlanItemRow` props: `item: PlanItem`, emits: `click(item: PlanItem)`
- `ItineraryCard` props: `itinerary: Itinerary`, emits: `poi-click(item: PlanItem)`

- [ ] **Step 1: Write PlanItemRow.vue**

```vue
<template>
  <div class="plan-item" @click="handleClick">
    <el-tag :type="tagType" size="small" class="item-tag">
      {{ typeLabel }}
    </el-tag>
    <span class="item-time" v-if="item.time">{{ item.time }}</span>
    <span class="item-name">{{ item.name }}</span>
    <span class="item-cost" :class="{ free: item.cost === 0 }">
      {{ item.cost > 0 ? `¥${item.cost}` : '免费' }}
    </span>
    <el-popover placement="bottom" :width="300" trigger="click">
      <template #reference>
        <el-button link size="small" class="source-btn">来源</el-button>
      </template>
      <div class="source-content">{{ item.source }}</div>
    </el-popover>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { PlanItem } from '../types/itinerary'

const props = defineProps<{ item: PlanItem }>()
const emit = defineEmits<{ click: [item: PlanItem] }>()

const typeLabel = computed(() => {
  const map: Record<string, string> = { poi: '景点', transport: '交通', meal: '美食', stay: '住宿' }
  return map[props.item.type] || props.item.type
})

const tagType = computed(() => {
  const map: Record<string, string> = { poi: '', transport: 'warning', meal: 'danger', stay: 'success' }
  return map[props.item.type] || ''
})

function handleClick() {
  if (props.item.lat && props.item.lng) {
    emit('click', props.item)
  }
}
</script>

<style scoped>
.plan-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 0;
  border-bottom: 1px solid #f0f0f0;
  cursor: pointer;
  transition: background 0.2s;
}
.plan-item:hover {
  background: #f5f7fa;
}
.item-tag {
  flex-shrink: 0;
}
.item-time {
  color: #909399;
  font-size: 13px;
  flex-shrink: 0;
}
.item-name {
  flex: 1;
  font-size: 14px;
}
.item-cost {
  flex-shrink: 0;
  font-size: 13px;
  color: #e6a23c;
  font-weight: 500;
}
.item-cost.free {
  color: #67c23a;
}
.source-btn {
  flex-shrink: 0;
}
.source-content {
  font-size: 13px;
  line-height: 1.6;
  color: #606266;
}
</style>
```

- [ ] **Step 2: Write ItineraryCard.vue**

```vue
<template>
  <div class="itinerary-card">
    <div v-if="!itinerary" class="empty-state">
      <p>输入旅行需求，生成专属行程</p>
    </div>
    <template v-else>
      <div class="itinerary-header">
        <h3>{{ itinerary.title }}</h3>
        <el-tag :type="statusType" size="small">
          {{ statusText }}
        </el-tag>
      </div>
      <div class="total-cost">
        总花费预估：<span class="cost-value">¥{{ itinerary.total_cost_estimate }}</span>
      </div>
      <el-collapse v-model="activeDays" class="day-list">
        <el-collapse-item
          v-for="day in itinerary.days"
          :key="day.day_index"
          :name="day.day_index"
        >
          <template #title>
            <span class="day-title">
              第{{ day.day_index }}天 · {{ day.theme }}
              <span class="day-cost">(¥{{ day.cost_estimate }})</span>
            </span>
          </template>
          <PlanItemRow
            v-for="(item, i) in day.items"
            :key="i"
            :item="item"
            @click="handlePOIClick"
          />
        </el-collapse-item>
      </el-collapse>
    </template>
  </div>
</template>

<script setup lang="ts">
import { ref, computed } from 'vue'
import type { Itinerary, PlanItem } from '../types/itinerary'
import PlanItemRow from './PlanItemRow.vue'

const props = defineProps<{ itinerary: Itinerary | null }>()
const emit = defineEmits<{ 'poi-click': [item: PlanItem] }>()

const activeDays = ref<number[]>([])

const statusType = computed(() => {
  const map: Record<string, string> = { ok: 'success', partial: 'warning', error: 'danger' }
  return map[props.itinerary?.status || ''] || 'info'
})

const statusText = computed(() => {
  const map: Record<string, string> = { ok: '已完成', partial: '部分结果', error: '生成失败' }
  return map[props.itinerary?.status || ''] || ''
})

function handlePOIClick(item: PlanItem) {
  emit('poi-click', item)
}
</script>

<style scoped>
.itinerary-card {
  padding: 20px;
}
.empty-state {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 300px;
  color: #909399;
  font-size: 16px;
}
.itinerary-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}
.itinerary-header h3 {
  font-size: 18px;
  margin: 0;
}
.total-cost {
  margin-bottom: 16px;
  font-size: 14px;
  color: #606266;
}
.cost-value {
  color: #e6a23c;
  font-weight: bold;
  font-size: 16px;
}
.day-title {
  font-size: 14px;
}
.day-cost {
  color: #909399;
  font-size: 13px;
  margin-left: 8px;
}
.day-list {
  background: transparent;
}
</style>
```

- [ ] **Step 3: Verify build**

```bash
cd /home/xiaoxin/TripFlow/frontend && npx vue-tsc --noEmit 2>&1 || true
```

- [ ] **Step 4: Commit**

```bash
git add frontend/src/components/PlanItemRow.vue frontend/src/components/ItineraryCard.vue
git commit -m "feat: add itinerary card and plan item components"
```

---

### Task 6: 地图组件

**Files:**
- Create: `frontend/src/components/ItineraryMap.vue`

**Interfaces:**
- Consumes: `PlanItem` from types
- Props: `items: PlanItem[]`, `activeItem: PlanItem | null`
- Emits: none

- [ ] **Step 1: Write ItineraryMap.vue**

```vue
<template>
  <div class="map-container">
    <h3 class="map-title">🗺️ 地图</h3>
    <div class="map-wrapper" ref="mapContainer">
      <l-map
        ref="leafletMap"
        :zoom="zoom"
        :center="center"
        :options="{ attributionControl: false }"
        @ready="onMapReady"
      >
        <l-tile-layer
          url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
        />
        <l-marker
          v-for="(item, i) in markers"
          :key="i"
          :lat-lng="[item.lat!, item.lng!]"
          :icon="getIcon(item)"
        >
          <l-popup>
            <div class="popup-content">
              <strong>{{ item.name }}</strong><br />
              {{ item.cost > 0 ? `¥${item.cost}` : '免费' }}<br />
              <small>来源: {{ item.source }}</small>
            </div>
          </l-popup>
        </l-marker>
      </l-map>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, watch } from 'vue'
import { LMap, LTileLayer, LMarker, LPopup } from 'vue-leaflet'
import L from 'leaflet'
import type { PlanItem } from '../types/itinerary'

const props = defineProps<{
  items: PlanItem[]
  activeItem: PlanItem | null
}>()

const zoom = ref(11)
const center = ref<[number, number]>([35.6762, 139.6503])
const leafletMap = ref<any>(null)

const defaultIcon = L.icon({
  iconUrl: 'https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon.png',
  iconRetinaUrl: 'https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon-2x.png',
  shadowUrl: 'https://unpkg.com/leaflet@1.9.4/dist/images/marker-shadow.png',
  iconSize: [25, 41],
  iconAnchor: [12, 41],
  popupAnchor: [1, -34],
})

const activeIcon = L.icon({
  iconUrl: 'https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon.png',
  iconRetinaUrl: 'https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon-2x.png',
  shadowUrl: 'https://unpkg.com/leaflet@1.9.4/dist/images/marker-shadow.png',
  iconSize: [30, 49],
  iconAnchor: [15, 49],
  popupAnchor: [1, -41],
  className: 'active-marker',
})

const markers = computed(() => props.items.filter(i => i.lat && i.lng))

function getIcon(item: PlanItem): L.Icon {
  return props.activeItem?.name === item.name ? activeIcon : defaultIcon
}

function onMapReady() {
  if (markers.value.length > 0) {
    const first = markers.value[0]
    center.value = [first.lat!, first.lng!]
  }
}

watch(() => props.activeItem, (item) => {
  if (item?.lat && item?.lng && leafletMap.value?.leafletObject) {
    const map = leafletMap.value.leafletObject
    map.flyTo([item.lat, item.lng], 14, { duration: 1 })
  }
})
</script>

<style scoped>
.map-container {
  border-top: 1px solid #e4e7ed;
  padding: 16px 20px;
}
.map-title {
  margin-bottom: 12px;
  font-size: 16px;
}
.map-wrapper {
  height: 350px;
  border-radius: 8px;
  overflow: hidden;
}
.popup-content {
  font-size: 13px;
  line-height: 1.6;
}
</style>

<style>
.active-marker {
  filter: hue-rotate(0deg) saturate(2);
}
</style>
```

- [ ] **Step 2: Verify build**

```bash
cd /home/xiaoxin/TripFlow/frontend && npx vue-tsc --noEmit 2>&1 || true
```

- [ ] **Step 3: Commit**

```bash
git add frontend/src/components/ItineraryMap.vue
git commit -m "feat: add Leaflet map component with POI markers"
```

---

### Task 7: 导出按钮组件

**Files:**
- Create: `frontend/src/components/ExportButton.vue`

**Interfaces:**
- Consumes: `Itinerary` from types
- Props: `itinerary: Itinerary | null`

- [ ] **Step 1: Write ExportButton.vue**

```vue
<template>
  <el-button
    :disabled="!itinerary"
    @click="handleExport"
    class="export-btn"
  >
    💾 导出 Markdown
  </el-button>
</template>

<script setup lang="ts">
import type { Itinerary } from '../types/itinerary'

const props = defineProps<{ itinerary: Itinerary | null }>()

function generateMarkdown(it: Itinerary): string {
  let md = `# ${it.title}\n\n`
  md += `**总花费预估：¥${it.total_cost_estimate}**\n\n`
  md += `---\n\n`

  for (const day of it.days) {
    md += `## 第${day.day_index}天：${day.theme}\n\n`
    md += `> 当日花费：¥${day.cost_estimate}\n\n`

    for (const item of day.items) {
      const time = item.time ? ` ${item.time}` : ''
      const cost = item.cost > 0 ? `¥${item.cost}` : '免费'
      const icon = { poi: '🏯', meal: '🍜', transport: '🚗', stay: '🏨' }[item.type] || '•'
      md += `- ${icon}${time} **${item.name}** (${cost})\n`
      md += `  - 来源：${item.source}\n`
    }
    md += '\n'
  }

  md += `---\n*由 TripFlow 自动生成*\n`
  return md
}

async function handleExport() {
  if (!props.itinerary) return
  const md = generateMarkdown(props.itinerary)

  try {
    await navigator.clipboard.writeText(md)
    ElMessage.success('已复制到剪贴板')
  } catch {
    // Fallback: download as file
    const blob = new Blob([md], { type: 'text/markdown' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `${props.itinerary.title}.md`
    a.click()
    URL.revokeObjectURL(url)
  }
}
</script>

<script lang="ts">
import { ElMessage } from 'element-plus'
</script>

<style scoped>
.export-btn {
  width: 100%;
  margin-top: 12px;
}
</style>
```

- [ ] **Step 2: Commit**

```bash
git add frontend/src/components/ExportButton.vue
git commit -m "feat: add Markdown export button component"
```

---

### Task 8: App.vue 主组件 — 集成所有组件

**Files:**
- Create: `frontend/src/App.vue`

**Interfaces:**
- Consumes: all components (InputPanel, ItineraryCard, ItineraryMap, ExportButton)
- Produces: the complete single-page application

- [ ] **Step 1: Write App.vue**

```vue
<template>
  <div class="app-container">
    <header class="app-header">
      <h1>🧳 TripFlow</h1>
      <span class="subtitle">说一句话，出行程单</span>
    </header>

    <div class="app-body">
      <aside class="left-panel">
        <InputPanel
          :loading="loading"
          :steps="steps"
          :activeStep="activeStep"
          :error="error"
          @submit="handleSubmit"
          @fill-example="handleSubmit"
        />
        <ExportButton :itinerary="itinerary" />
      </aside>

      <main class="right-panel">
        <ItineraryCard
          :itinerary="itinerary"
          @poi-click="handlePOIClick"
        />
      </main>
    </div>

    <footer class="app-footer">
      <ItineraryMap
        :items="allPOIItems"
        :activeItem="activePOI"
      />
    </footer>
  </div>
</template>

<script setup lang="ts">
import { ref, computed } from 'vue'
import axios from 'axios'
import type { Itinerary, PlanItem } from './types/itinerary'
import InputPanel from './components/InputPanel.vue'
import ItineraryCard from './components/ItineraryCard.vue'
import ItineraryMap from './components/ItineraryMap.vue'
import ExportButton from './components/ExportButton.vue'

const loading = ref(false)
const itinerary = ref<Itinerary | null>(null)
const activePOI = ref<PlanItem | null>(null)
const error = ref<string | null>(null)
const steps = ['解析意图', '搜索比价', '检索攻略', '生成行程']
const activeStep = ref(0)

const allPOIItems = computed(() => {
  return itinerary.value?.days.flatMap(d => d.items) ?? []
})

function simulateProgress() {
  activeStep.value = 0
  const timer = setInterval(() => {
    if (activeStep.value < 4) {
      activeStep.value++
    } else {
      clearInterval(timer)
    }
  }, 800)
  return timer
}

async function handleSubmit(query: string) {
  loading.value = true
  error.value = null
  itinerary.value = null
  activeStep.value = 0

  const progressTimer = simulateProgress()

  try {
    const response = await axios.post<Itinerary | { error: string; errors?: string[] }>(
      '/api/plan',
      { raw_query: query },
      { timeout: 60000 }
    )
    clearInterval(progressTimer)
    activeStep.value = 4

    if ('error' in response.data) {
      error.value = response.data.error
      if (response.data.errors) {
        error.value += '：' + response.data.errors.join('；')
      }
    } else {
      itinerary.value = response.data as Itinerary
    }
  } catch (e: any) {
    clearInterval(progressTimer)
    if (e.code === 'ECONNABORTED') {
      error.value = '请求超时，请重试'
    } else if (e.response) {
      error.value = `服务器错误 (${e.response.status})`
    } else {
      error.value = '无法连接服务器，请确认后端已启动'
    }
  } finally {
    loading.value = false
  }
}

function handlePOIClick(item: PlanItem) {
  activePOI.value = item
}
</script>

<style scoped>
.app-container {
  display: flex;
  flex-direction: column;
  height: 100vh;
}
.app-header {
  padding: 16px 24px;
  background: #fff;
  border-bottom: 1px solid #e4e7ed;
  display: flex;
  align-items: center;
  gap: 12px;
}
.app-header h1 {
  font-size: 20px;
  margin: 0;
}
.subtitle {
  color: #909399;
  font-size: 14px;
}
.app-body {
  display: flex;
  flex: 1;
  overflow: hidden;
}
.left-panel {
  width: 340px;
  background: #fff;
  border-right: 1px solid #e4e7ed;
  display: flex;
  flex-direction: column;
  overflow-y: auto;
}
.right-panel {
  flex: 1;
  overflow-y: auto;
  background: #fff;
}
.app-footer {
  border-top: 1px solid #e4e7ed;
  background: #fff;
}
</style>
```

- [ ] **Step 2: Verify build compiles**

```bash
cd /home/xiaoxin/TripFlow/frontend && npx vue-tsc --noEmit 2>&1 || true
```

Note: Some type warnings about vue-leaflet are expected and non-blocking.

- [ ] **Step 3: Test frontend starts**

```bash
cd /home/xiaoxin/TripFlow/frontend && timeout 10 npx vite --host 2>&1 || true
```

Expected: Vite starts and serves the app.

- [ ] **Step 4: Commit**

```bash
git add frontend/src/App.vue
git commit -m "feat: integrate all components in App.vue"
```

---

### Task 9: 集成测试与验证

**Files:**
- Modify: No new files — verify the full stack works

- [ ] **Step 1: Start backend**

```bash
cd /home/xiaoxin/TripFlow && uvicorn src.api:app --port 8000 &
sleep 3
```

- [ ] **Step 2: Test health endpoint**

```bash
curl -s http://localhost:8000/api/health
```

Expected: `{"status":"ok"}`

- [ ] **Step 3: Test plan endpoint**

```bash
curl -s -X POST http://localhost:8000/api/plan \
  -H "Content-Type: application/json" \
  -d '{"raw_query": "东京玩3天预算5000"}' \
  -o /tmp/tripflow-test-output.json
cat /tmp/tripflow-test-output.json | head -50
```

Expected: JSON with itinerary (title, days, items).

- [ ] **Step 4: Verify frontend builds**

```bash
cd /home/xiaoxin/TripFlow/frontend && npx vite build 2>&1
```

Expected: Build succeeds without errors.

- [ ] **Step 5: Clean up background process**

```bash
kill %1 2>/dev/null || true
```

- [ ] **Step 6: Update PRD to mark Phase 1 as completed**

```bash
# Edit TripFlow_产品需求文档.md to mark Phase 1 as ✅
```

- [ ] **Step 7: Commit final changes**

```bash
git add -A
git commit -m "feat: complete Phase 1 web frontend"
```