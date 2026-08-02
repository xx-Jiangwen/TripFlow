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