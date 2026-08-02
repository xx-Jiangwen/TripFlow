# 多轮对话与界面改版设计文档

> 对应 PRD：TripFlow 产品需求文档 v0.1
> 日期：2026-08-02
> 状态：已批准待实现

## 1. 改版目标

1. **多轮对话**：用户以聊天方式持续与 TripFlow 交互，系统保留上下文，支持"修改行程"等连续需求
2. **界面重构**：首页只有输入框，对话后切换为"左侧行程+地图，右侧对话历史"的布局
3. **地图修复**：替换 OSM 瓦片源为 Esri，解决国内加载慢的问题

## 2. 页面布局

### 首页状态
```
┌──────────────────────────────────────────────┐
│                                              │
│              🧳 TripFlow                     │
│        说一句话，出行程单                      │
│                                              │
│         ┌────────────────────────┐           │
│         │  输入旅行需求...        │           │
│         └────────────────────────┘           │
│                                              │
│    [东京玩3天预算5000]  [大阪4天美食]  [京都]  │
│                                              │
└──────────────────────────────────────────────┘
```

### 对话状态
```
┌──────────────────────────────────┬──────────────────────────────┐
│  📅 行程单                      │  💬 对话                     │
│  ┌────────────────────────────┐ │  ┌──────────────────────────┐ │
│  │ 总花费: ¥2980              │ │  │ 💬 用户: 东京玩3天...    │ │
│  │                            │ │  │                          │ │
│  │ 第1天 · 浅草               │ │  │ 🤖 系统: 已生成行程...   │ │
│  │  🏯 浅草寺 10:00           │ │  │                          │ │
│  │  🍜 仲见世 12:00           │ │  │ 💬 用户: 第二天放慢点    │ │
│  │  🏨 浅草酒店               │ │  │                          │ │
│  │                            │ │  │ 🤖 系统: 已调整...       │ │
│  │ 第2天 · 银座               │ │  │                          │ │
│  │  🏯 筑地市场 08:00         │ │  │ ┌──────────────────────┐ │ │
│  │  🍜 海鲜午餐 12:00         │ │  │ │ [输入框]              │ │
│  └────────────────────────────┘ │  │ └──────────────────────┘ │ │
│  🗺️ 地图                      │  └──────────────────────────┘ │
│  ┌────────────────────────────┐ │                              │
│  │      Leaflet + Esri        │ │                              │
│  │   📍浅草寺  📍筑地市场     │ │                              │
│  └────────────────────────────┘ │                              │
└──────────────────────────────────┴──────────────────────────────┘
```

## 3. 后端设计

### 3.1 新增文件：src/chat_session.py

```python
from pydantic import BaseModel
from src.models import Itinerary


class ChatMessage(BaseModel):
    role: str  # "user" | "assistant"
    content: str  # 对话文本


class ChatSession(BaseModel):
    session_id: str
    messages: list[ChatMessage] = []
    itinerary: Itinerary | None = None

    def add_message(self, role: str, content: str):
        self.messages.append(ChatMessage(role=role, content=content))

    def get_context(self) -> str:
        """取最近5轮对话作为上下文（5轮=10条消息）"""
        recent = self.messages[-10:]
        lines = [f"{'用户' if m.role == 'user' else '系统'}: {m.content[:200]}" for m in recent]
        return "\n".join(lines)


# 内存存储（单用户，v1 够用）
_sessions: dict[str, ChatSession] = {}


def get_or_create_session(session_id: str | None = None) -> ChatSession:
    if session_id and session_id in _sessions:
        return _sessions[session_id]
    import uuid
    new_session = ChatSession(session_id=f"sess_{uuid.uuid4().hex[:8]}")
    _sessions[new_session.session_id] = new_session
    return new_session
```

### 3.2 修改 API：src/api.py

```python
@app.post("/api/chat")
async def chat(req: ChatRequest):
    session = get_or_create_session(req.session_id)
    session.add_message("user", req.query)

    # 构建上下文（最近5轮对话）
    context = session.get_context()

    # 调用 Orchestrator（传入上下文 + 历史行程）
    orch = Orchestrator()
    result = await orch.run(
        query=req.query,
        context=context,
        previous_itinerary=session.itinerary,
    )

    # 更新会话
    reply = f"已生成{len(result.itinerary.days)}天行程，总花费¥{result.itinerary.total_cost_estimate:.0f}"
    session.itinerary = result.itinerary
    session.add_message("assistant", reply)

    return ChatResponse(
        session_id=session.session_id,
        reply=reply,
        itinerary=result.itinerary.model_dump(),
        history=[m.model_dump() for m in session.messages],
    )
```

### 3.3 修改 Orchestrator：src/orchestrator.py

Orchestrator 接受可选参数：
- `context: str | None` — 最近5轮对话
- `previous_itinerary: Itinerary | None` — 上次生成的行程

修改 plan_agent 的 prompt，注入对话上下文和历史行程，让 LLM 知道"基于之前的行程，这次要修改什么"。

## 4. 前端设计

### 4.1 组件变更

| 文件 | 操作 |
|------|------|
| `App.vue` | 重写：首页/对话两种状态切换 |
| `InputPanel.vue` | 保留，嵌入首页和聊天底部 |
| `ChatPanel.vue` | **新建**：右侧聊天气泡列表 |
| `ItineraryCard.vue` | 保留，移到左侧上半 |
| `ItineraryMap.vue` | 保留，改为左侧下半，瓦片源换 Esri |

### 4.2 App.vue 状态管理

```typescript
const started = ref(false)         // 是否已开始对话
const sessionId = ref<string | null>(null)
const messages = ref<ChatMessage[]>([])
const itinerary = ref<Itinerary | null>(null)
const loading = ref(false)
```

### 4.3 ChatPanel.vue 组件

- 右侧占满高度
- 消息列表：用户气泡（右对齐，蓝色） + 系统气泡（左对齐，灰色）
- 每条消息显示时间戳
- 底部固定输入框（与 InputPanel 共享）
- 新消息自动滚到底部

### 4.4 地图瓦片源

```typescript
// 从 OSM 换为 Esri（国内加载更快）
const tileUrl = 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}'
```

## 5. 数据流

```
用户输入 → App.vue → POST /api/chat → ChatSession 管理上下文
                                          ↓
                                    Orchestrator.run(query, context, previous_itinerary)
                                          ↓
                                    Itinerary + reply
                                          ↓
App.vue 更新:
  ├─ itinerary → 左侧 ItineraryCard + ItineraryMap
  ├─ messages → 右侧 ChatPanel（追加新消息）
  └─ 输入框保持，等待下一轮
```

## 6. 错误处理

| 场景 | 处理 |
|------|------|
| 第一轮提交 | 不传 session_id，后端自动创建 |
| 后续提交 | 传 session_id，后端读取上下文 |
| 请求超时 | 显示"请求超时，请重试"，保留上次对话 |
| 后端错误 | 系统气泡显示"生成失败，请重试" |
| 空输入提交 | 按钮禁用，提示"请输入内容" |

## 7. 文件变更清单

| 文件 | 操作 |
|------|------|
| `src/chat_session.py` | 新增 |
| `src/api.py` | 修改（加 /api/chat 端点） |
| `src/orchestrator.py` | 修改（接受 context/previous_itinerary） |
| `src/agents/plan_agent.py` | 修改（注入对话上下文） |
| `frontend/src/App.vue` | 重写 |
| `frontend/src/components/ChatPanel.vue` | 新增 |
| `frontend/src/components/InputPanel.vue` | 修改 |
| `frontend/src/components/ItineraryMap.vue` | 修改（瓦片源） |