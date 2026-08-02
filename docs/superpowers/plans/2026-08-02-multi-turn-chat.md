# 多轮对话与界面改版 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Transform TripFlow from a single-query form into a multi-turn chat application with a redesigned layout (left: itinerary+map, right: chat history).

**Architecture:** Backend adds `ChatSession` manager for in-memory session storage, a new `POST /api/chat` endpoint, and passes conversation context to the Orchestrator. Frontend restructures `App.vue` to support landing/chat states, adds `ChatPanel.vue`, and replaces OSM tile source with Esri for faster loading.

**Tech Stack:** Python 3.12 / FastAPI / Vue 3 + TypeScript / Element Plus / Leaflet (Esri tiles)

## Global Constraints

- All existing Phase 0/1 code must remain functional
- Chat sessions are in-memory only (v1, single-user)
- 5-turn conversation context = last 10 messages, no extra LLM summarization call
- Frontend retains the same npm dependencies — no new packages needed
- All UI text in Chinese

---

### Task 1: ChatSession 管理器

**Files:**
- Create: `src/chat_session.py`

**Interfaces:**
- Produces: `ChatSession`, `ChatMessage`, `get_or_create_session(session_id) -> ChatSession`

- [ ] **Step 1: Write src/chat_session.py**

```python
"""对话会话管理 — 内存存储，支持多轮上下文"""

import uuid
from pydantic import BaseModel
from src.models import Itinerary


class ChatMessage(BaseModel):
    role: str  # "user" | "assistant"
    content: str


class ChatSession(BaseModel):
    session_id: str
    messages: list[ChatMessage] = []
    itinerary: Itinerary | None = None

    def add_message(self, role: str, content: str):
        self.messages.append(ChatMessage(role=role, content=content))

    def get_context(self) -> str:
        """取最近5轮对话作为上下文（5轮=10条消息）"""
        recent = self.messages[-10:]
        lines = []
        for m in recent:
            prefix = "用户" if m.role == "user" else "系统"
            content = m.content[:200]  # 截断，避免过长
            lines.append(f"{prefix}: {content}")
        return "\n".join(lines)


# 内存存储
_sessions: dict[str, ChatSession] = {}


def get_or_create_session(session_id: str | None = None) -> ChatSession:
    if session_id and session_id in _sessions:
        return _sessions[session_id]
    new_session = ChatSession(session_id=f"sess_{uuid.uuid4().hex[:8]}")
    _sessions[new_session.session_id] = new_session
    return new_session
```

- [ ] **Step 2: Write tests**

```python
# tests/test_chat_session.py
from src.chat_session import ChatSession, get_or_create_session


def test_new_session_has_id():
    session = get_or_create_session()
    assert session.session_id.startswith("sess_")
    assert len(session.messages) == 0


def test_get_existing_session():
    session = get_or_create_session()
    same = get_or_create_session(session.session_id)
    assert same.session_id == session.session_id


def test_add_message():
    session = get_or_create_session()
    session.add_message("user", "hello")
    session.add_message("assistant", "hi")
    assert len(session.messages) == 2
    assert session.messages[0].role == "user"


def test_get_context_empty():
    session = get_or_create_session()
    assert session.get_context() == ""


def test_get_context_with_messages():
    session = get_or_create_session()
    for i in range(6):
        session.add_message("user", f"query_{i}")
        session.add_message("assistant", f"answer_{i}")
    ctx = session.get_context()
    # 应该只有最近5轮（10条）
    assert "query_0" not in ctx
    assert "query_1" in ctx
```

```bash
cd /home/xiaoxin/TripFlow && python -m pytest tests/test_chat_session.py -v
```

- [ ] **Step 3: Commit**

```bash
git add src/chat_session.py tests/test_chat_session.py
git commit -m "feat: add ChatSession manager for multi-turn dialogue"
```

---

### Task 2: 修改 API — 添加 /api/chat 端点

**Files:**
- Modify: `src/api.py`

**Interfaces:**
- Consumes: `ChatSession` from `src.chat_session`, `Orchestrator` from `src.orchestrator`
- Produces: `POST /api/chat` → `{session_id, reply, itinerary, history}`

