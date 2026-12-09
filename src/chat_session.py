"""Legacy `/api/chat*` in-process session cache.

Step 3a removed the old hybrid memory stack. The legacy endpoints remain a
compatibility surface for evals and tests; their short-lived dialogue cache is
process-local and does not participate in long-term memory.
"""

import uuid
from pydantic import BaseModel, Field
from src.models import Itinerary


class ChatMessage(BaseModel):
    role: str  # "user" | "assistant"
    content: str


class ChatSession(BaseModel):
    session_id: str
    user_id: str
    itinerary: Itinerary | None = None
    accumulated_params: dict = {}  # 跨轮累积的旅行参数
    messages: list[ChatMessage] = Field(default_factory=list)

    async def add_message(self, role: str, content: str):
        self.messages.append(ChatMessage(role=role, content=content))

    async def get_messages(self) -> list[ChatMessage]:
        return list(self.messages)

    async def get_context(self) -> str:
        """取最近5轮对话作为上下文（Redis 存储）"""
        raw = [m.model_dump() for m in self.messages[-10:]]
        lines = []
        for m in raw:
            prefix = "用户" if m["role"] == "user" else "系统"
            content = m["content"][:200]  # 截断，避免过长
            lines.append(f"{prefix}: {content}")
        return "\n".join(lines)

    async def get_history(self, limit: int = 3) -> str:
        """取最近 N 轮对话作为纯文本历史。"""
        raw = [m.model_dump() for m in self.messages[-limit * 2:]]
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
    return new_session
