"""TripFlow 核心数据模型"""

from pydantic import BaseModel, Field, field_validator
from typing import Optional
from datetime import datetime
from enum import Enum

# 出行人员枚举。此前只写在 `param_extract` 的工具描述与 `parse_agent` 的
# Schema 说明里，代码侧没有任何校验。
ALLOWED_MEMBERS = ("成人", "儿童", "老人")


class IntentType(str, Enum):
    CHITCHAT = "chitchat"
    TRAVEL = "travel"


class RewriteResult(BaseModel):
    """query_rewrite 节点输出"""
    is_related: bool
    query: str
    origin: str = "rewrite"  # "rewrite" | "original"


class IntentResult(BaseModel):
    """intent_classification 节点输出"""
    intent: IntentType
    reply: str


class ParamResult(BaseModel):
    """parameter_extraction 节点输出。

    ``extract_error`` 记录提取失败的原因，用于区分"模型正常降级"与"模型输出
    不可解析"。缺失时表示提取成功且参数完整；非空时 ``complete`` 必为 False。
    取值：``no_tool_call`` / ``unparsable_arguments`` / ``missing_required_fields``。
    """
    params: dict = {}
    complete: bool = False
    reply: str = ""
    extract_error: Optional[str] = None
    # The host turns ``complete=False`` into the existing NEED_INPUT card.
    # These fields carry the answerable choices without introducing a second
    # clarification channel.
    options: list[str] = []
    field: Optional[str] = None


class ParsedConstraint(BaseModel):
    """用户意图解析结果。

    **约束在这里做代码级归一化，不依赖提示词**。`dest` 1–30 天、`members`
    枚举、`start_date` 格式这三条此前只写在各自的提示词/工具描述里，而提示词
    只是建议、模型可以不遵守。把归一化放在**模型自身**（而不是各个构造点）
    是因为构造点有三个（`parse_agent`、`param_extract_node`、
    `TravelState.to_parsed_constraint`），任何一处漏做就回到原状态——
    与目的地判定那次"三条路走同一个约束"是同一个教训。
    """

    dest: str
    origin: Optional[str] = None
    days: int
    budget_cny: Optional[int] = None
    start_date: Optional[str] = None
    members: list[str] = ["成人"]
    interests: list[str] = []
    constraints: list[str] = []

    @field_validator("days", mode="before")
    @classmethod
    def _coerce_days(cls, v):
        """夹到 1–30。**夹而不拒**：说"玩 60 天"时给一份上限内的行程，
        比整个失败合理——用户不是填错了表，只是超出了我们能覆盖的范围。"""
        try:
            n = int(v)
        except (TypeError, ValueError):
            return 1
        return max(1, min(30, n))

    @field_validator("members", mode="before")
    @classmethod
    def _filter_members(cls, v):
        """只保留枚举内的成员，非法值丢弃。

        丢弃而不是报错：成员构成会影响行程安排（带儿童要放慢节奏），
        但一个多出来的脏值不该让整次规划失败。全被过滤掉时退回 `["成人"]`，
        否则下游 `', '.join(members)` 会得到空字符串。
        """
        if not isinstance(v, (list, tuple)):
            return ["成人"]
        kept = [m for m in v if isinstance(m, str) and m in ALLOWED_MEMBERS]
        return kept or ["成人"]

    @field_validator("start_date", mode="before")
    @classmethod
    def _validate_date(cls, v):
        """非 `YYYY-MM-DD` 的日期置为 `None`。

        **置空而不是保留**：格式错的日期此前会被静默忽略（`search_flights`
        收了 `date` 却不用），既查不到东西也不报错。置 `None` 至少让语义诚实
        ——"没有出发日期"是明确的，而"有一个 2026/11/5 格式的日期"是假的。
        校验器只检查 `itinerary.days[].date`，**不查这个字段**，所以这里
        是唯一的把关点。
        """
        if v is None:
            return None
        if not isinstance(v, str):
            return None
        text = v.strip()
        if not text:
            return None
        try:
            datetime.strptime(text, "%Y-%m-%d")
        except ValueError:
            return None
        return text


class PlanImage(BaseModel):
    """行程条目的配图（由宿主从本地攻略快照确定性附加）。"""
    url: str
    alt: str = ""
    source: str = ""
    source_url: str = ""


class PlanItem(BaseModel):
    """单日行程中的一项"""
    type: str  # poi / transport / meal / stay
    name: str
    time: Optional[str] = None
    # Optional clock range for transport. ``time`` remains departure/start;
    # ``end_time`` is arrival/end in the same local-day representation.
    end_time: Optional[str] = None
    duration_min: Optional[int] = None
    cost: float = 0
    lat: Optional[float] = None
    lng: Optional[float] = None
    source: str  # search:<tool> / rag:<file> / llm:推理
    description: Optional[str] = None
    images: list[PlanImage] = Field(default_factory=list)


class DayPlan(BaseModel):
    """单日行程"""
    day_index: int
    city: Optional[str] = None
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


class TaskOutcome(str, Enum):
    """单个检索分支的结局。

    刻意区分 ``EMPTY`` 与 ``OK``：**"查到了但没有结果"和"查到了且有结果"是
    两件不同的事**。若把空结果也记成 OK，下游就无法判断该如实告知用户
    "该城市暂无数据"，只能笼统当作检索正常。同理 ``SKIPPED`` 必须与 OK
    分开——跳过的分支没有产生任何数据，把它算作成功会掩盖漏检。
    """
    OK = "ok"
    EMPTY = "empty"        # 成功执行但无结果
    TIMEOUT = "timeout"    # 超过 RETRIEVAL_TIMEOUT_S
    ERROR = "error"        # 执行抛异常
    SKIPPED = "skipped"    # 依阶段判断无需检索


class TaskReport(BaseModel):
    """一个检索任务的执行报告（Agent 2）。

    同时承载"结果"与"过程"：结果供 planner 使用，过程供评估与 Phase 5
    复盘使用。分开记录的理由是可归因——只有耗时没有状态，无法区分
    "慢"与"根本没查"。
    """
    name: str
    status: TaskOutcome
    elapsed_s: float = 0.0               # 实际执行时长（不含并发闸门的排队等待）
    wait_s: float = 0.0                  # 等待并发槽位的时长
    started_at: float | None = None      # 相对本次运行的偏移秒数，用于验证真并行
    # 执行结束时刻（相对偏移）。与 ``started_at`` 共同定义**执行窗口**
    # ``[started_at, ended_at]``。
    #
    # 刻意显式记录而不是用 ``started_at + wait_s + elapsed_s`` 反推：
    # 反推把"排队"和"执行"两个阶段混进一个算式，谁的定义变了都无人察觉，
    # 而窗口重叠是判定并行的**唯一直接证据**，不能建立在推算之上。
    ended_at: float | None = None
    n_results: int = 0
    reason: str = ""                      # skipped/error/timeout 的原因
    error: str | None = None

    @property
    def is_degraded(self) -> bool:
        """该分支是否未提供可用数据（用于"部分成功"判定）。"""
        return self.status in (TaskOutcome.TIMEOUT, TaskOutcome.ERROR)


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
