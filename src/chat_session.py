"""对话会话管理 — Redis 存储，支持多轮上下文"""

import uuid
from pydantic import BaseModel
from src.models import Itinerary

_redis_store = None


def _get_redis_store():
    """延迟初始化 RedisStore（避免模块导入时触发 redis 依赖）"""
    global _redis_store
    if _redis_store is None:
        from src.memory.redis_store import RedisStore
        _redis_store = RedisStore()
    return _redis_store


class ChatMessage(BaseModel):
    role: str  # "user" | "assistant"
    content: str


class ChatSession(BaseModel):
    session_id: str
    user_id: str
    itinerary: Itinerary | None = None
    accumulated_params: dict = {}  # 跨轮累积的旅行参数

    async def add_message(self, role: str, content: str):
        await _get_redis_store().push_dialogue(self.session_id, role, content)

    async def get_messages(self) -> list[ChatMessage]:
        raw = await _get_redis_store().get_dialogue(self.session_id)
        return [ChatMessage(**m) for m in raw]

    async def get_context(self) -> str:
        """取最近5轮对话作为上下文（Redis 存储）"""
        raw = await _get_redis_store().get_dialogue(self.session_id, limit=10)
        lines = []
        for m in raw:
            prefix = "用户" if m["role"] == "user" else "系统"
            content = m["content"][:200]  # 截断，避免过长
            lines.append(f"{prefix}: {content}")
        return "\n".join(lines)

    async def get_history(self, limit: int = 3) -> str:
        """取最近 N 轮对话作为纯文本历史。"""
        raw = await _get_redis_store().get_dialogue(self.session_id, limit=limit * 2)
        lines = []
        for m in raw:
            prefix = "用户" if m["role"] == "user" else "助手"
            content = m["content"][:200]
            lines.append(f"{prefix}: {content}")
        return "\n".join(lines)


# 会话索引（记录 session_id → user_id 映射，Redis 中存对话数据）
_sessions: dict[str, ChatSession] = {}


async def get_or_create_session(session_id: str | None = None,
                                user_id: str | None = None) -> ChatSession:
    if session_id and session_id in _sessions:
        return _sessions[session_id]
    new_session = ChatSession(
        session_id=session_id or f"sess_{uuid.uuid4().hex[:8]}",
        user_id=user_id or f"user_{uuid.uuid4().hex[:8]}",
    )
    _sessions[new_session.session_id] = new_session
    # 确保 user 在 MySQL 中存在（幂等），失败不影响主流程
    try:
        from src.memory.mysql_store import MySQLStore
        await MySQLStore().get_or_create_user(new_session.user_id)
    except Exception:
        pass
    return new_session