- [ ] **Step 1: Modify src/api.py**

```python
"""TripFlow FastAPI 后端"""

import logging
import time
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from src.orchestrator import Orchestrator
from src.chat_session import get_or_create_session

logger = logging.getLogger("tripflow")

app = FastAPI(title="TripFlow API")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


class PlanRequest(BaseModel):
    raw_query: str


class ChatRequest(BaseModel):
    query: str
    session_id: str | None = None


@app.post("/api/plan")
async def plan(req: PlanRequest):
    orch = Orchestrator()
    result = await orch.run(req.raw_query)
    if result.itinerary:
        return result.itinerary.model_dump()
    return {"error": "生成失败", "errors": result.errors}


@app.post("/api/chat")
async def chat(req: ChatRequest):
    session = get_or_create_session(req.session_id)
    session.add_message("user", req.query)
    logger.info(f"━━━ 收到对话请求: session={session.session_id}, query={req.query}")

    t0 = time.time()
    orch = Orchestrator()
    context = session.get_context()
    result = await orch.run(
        req.query,
        context=context,
        previous_itinerary=session.itinerary,
    )
    elapsed = time.time() - t0

    if result.itinerary and result.itinerary.status != "error":
        reply = f"已生成{len(result.itinerary.days)}天行程，总花费¥{result.itinerary.total_cost_estimate:.0f}"
        session.itinerary = result.itinerary
        session.add_message("assistant", reply)
        logger.info(f"━━━ 对话完成: {len(result.itinerary.days)}天, 耗时={elapsed:.1f}s")
        return {
            "session_id": session.session_id,
            "reply": reply,
            "itinerary": result.itinerary.model_dump(),
            "history": [m.model_dump() for m in session.messages],
        }

    reply = "生成失败，请重试"
    session.add_message("assistant", reply)
    logger.error(f"━━━ 对话失败: 耗时={elapsed:.1f}s, 错误={result.errors}")
    return {
        "session_id": session.session_id,
        "reply": reply,
        "itinerary": None,
        "history": [m.model_dump() for m in session.messages],
    }


@app.get("/api/health")
async def health():
    return {"status": "ok"}
```

- [ ] **Step 2: Test new endpoint**

```bash
cd /home/xiaoxin/TripFlow && uvicorn src.api:app --port 8000 &
sleep 3
curl -s -X POST http://localhost:8000/api/chat \
  -H "Content-Type: application/json" \
  -d '{"query": "东京玩3天预算5000"}' | python3 -c "import json,sys; d=json.load(sys.stdin); print('session:', d['session_id']); print('reply:', d['reply'][:50])"
```

- [ ] **Step 3: Commit**

```bash
git add src/api.py
git commit -m "feat: add /api/chat endpoint for multi-turn dialogue"
```

---

### Task 3: 修改 Orchestrator — 接受对话上下文

**Files:**
- Modify: `src/orchestrator.py`

**Interfaces:**
- Consumes: `context: str | None`, `previous_itinerary: Itinerary | None`
- Produces: modified `Orchestrator.run()` that passes context to agents

- [ ] **Step 1: Modify src/orchestrator.py**

Add `context` and `previous_itinerary` parameters to `Orchestrator.run()`, store them in `TripState`, and pass context to `plan_agent`.

```python
async def plan_node(state: TripState) -> dict:
    """行程规划节点"""
    if not state.parsed:
        return {"itinerary": Itinerary(title="无法生成行程", status="error")}
    logger.info(f"[{state.request_id}] 📋 阶段3/4：生成行程... 搜索数据={len(state.searches or {})}类, 攻略={len(state.knowledge or [])}条")
    t0 = time.time()
    try:
        llm = LLM()
        searches = state.searches or {}
        knowledge = state.knowledge or []
        itinerary = await plan_agent(
            llm, state.parsed, searches, knowledge,
            context=state.context,
            previous_itinerary=state.previous_itinerary,
        )
        if state.errors:
            itinerary.status = "partial"
        logger.info(f"[{state.request_id}] ✅ 行程生成完成: {len(itinerary.days)}天, ¥{itinerary.total_cost_estimate:.0f}, 总耗时={time.time()-t0:.1f}s")
        return {"itinerary": itinerary}
    except Exception as e:
        logger.error(f"[{state.request_id}] ❌ 行程生成失败: {e}")
        return {
            "itinerary": Itinerary(title="生成失败", status="error"),
            "errors": [f"行程规划失败: {e}"],
        }
```

