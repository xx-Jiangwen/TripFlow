# TripFlow 混合记忆架构设计文档

> 版本：v0.3 | 日期：2026-08-07 | 状态：Approved
> 关联 PRD：[TripFlow PRD](../../../TripFlow_产品需求文档.md)
> 关联架构：[ARCHITECTURE.md](../../../ARCHITECTURE.md)

---

## 目录

1. [总览与背景](#1-总览与背景)
2. [整体架构](#2-整体架构)
3. [存储层设计](#3-存储层设计)
4. [数据模型](#4-数据模型)
5. [接口契约](#5-接口契约)
6. [执行时序](#6-执行时序)
7. [一致性兜底](#7-一致性兜底)
8. [错误处理](#8-错误处理)
9. [容器化部署](#9-容器化部署)

---

## 1. 总览与背景

### 1.1 目标

在 TripFlow 中落地 **生产级 Agent 混合记忆架构**，实现：

- **短期记忆**：对话上下文 + Session 动态状态机，不丢失会话内核心信息
- **长期记忆**：强事实（MySQL）+ 半结构化/非结构化（ES 统一检索），跨会话持久化
- **异步惰性更新**：事件驱动的记忆更新，不阻塞主链路
- **一致性兜底**：4 层兜底，保证记忆数据准确可靠

### 1.2 设计原则

1. **ES 统一检索层** —— BM25 关键字搜索 + `dense_vector` kNN 向量搜索，RRF 融合排序，替代 Chroma + Milvus
2. **Session State 永不丢失核心信息** —— 用户在当前会话中说的约束写入 Redis Session State，优先级高于 MySQL 旧数据
3. **读写分离** —— 主链路只读，旁路只写，互不阻塞
4. **异步惰性更新** —— 仅"状态变更"事件触发 MQ，不做定时全量总结
5. **大模型是计算节点，不是存储节点** —— 记忆提取、过滤、排序全由存储组件完成

### 1.3 记忆分类

| 层级 | 记忆类型 | 存储 | 优先级 | 准确性要求 |
|------|----------|------|--------|-----------|
| L1 | 强事实结构化数据 | MySQL | 最高 | 100% 零容错 |
| L2 | 半结构化长文本 | ES (BM25) | 高 | 关键字精确召回 |
| L3 | 非结构化模糊语义 | ES (dense_vector) | 低 | 语义补充 |
| L4 | 短期对话上下文 | Redis | 基础 | 连贯性保障 |

---

## 2. 整体架构

```
┌───────────────────────────────────────────────────────────────────────────┐
│                          TripFlow 混合记忆架构                              │
│                                                                           │
│  ┌───────────────────────────────────────────────────────────────────┐   │
│  │                    主链路 · 同步 (RT < 500ms)                      │   │
│  │                                                                   │   │
│  │  用户请求                                                         │   │
│  │     │                                                             │   │
│  │     ├──① Redis: 取短期对话缓存 + Session State                    │   │
│  │     │    (Session State: 会话内不可丢失的核心信息)                  │   │
│  │     │                                                             │   │
│  │     ├──② MySQL: 取用户强事实标签（饮食禁忌、预算偏好、风格等）      │   │
│  │     │                                                             │   │
│  │     ├──③ ES: 混合检索（BM25 + 向量 RRF 融合）                     │   │
│  │     │    ├── guide: 攻略知识（BM25 精确匹配城市/景点）              │   │
│  │     │    ├── history: 用户历史行程（BM25 + 向量）                   │   │
│  │     │    ├── note: 用户个人笔记（向量为主）                         │   │
│  │     │    └── preference: 隐性偏好（向量为主，低置信度）             │   │
│  │     │                                                             │   │
│  │     └──④ 优先级组装 → LLM 推理                                     │   │
│  │         MySQL 强事实 > Session State > ES 精确 > ES 向量 > 对话缓存 │   │
│  └───────────────────────────────────────────────────────────────────┘   │
│                                                                           │
│  ┌───────────────────────────────────────────────────────────────────┐   │
│  │                    旁路 · 异步 (事件驱动)                          │   │
│  │                                                                   │   │
│  │  用户输入 + LLM 输出                                               │   │
│  │     │                                                             │   │
│  │     └──⑤ Redis Streams (MQ)                                       │   │
│  │              │                                                     │   │
│  │              └──⑥ 轻量分类器：是否有状态变更/新事实？                │   │
│  │                      ├── 否 → 丢弃                                │   │
│  │                      └── 是 → 解析为结构化指令                      │   │
│  │                              ├── MySQL 更新（强事实变更）           │   │
│  │                              ├── ES 索引更新（经验/偏好）           │   │
│  │                              └── Redis 临时缓存清理 (ACK)          │   │
│  └───────────────────────────────────────────────────────────────────┘   │
│                                                                           │
│  ┌───────────────────────────────────────────────────────────────────┐   │
│  │                    一致性兜底                                      │   │
│  │                                                                   │   │
│  │  ① Session State 永远优先于 MySQL 旧数据                          │   │
│  │  ② 关键数据（饮食禁忌等）同步写入 MySQL，不走 MQ                   │   │
│  │  ③ 双写 Redis 临时缓存（5min TTL），MQ 消费后 ACK 清理            │   │
│  │  ④ 版本号乐观锁，防止脏覆盖                                       │   │
│  └───────────────────────────────────────────────────────────────────┘   │
└───────────────────────────────────────────────────────────────────────────┘
```

### 2.1 模块结构

```
src/memory/                          # 新增：记忆系统模块
├── __init__.py
├── models.py                        # 记忆体数据模型
├── mysql_store.py                   # MySQL 强事实读写
├── es_store.py                      # ES 混合检索（BM25 + 向量 + RRF）
├── redis_store.py                   # Redis 短期对话 + Session State
├── memory_mq.py                     # Redis Streams 消息队列
└── memory_orch.py                   # 记忆编排器（主链路 + 旁路调度）

src/ 改动：
├── chat_session.py                  # 改造：内存存储 → Redis 存储
├── orchestrator.py                  # 增加记忆组装节点
├── api.py                           # 增加 user_id 参数
└── models.py                        # TripState 增加 memory 字段
```

---

## 3. 存储层设计

### 3.1 MySQL — 强事实层

**`users` 用户表**
```sql
CREATE TABLE users (
    user_id      VARCHAR(64) PRIMARY KEY,
    nickname     VARCHAR(64),
    created_at   DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at   DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
);
```

**`user_profiles` 用户画像表（核心强事实，带版本号乐观锁）**
```sql
CREATE TABLE user_profiles (
    user_id             VARCHAR(64) PRIMARY KEY,
    dietary_restrictions JSON  NOT NULL,   -- ["不吃海鲜", "素食"]
    travel_style        VARCHAR(32),       -- 穷游/舒适/奢华
    budget_pref_cny     INT,               -- 预算偏好上限
    interests           JSON,              -- ["美食", "慢节奏"]
    travel_companions   JSON,              -- ["成人", "老人"]
    version             INT NOT NULL DEFAULT 0,  -- 乐观锁
    created_at          DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at          DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
);
```

**`travel_history` 旅行历史表**
```sql
CREATE TABLE travel_history (
    history_id     VARCHAR(64) PRIMARY KEY,
    user_id        VARCHAR(64) NOT NULL,
    destination    VARCHAR(64),
    start_date     DATE,
    days           INT,
    itinerary_id   VARCHAR(64),   -- 关联行程
    notes          TEXT,          -- 用户事后评价/总结
    created_at     DATETIME DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_user (user_id)
);
```

### 3.2 ElasticSearch — 统一检索层

**ES 配置：**
- 版本：8.11+
- 分词：`ik_max_word`（中文） + `standard`（英文）
- 向量维度：768
- 单节点模式（开发环境）

**索引 `tripflow_memory`**
```json
{
  "settings": {
    "number_of_shards": 1,
    "number_of_replicas": 0,
    "analysis": {
      "analyzer": {
        "ik_analyzer": { "type": "custom", "tokenizer": "ik_max_word" }
      }
    }
  },
  "mappings": {
    "dynamic": "strict",
    "properties": {
      "user_id":        { "type": "keyword", "null_value": "__system__" },
      "content":        { "type": "text", "analyzer": "ik_analyzer" },
      "content_vector": {
        "type": "dense_vector",
        "dims": 768,
        "index": true,
        "similarity": "cosine"
      },
      "type":           { "type": "keyword" },
      "city":           { "type": "keyword" },
      "tags":           { "type": "keyword" },
      "confidence":     { "type": "float" },
      "source":         { "type": "keyword" },
      "created_at":     { "type": "date" }
    }
  }
}
```

**文档类型（`type` 字段）：**

| type | 内容 | 检索策略 | 检索优先级 |
|------|------|---------|-----------|
| `guide` | 攻略知识（东京攻略.md 等，user_id=__system__） | BM25 为主 | 高 |
| `history` | 用户历史行程描述 | BM25 + 向量 | 中 |
| `note` | 用户个人旅行笔记 | 向量为主 | 中 |
| `preference` | 用户隐性偏好（低置信度） | 向量为主 | 低 |

**混合检索查询：**
```json
{
  "query": {
    "bool": {
      "must": [
        { "term": { "user_id": "user_123" } },
        { "match": { "content": "海鲜" } }
      ]
    }
  },
  "knn": {
    "field": "content_vector",
    "query_vector": [/* embedding */],
    "k": 10,
    "num_candidates": 100,
    "filter": { "term": { "user_id": "user_123" } }
  },
  "rank": { "rrf": { "rank_constant": 60 } },
  "size": 10
}
```

### 3.3 Redis — 短期记忆层

**Key 设计：**

| Key | 结构 | TTL | 说明 |
|-----|------|-----|------|
| `session:{sid}:dialogue` | List（左侧插入） | 30min | 最近 5-10 轮对话原始记录 |
| `session:{sid}:state` | Hash | 对话期间（续期） | Session 动态状态机 |
| `user:{uid}:temp` | String (JSON) | 5min | 双写临时缓存（一致性兜底） |
| `stream:memory` | Stream | 持久 | 异步记忆落盘 MQ |

**Session State Hash 示例：**
```
session:sess_abc123:state
  dest          → "东京"
  days          → "3"
  budget_cny    → "5000"
  dietary       → "不吃海鲜"   ← 会话内新增，优先级最高
  constraints   → "第二天放慢"
  updated_at    → "1690000000"
```

**Redis Streams 消息格式：**
```json
{
  "event_id": "evt_xxxx",
  "user_id": "user_123",
  "session_id": "sess_abc123",
  "query": "我不吃海鲜",
  "response": "已生成行程...",
  "timestamp": 1690000000.123
}
```

---

## 4. 数据模型

### 4.1 Python 数据模型（`src/memory/models.py`）

```python
from pydantic import BaseModel
from typing import Optional


class UserProfile(BaseModel):
    """用户画像 — MySQL 强事实"""
    user_id: str
    dietary_restrictions: list[str] = []
    travel_style: Optional[str] = None
    budget_pref_cny: Optional[int] = None
    interests: list[str] = []
    travel_companions: list[str] = []
    version: int = 0


class MemoryDocument(BaseModel):
    """ES 统一记忆文档"""
    user_id: Optional[str] = None       # None = __system__（攻略知识）
    content: str
    doc_type: str                        # guide / history / note / preference
    city: Optional[str] = None
    tags: list[str] = []
    embedding: Optional[list[float]] = None
    confidence: float = 1.0              # 置信度
    source: Optional[str] = None         # 来源标注


class SessionState(BaseModel):
    """Redis Session 动态状态机"""
    dest: Optional[str] = None
    days: Optional[int] = None
    budget_cny: Optional[int] = None
    dietary: list[str] = []
    constraints: list[str] = []
    updated_at: float = 0.0


class MemoryContext(BaseModel):
    """主链路记忆组装结果 — 注入 Prompt 的完整上下文"""
    profile: Optional[UserProfile] = None
    state: Optional[SessionState] = None
    es_docs: list[MemoryDocument] = []
    dialogue: str = ""


class MemoryEvent(BaseModel):
    """MQ 记忆更新事件"""
    event_id: str
    user_id: str
    session_id: str
    query: str
    response: str
    timestamp: float
```

### 4.2 TripState 扩展

```python
# src/models.py 中 TripState 增加字段
class TripState(BaseModel):
    # ... 原有字段 ...
    memory_context: Optional[MemoryContext] = None  # 新增：记忆上下文
```

---

## 5. 接口契约

### 5.1 MemoryOrch — 主链路记忆组装

```python
class MemoryOrch:
    """记忆编排器：主链路同步读取 + 旁路异步更新"""

    async def assemble_memory(
        self, user_id: str, session_id: str, query: str
    ) -> MemoryContext:
        """并发读取 Redis + MySQL + ES，返回组装好的记忆上下文

        并发策略：
        - Redis 和 MySQL 必须成功（核心记忆）
        - ES 允许降级（补充记忆，失败不影响主链路）
        """
        ...

    async def update_memory_async(
        self, user_id: str, session_id: str, query: str, response: str
    ):
        """投递异步记忆更新事件到 MQ（旁路，不阻塞）"""
        ...
```

### 5.2 MySQL Store

```python
class MySQLStore:
    async def get_profile(self, user_id: str) -> UserProfile | None: ...
    async def upsert_profile(self, profile: UserProfile) -> bool:
        """带乐观锁的更新，返回是否成功"""
        ...
    async def add_travel_history(self, user_id: str, ...): ...
```

### 5.3 ES Store

```python
class ESStore:
    async def hybrid_search(
        self, user_id: str | None, query: str,
        embedding: list[float], top_k: int = 10
    ) -> list[MemoryDocument]:
        """BM25 + 向量混合检索，RRF 融合"""
        ...

    async def index_document(self, doc: MemoryDocument): ...
    async def delete_document(self, doc_id: str): ...
    async def index_guide_chunks(self, guide_dir: str):
        """索引攻略知识（替代原有 Chroma 索引）"""
        ...
```

### 5.4 Redis Store

```python
class RedisStore:
    # --- 对话缓存 ---
    async def push_dialogue(self, session_id: str, role: str, content: str): ...
    async def get_dialogue(self, session_id: str, limit: int = 10) -> list: ...

    # --- Session State ---
    async def get_state(self, session_id: str) -> SessionState | None: ...
    async def update_state(self, session_id: str, state: SessionState): ...

    # --- 临时缓存（一致性兜底） ---
    async def set_temp_cache(self, user_id: str, data: dict, ttl: int = 300): ...
    async def get_temp_cache(self, user_id: str) -> dict | None: ...
    async def delete_temp_cache(self, user_id: str): ...
```

### 5.5 Memory MQ

```python
class MemoryMQ:
    """基于 Redis Streams 的异步记忆更新消息队列"""

    async def publish(self, event: MemoryEvent):
        """投递记忆更新事件"""
        ...

    async def consume(self, callback: Callable[[MemoryEvent], Awaitable[None]]):
        """消费循环：轻量分类 → 路由 → 落盘"""
        ...
```

### 5.6 API 扩展

```python
# POST /api/chat 请求体扩展
class ChatRequest(BaseModel):
    query: str
    session_id: str | None = None
    user_id: str | None = None       # 新增：用户标识（首次为空，后端自动创建）
```

---

## 6. 执行时序

### 6.1 第一轮对话（新会话 + 新事实）

```
用户："东京玩3天，我不吃海鲜"
    │
    ├── 主链路同步 ──────────────────────────────────────────
    │  ① API 创建新 user_id + session_id
    │  ② MemoryOrch.assemble_memory()
    │     ├── Redis: 新会话，创建 Session State（空）
    │     ├── MySQL: 新用户，profile 为空
    │     ├── ES: 检索东京攻略（BM25 精确匹配）
    │     └── 组装 MemoryContext → Prompt
    │  ③ Orchestrator.run() → LLM 推理 → 生成行程
    │  ④ 返回给用户
    │
    └── 旁路异步 ────────────────────────────────────────────
      ⑤ MemoryOrch.update_memory_async() → Redis Streams
      ⑥ 轻量分类器：检测到"不吃海鲜"→ 新事实
      ⑦ 解析为结构化指令：
         ├── MySQL: 同步写入 dietary_restrictions=["不吃海鲜"]
         │           （关键数据不走 MQ，直接同步写入）
         ├── ES: 索引 preference 文档
         └── Redis: 清理临时缓存
```

### 6.2 第二轮对话（同会话内修改）

```
用户："第二天放慢点"
    │
    ├── 主链路同步 ──────────────────────────────────────────
    │  ① MemoryOrch.assemble_memory()
    │     ├── Redis: Session State 中已有 dest=东京, dietary=不吃海鲜
    │     ├── MySQL: 已有 dietary_restrictions=["不吃海鲜"]
    │     ├── ES: 混合检索
    │     └── 优先级组装：
    │         Session State(dietary=不吃海鲜) = MySQL(dietary=不吃海鲜)
    │         → 正确记住"不吃海鲜"
    │  ② plan_agent 参考上次行程 + "第二天放慢"→ 调整行程
    │
    └── 旁路异步 ────────────────────────────────────────────
      ③ 检测到"第二天放慢"→ 状态变更
      ④ 更新 Session State.constraints += "第二天放慢"
```

### 6.3 跨会话对话（用户再次回来）

```
用户（新会话）："帮我规划一个大阪行程"
    │
    ├── 主链路同步 ──────────────────────────────────────────
    │  ① MemoryOrch.assemble_memory()
    │     ├── Redis: 新会话，Session State 为空
    │     ├── MySQL: 查询到 user_profiles.dietary_restrictions=["不吃海鲜"]
    │     │          → 跨会话记住！注入 Prompt
    │     ├── ES: 检索大阪攻略 + 用户历史经验
    │     └── Prompt 注入："用户饮食禁忌：不吃海鲜"
    │  ② LLM 推理 → 行程不包含海鲜相关推荐
    │
    └── 旁路异步 ────────────────────────────────────────────
      ③ 检测到无新状态变更 → 丢弃消息
```

### 6.4 状态变更冲突（用户改变主意）

```
用户本轮："我改主意了，可以吃海鲜"
    │
    ├── 主链路同步 ──────────────────────────────────────────
    │  ① Redis: Session State 中 dietary=不吃海鲜（旧）
    │  ② MySQL: dietary_restrictions=["不吃海鲜"]（旧）
    │  ③ 注意：此时主链路读到的是旧数据！
    │
    ├── 一致性兜底触发 ──────────────────────────────────────
    │  ④ 关键数据同步写入：MySQL 直接 UPDATE
    │     dietary_restrictions=[]（不走 MQ）
    │  ⑤ 双写 Redis 临时缓存：user:{uid}:temp → dietary=[]
    │     TTL=5min，主链路优先读此缓存
    │  ⑥ 更新 Session State：dietary=[] → 优先级最高
    │
    └── 结果：主链路读 Session State(dietary=[]) → 正确
        ✅ 状态一致，未出现旧数据导致的错误推荐
```

---

## 7. 一致性兜底

### 7.1 4 层兜底机制

| 层 | 机制 | 说明 | 场景 |
|----|------|------|------|
| **L1** | Session State 永远优先 | 同 Session 内，用户新提交的状态变更写入 Session State，优先级永久高于 MySQL 旧数据 | 会话内改主意 |
| **L2** | 关键数据同步写入 | 饮食禁忌、手机号、安全类数据直接同步 UPDATE MySQL，不经过 MQ 异步 | 零容错数据 |
| **L3** | 双写 Redis 临时缓存 | 状态变更时，同时写入 Redis 临时缓存（5min TTL），主链路优先读，MQ 消费后 ACK 清理 | MQ 积压期间 |
| **L4** | 版本号乐观锁 | `user_profiles.version` 每次更新匹配，失败重试 3 次后写日志 | 并发更新冲突 |

### 7.2 优先级决定

```
记忆读取优先级（从高到低）：
  1. Session State（会话内最新状态）
  2. Redis 临时缓存（双写兜底，5min TTL）
  3. MySQL 强事实（用户画像）
  4. ES 精确检索（BM25 结果）
  5. ES 向量检索（语义补充）
  6. Redis 对话缓存（基础上下文连贯性）
```

---

## 8. 错误处理

### 8.1 错误处理矩阵

| 场景 | 层 | 处理方式 | 对用户影响 |
|------|-----|---------|-----------|
| Redis 不可用 | 主链路 | 跳过短期记忆 + Session State，仅用 MySQL + ES | 短期失忆，核心事实仍在 |
| MySQL 不可用 | 主链路 | 跳过强事实标签，仅用 ES + Redis，日志告警 | 可能遗漏用户偏好 |
| ES 不可用 | 主链路 | 跳过经验检索，仅用 MySQL + Redis | 无攻略补充，行程质量略降 |
| Redis 和 MySQL 同时不可用 | 主链路 | 返回错误，要求用户稍后重试 | 无法提供服务 |
| MQ 积压 | 旁路 | 不影响主链路，异步滞后更新 | 最终一致性，短期可能读到旧数据 |
| 乐观锁冲突 | MySQL | 重试 3 次 → 失败写日志人工介入 | 无影响（重试期内） |
| ES 索引失败 | 旁路 | 写日志，不影响主链路 | 本次记忆未索引，下次仍可重新索引 |
| Embedding 生成失败 | 主链路 | 降级为纯 BM25 检索，不阻塞主链路 | 搜索精度略降 |

### 8.2 降级策略

```python
async def assemble_memory(self, user_id, session_id, query) -> MemoryContext:
    ctx = MemoryContext()

    # Redis — 允许降级
    try:
        ctx.state = await self.redis_store.get_state(session_id)
        ctx.dialogue = await self.redis_store.get_dialogue(session_id)
    except RedisError:
        logger.warning("Redis 不可用，跳过短期记忆")

    # MySQL — 允许降级
    try:
        ctx.profile = await self.mysql_store.get_profile(user_id)
    except MySQLError:
        logger.warning("MySQL 不可用，跳过强事实标签")

    # ES — 允许降级
    try:
        embedding = await self._get_embedding(query)
        ctx.es_docs = await self.es_store.hybrid_search(user_id, query, embedding)
    except (ESError, EmbeddingError):
        logger.warning("ES 不可用，跳过经验检索")

    return ctx
```

---

## 9. 容器化部署

### 9.1 Docker Compose 配置

```yaml
version: "3.8"
services:
  redis:
    image: redis:7-alpine
    ports: ["6379:6379"]
    volumes:
      - redis_data:/data
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 5s

  mysql:
    image: mysql:8
    ports: ["3306:3306"]
    environment:
      MYSQL_ROOT_PASSWORD: tripflow
      MYSQL_DATABASE: tripflow
    volumes:
      - mysql_data:/var/lib/mysql
      - ./scripts/init.sql:/docker-entrypoint-initdb.d/init.sql
    healthcheck:
      test: ["CMD", "mysqladmin", "ping", "-h", "localhost"]
      interval: 5s

  es:
    image: elasticsearch:8.11.0
    ports: ["9200:9200"]
    environment:
      discovery.type: single-node
      xpack.security.enabled: "false"
      ES_JAVA_OPTS: "-Xms512m -Xmx512m"
    volumes:
      - es_data:/usr/share/elasticsearch/data

  app:
    build:
      context: .
      dockerfile: Dockerfile
    ports: ["8000:8000"]
    volumes:
      - .:/app
    environment:
      REDIS_URL: redis://redis:6379/0
      MYSQL_URL: mysql+pymysql://root:tripflow@mysql:3306/tripflow
      ES_URL: http://es:9200
      EMBEDDING_MODEL: text-embedding-3-small
      EMBEDDING_DIM: 768
    depends_on:
      redis:
        condition: service_healthy
      mysql:
        condition: service_healthy
      es:
        condition: service_started

volumes:
  redis_data:
  mysql_data:
  es_data:
```

### 9.2 ES 初始化

Dockerfile 或初始化脚本中安装 IK 分词插件：

```dockerfile
FROM elasticsearch:8.11.0
RUN bin/elasticsearch-plugin install --batch https://github.com/medcl/elasticsearch-analysis-ik/releases/download/v8.11.0/elasticsearch-analysis-ik-8.11.0.zip
```

### 9.3 开发工作流

```bash
# 启动所有基础设施
docker-compose up -d redis mysql es

# 后端本机运行（热重载）
uvicorn src.api:app --reload --port 8000

# 前端本机运行（热重载）
cd frontend && npm run dev

# 查看容器日志
docker-compose logs -f es

# 初始化 ES 索引
python scripts/init_es.py

# 初始化 MySQL 表
docker-compose exec mysql mysql -u root -p tripflow < scripts/init.sql
```

---

## 附录：迁移计划

### 从当前架构到新架构的迁移步骤

1. **Phase 3.1 — 基础设施搭建**
   - 编写 Docker Compose 配置文件
   - 创建 MySQL 初始化脚本
   - 创建 ES 索引初始化脚本
   - 配置 IK 分词插件

2. **Phase 3.2 — 记忆模块实现**
   - 实现 `src/memory/` 全部模块（models, mysql_store, es_store, redis_store, memory_mq, memory_orch）
   - 实现 ES 混合检索（BM25 + 向量 + RRF）
   - 实现 Redis Streams 消息队列

3. **Phase 3.3 — 现有代码改造**
   - 改造 `chat_session.py`：内存 → Redis
   - 改造 `orchestrator.py`：增加记忆组装节点
   - 改造 `api.py`：增加 user_id 参数
   - 替换 `rag_store.py` 的 Chroma 调用为 ES 调用

4. **Phase 3.4 — 旁路异步更新**
   - 实现轻量分类器（判断状态变更）
   - 实现异步落盘消费者
   - 实现一致性兜底（4 层）

5. **Phase 3.5 — 测试与验证**
   - 单元测试：各 Store 组件
   - 集成测试：主链路记忆组装 + 旁路异步更新
   - 端到端测试：多轮对话 + 跨会话记忆