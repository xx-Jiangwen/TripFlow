"""记忆系统数据模型"""
from typing import Optional
from pydantic import BaseModel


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
    confidence: float = 1.0
    source: Optional[str] = None


class SessionState(BaseModel):
    """Redis Session 动态状态机"""
    dest: Optional[str] = None
    days: Optional[int] = None
    budget_cny: Optional[int] = None
    dietary: list[str] = []
    constraints: list[str] = []
    updated_at: float = 0.0


class MemoryContext(BaseModel):
    """主链路记忆组装结果"""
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