Add `context` and `previous_itinerary` fields to `TripState` in `src/models.py`:

```python
class TripState(BaseModel):
    request_id: str
    raw_query: str
    parsed: Optional[ParsedConstraint] = None
    searches: Optional[dict] = None
    knowledge: Optional[list] = None
    itinerary: Optional[Itinerary] = None
    errors: Annotated[list[str], operator.add] = []
    context: Optional[str] = None          # 新增：对话上下文
    previous_itinerary: Optional[Itinerary] = None  # 新增：历史行程
```

Modify `Orchestrator.run()`:

```python
async def run(self, query: str, context: str | None = None,
              previous_itinerary: Itinerary | None = None) -> TripState:
    initial = TripState(
        request_id=f"req_{uuid.uuid4().hex[:8]}",
        raw_query=query,
        context=context,
        previous_itinerary=previous_itinerary,
    )
    result = await self.graph.ainvoke(initial)
    return TripState(**result)
```

- [ ] **Step 2: Run existing tests to verify no regression**

```bash
cd /home/xiaoxin/TripFlow && python -m pytest tests/ -v --tb=short -k "not (orchestrator_full or parse_agent_returns or plan_agent_returns or rag_agent_returns or search_agent_returns or llm_chat)"
```

- [ ] **Step 3: Commit**

```bash
git add src/orchestrator.py src/models.py
git commit -m "feat: pass conversation context and previous itinerary to orchestrator"
```

---

### Task 4: 修改 plan_agent — 注入对话上下文

**Files:**
- Modify: `src/agents/plan_agent.py`

**Interfaces:**
- Consumes: new `context: str | None`, `previous_itinerary: Itinerary | None` params
- Produces: `plan_agent(llm, parsed, searches, knowledge, context, previous_itinerary) -> Itinerary`

- [ ] **Step 1: Modify plan_agent.py**

```python
async def plan_agent(llm, parsed: ParsedConstraint, searches: dict,
                     knowledge: list, context: str | None = None,
                     previous_itinerary: Itinerary | None = None) -> Itinerary:
    """生成行程规划（支持多轮对话上下文）"""
    # 精简攻略知识
    knowledge_texts = []
    for k in knowledge:
        content = k.content if hasattr(k, 'content') else k.get('content', '')
        src = k.src if hasattr(k, 'src') else k.get('src', '')
        if len(content) > 150:
            content = content[:150] + '...'
        knowledge_texts.append(f"- {content} (来源: {src})")

    # 精简搜索结果
    flights_text = '; '.join([f"{f['airline']} ¥{f['price_cny']}" for f in searches.get('flights', [])])
    hotels_text = '; '.join([f"{h['name']} ¥{h['price_cny_per_night']}/晚" for h in searches.get('hotels', [])])
    attractions_text = '; '.join([f"{a['name']} ¥{a.get('cost', 0)}" for a in searches.get('attractions', [])])

    # 构建对话上下文块
    context_block = ""
    if context:
        context_block = f"""
对话历史（最近5轮）：
{context}
"""
    prev_itinerary_block = ""
    if previous_itinerary:
        prev_days = []
        for d in previous_itinerary.days:
            items_summary = "; ".join([f"{i.name}" for i in d.items[:3]])
            prev_days.append(f"  第{d.day_index}天({d.theme}): {items_summary}")
        prev_itinerary_block = f"""
上次生成的行程（共{len(previous_itinerary.days)}天，总花费¥{previous_itinerary.total_cost_estimate:.0f}）：
{chr(10).join(prev_days)}
"""

    context = f"""
用户需求：
- 目的地：{parsed.dest}
- 天数：{parsed.days}天
- 预算：{parsed.budget_cny}元
- 兴趣：{', '.join(parsed.interests)}
- 成员：{', '.join(parsed.members)}
- 其他约束：{'; '.join(parsed.constraints)}
{context_block}
{prev_itinerary_block}
搜索结果：
- 航班：{flights_text}
- 酒店：{hotels_text}
- 景点：{attractions_text}

攻略知识：
{chr(10).join(knowledge_texts)}
"""
    response = await llm.chat(SYSTEM_PROMPT, context)
    data = json.loads(response)
    return Itinerary(**data)
```

