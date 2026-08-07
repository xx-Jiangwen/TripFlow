"""TripFlow 核心数据模型"""

from pydantic import BaseModel
from typing import Annotated, Optional
import operator
from src.memory.models import MemoryContext


class ParsedConstraint(BaseModel):
    """用户意图解析结果"""
    dest: str
    days: int
    budget_cny: Optional[int] = None
    start_date: Optional[str] = None
    members: list[str] = ["成人"]
    interests: list[str] = []
    constraints: list[str] = []


class PlanItem(BaseModel):
    """单日行程中的一项"""
    type: str  # poi / transport / meal / stay
    name: str
    time: Optional[str] = None
    duration_min: Optional[int] = None
    cost: float = 0
    lat: Optional[float] = None
    lng: Optional[float] = None
    source: str  # search:<tool> / rag:<file> / llm:推理


class DayPlan(BaseModel):
    """单日行程"""
    day_index: int
    theme: str
    date: Optional[str] = None
    cost_estimate: float = 0
    items: list[PlanItem] = []


class Itinerary(BaseModel):
    """完整行程单"""
    title: str
    total_cost_estimate: float = 0
    days: list[DayPlan] = []
    status: str = "ok"  # ok / partial / error


class TripState(BaseModel):
    """LangGraph 共享状态"""
    request_id: str
    raw_query: str
    parsed: Optional[ParsedConstraint] = None
    searches: Optional[dict] = None
    knowledge: Optional[list] = None
    itinerary: Optional[Itinerary] = None
    errors: Annotated[list[str], operator.add] = []
    context: Optional[str] = None                  # 对话上下文
    previous_itinerary: Optional[Itinerary] = None  # 历史行程
    memory_context: Optional[MemoryContext] = None      # 记忆上下文
    user_id: str = "anonymous"                          # 用户标识
    session_id: str = "anonymous"                       # 会话标识


# --- 搜索数据模型 ---

class FlightResult(BaseModel):
    airline: str
    price_cny: float
    depart: str
    arrive: str
    duration_min: int


class HotelResult(BaseModel):
    name: str
    price_cny_per_night: float
    rating: float
    area: str


class AttractionResult(BaseModel):
    name: str
    rating: float
    duration_min: int
    category: str
    lat: float
    lng: float


# --- RAG 数据模型 ---

class KnowledgeChunk(BaseModel):
    content: str
    src: str
    score: float = 0.0
    metadata: dict = {}