Also update the import at top to include `Itinerary`:

```python
import json
from src.models import ParsedConstraint, Itinerary
```

- [ ] **Step 2: Run tests**

```bash
cd /home/xiaoxin/TripFlow && python -m pytest tests/ -v --tb=short -k "not (orchestrator_full or parse_agent_returns or plan_agent_returns or rag_agent_returns or search_agent_returns or llm_chat)"
```

- [ ] **Step 3: Commit**

```bash
git add src/agents/plan_agent.py
git commit -m "feat: inject conversation context and previous itinerary into plan_agent"
```

---

### Task 5: ChatPanel 前端组件

**Files:**
- Create: `frontend/src/components/ChatPanel.vue`

**Interfaces:**
- Props: `messages: ChatMessage[]`, `loading: boolean`
- Emits: `send(query: string)`

- [ ] **Step 1: Write frontend/src/types/chat.ts**

```typescript
export interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
}
```

- [ ] **Step 2: Write ChatPanel.vue**

```vue
<template>
  <div class="chat-panel">
    <div class="chat-header">💬 对话</div>
    <div class="chat-messages" ref="messagesRef">
      <div
        v-for="(msg, i) in messages"
        :key="i"
        :class="['message', msg.role === 'user' ? 'user' : 'assistant']"
      >
        <div class="bubble">
          {{ msg.content }}
        </div>
      </div>
      <div v-if="loading" class="message assistant">
        <div class="bubble typing">🤔 正在思考...</div>
      </div>
    </div>
    <div class="chat-input">
      <el-input
        v-model="inputText"
        placeholder="输入你的想法..."
        :disabled="loading"
        @keyup.enter="handleSend"
      >
        <template #append>
          <el-button :disabled="!inputText.trim() || loading" @click="handleSend">
            发送
          </el-button>
        </template>
      </el-input>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, watch, nextTick } from 'vue'
import type { ChatMessage } from '../types/chat'

const props = defineProps<{
  messages: ChatMessage[]
  loading: boolean
}>()

const emit = defineEmits<{ send: [query: string] }>()

const inputText = ref('')
const messagesRef = ref<HTMLElement | null>(null)

function handleSend() {
  if (inputText.value.trim() && !props.loading) {
    emit('send', inputText.value.trim())
    inputText.value = ''
  }
}

// 新消息时自动滚到底部
watch(() => props.messages.length, async () => {
  await nextTick()
  if (messagesRef.value) {
    messagesRef.value.scrollTop = messagesRef.value.scrollHeight
  }
})
</script>

<style scoped>
.chat-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  background: #fff;
}
.chat-header {
  padding: 16px 20px;
  font-size: 16px;
  font-weight: 500;
  border-bottom: 1px solid #e4e7ed;
}
.chat-messages {
  flex: 1;
  overflow-y: auto;
  padding: 16px 20px;
}
.message {
  margin-bottom: 16px;
  display: flex;
}
.message.user {
  justify-content: flex-end;
}
.message.assistant {
  justify-content: flex-start;
}
.bubble {
  max-width: 80%;
  padding: 10px 14px;
  border-radius: 12px;
  font-size: 14px;
  line-height: 1.5;
  white-space: pre-wrap;
}
.message.user .bubble {
  background: #409eff;
  color: #fff;
  border-bottom-right-radius: 4px;
}
.message.assistant .bubble {
  background: #f0f2f5;
  color: #303133;
  border-bottom-left-radius: 4px;
}
.typing {
  color: #909399 !important;
}
.chat-input {
  padding: 12px 16px;
  border-top: 1px solid #e4e7ed;
}
</style>
```

- [ ] **Step 3: Verify build**

```bash
cd /home/xiaoxin/TripFlow/frontend && npx vue-tsc --noEmit 2>&1 | head -20
```

- [ ] **Step 4: Commit**

```bash
git add frontend/src/components/ChatPanel.vue frontend/src/types/chat.ts
git commit -m "feat: add ChatPanel component for multi-turn dialogue UI"
```

---

### Task 6: 修改 InputPanel — 适配对话模式

**Files:**
- Modify: `frontend/src/components/InputPanel.vue`

**Changes:**
- 首页使用：保留现有输入框 + 示例按钮 + 提交按钮
- 对话中使用：ChatPanel 接管输入，InputPanel 不再显示
- 添加 `mode` prop 区分"首页"和"对话"模式

- [ ] **Step 1: Modify InputPanel.vue**

Add `mode: 'landing' | 'chat'` prop. In landing mode, show the full input panel. In chat mode, only show examples (the actual input is in ChatPanel).

Structure change:
```vue
<template>
  <div :class="['input-panel', mode]">
    <template v-if="mode === 'landing'">
      <!-- 首页大输入框 -->
      <div class="landing-content">
        <h1 class="logo">🧳 TripFlow</h1>
        <p class="subtitle">说一句话，出行程单</p>
        <el-input
          v-model="inputText"
          type="textarea"
          :rows="3"
          placeholder="输入你的旅行需求，比如：东京玩3天预算5000喜欢美食"
          :disabled="loading"
          class="landing-input"
        />
        <div class="examples">
          <el-button v-for="ex in examples" :key="ex" size="small" @click="fillExample(ex)">
            {{ ex }}
          </el-button>
        </div>
        <el-button type="primary" :loading="loading" :disabled="!inputText.trim()" @click="handleSubmit" size="large">
          {{ loading ? '生成中...' : '生成行程' }}
        </el-button>
      </div>
    </template>
  </div>
</template>
```

- [ ] **Step 2: Commit**

```bash
git add frontend/src/components/InputPanel.vue
git commit -m "refactor: adapt InputPanel for landing/chat modes"
```

---

### Task 7: 重写 App.vue — 新布局

**Files:**
- Modify: `frontend/src/App.vue`

**Changes:**
- 管理"首页"和"对话中"两种状态
- 首页：居中显示 InputPanel（landing 模式）
- 对话后：左侧（上行程 + 下地图），右侧 ChatPanel
- 调用 `/api/chat` 端点
- 管理 session_id

- [ ] **Step 1: Write new App.vue**

```vue
<template>
  <div :class="['app-container', { started }]">
    <!-- 首页 -->
    <div v-if="!started" class="landing-page">
      <InputPanel
        mode="landing"
        :loading="loading"
        :steps="steps"
        :activeStep="activeStep"
        :error="error"
        @submit="handleSubmit"
        @fill-example="handleSubmit"
      />
    </div>

    <!-- 对话中 -->
    <template v-else>
      <div class="left-panel">
        <div class="itinerary-section">
          <ItineraryCard :itinerary="itinerary" @poi-click="handlePOIClick" />
        </div>
        <div class="map-section">
          <ItineraryMap :items="allPOIItems" :activeItem="activePOI" />
        </div>
      </div>
      <div class="right-panel">
        <ChatPanel :messages="messages" :loading="loading" @send="handleSend" />
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { ref, computed } from 'vue'
import axios from 'axios'
import type { Itinerary, PlanItem } from './types/itinerary'
import type { ChatMessage } from './types/chat'
import InputPanel from './components/InputPanel.vue'
import ItineraryCard from './components/ItineraryCard.vue'
import ItineraryMap from './components/ItineraryMap.vue'
import ChatPanel from './components/ChatPanel.vue'

const started = ref(false)
const loading = ref(false)
const sessionId = ref<string | null>(null)
const messages = ref<ChatMessage[]>([])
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
  started.value = true
  await handleSend(query)
}

async function handleSend(query: string) {
  loading.value = true
  error.value = null
  const progressTimer = simulateProgress()

  try {
    const response = await axios.post('/api/chat', {
      query,
      session_id: sessionId.value,
    }, { timeout: 180000 })

    sessionId.value = response.data.session_id
    messages.value = response.data.history
    itinerary.value = response.data.itinerary
    clearInterval(progressTimer)
    activeStep.value = 4
  } catch (e: any) {
    clearInterval(progressTimer)
    const errMsg = e.code === 'ECONNABORTED' ? '请求超时，请重试'
      : e.response ? `服务器错误 (${e.response.status})`
      : '无法连接服务器，请确认后端已启动'
    messages.value.push({ role: 'assistant', content: errMsg })
    error.value = errMsg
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
  height: 100vh;
  display: flex;
  flex-direction: column;
}
.app-container.started {
  flex-direction: row;
}
.landing-page {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100vh;
  background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
}
.left-panel {
  width: 55%;
  display: flex;
  flex-direction: column;
  background: #f5f7fa;
}
.itinerary-section {
  flex: 1;
  overflow-y: auto;
  background: #fff;
  margin: 8px;
  border-radius: 8px;
}
.map-section {
  height: 300px;
  margin: 0 8px 8px 8px;
  border-radius: 8px;
  overflow: hidden;
}
.right-panel {
  width: 45%;
  border-left: 1px solid #e4e7ed;
}
</style>
```

- [ ] **Step 2: Verify build**

```bash
cd /home/xiaoxin/TripFlow/frontend && npx vue-tsc --noEmit 2>&1 | head -20
```

- [ ] **Step 3: Commit**

```bash
git add frontend/src/App.vue
git commit -m "feat: restructure App.vue with landing/chat layout and multi-turn API"
```

---

### Task 8: 修复地图瓦片源

**Files:**
- Modify: `frontend/src/components/ItineraryMap.vue`

**Changes:**
- 将 OSM 瓦片 URL 替换为 Esri World Street Map（国内加载更快，免费）

- [ ] **Step 1: Update tile URL in ItineraryMap.vue**

```diff
- url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
+ url="https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}"
```

- [ ] **Step 2: Remove the unused `mapContainer` ref if present**

- [ ] **Step 3: Verify build**

```bash
cd /home/xiaoxin/TripFlow/frontend && npx vue-tsc --noEmit 2>&1 | head -10
```

- [ ] **Step 4: Commit**

```bash
git add frontend/src/components/ItineraryMap.vue
git commit -m "fix: replace OSM tile source with Esri for faster loading in China"
```

---

### Task 9: 集成测试与验证

- [ ] **Step 1: Run unit tests**

```bash
cd /home/xiaoxin/TripFlow && python -m pytest tests/ -v --tb=short -k "not (orchestrator_full or parse_agent_returns or plan_agent_returns or rag_agent_returns or search_agent_returns or llm_chat)"
```

- [ ] **Step 2: Start backend**

```bash
cd /home/xiaoxin/TripFlow && uvicorn src.api:app --reload --port 8000
```

- [ ] **Step 3: Test chat endpoint**

```bash
curl -s -X POST http://localhost:8000/api/chat \
  -H "Content-Type: application/json" \
  -d '{"query": "东京玩3天预算5000"}' | python3 -c "import json,sys; d=json.load(sys.stdin); print('Session:', d['session_id']); print('Reply:', d['reply']); print('Days:', len(d['itinerary']['days']) if d['itinerary'] else 'None')"
```

- [ ] **Step 4: Test multi-turn (second query)**

```bash
SESSION=$(curl -s -X POST http://localhost:8000/api/chat \
  -H "Content-Type: application/json" \
  -d '{"query": "东京玩3天预算5000"}' | python3 -c "import json,sys; print(json.load(sys.stdin)['session_id'])")
echo "Session: $SESSION"
curl -s -X POST http://localhost:8000/api/chat \
  -H "Content-Type: application/json" \
  -d "{\"query\": \"第二天放慢点\", \"session_id\": \"$SESSION\"}" | python3 -c "import json,sys; d=json.load(sys.stdin); print('History count:', len(d['history'])); print('Reply:', d['reply'])"
```

- [ ] **Step 5: Build frontend**

```bash
cd /home/xiaoxin/TripFlow/frontend && npx vite build 2>&1 | tail -5
```

- [ ] **Step 6: Commit final changes**

```bash
git add -A
git commit -m "feat: complete multi-turn chat and UI redesign"