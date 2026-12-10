"""旅行状态模型 —— 阶段、字段置信度与锁定约束。

存在意义：现有 ``ParsedConstraint`` 只能表达"值是什么"，无法表达"这个值有多确定"
和"这个值能不能改"。已预订场景失败的结构性原因就在这里——用户说"机票酒店都订好了"，
系统把这句话降维成一个 `dest`/`days`，预订信息整个丢失，于是 planner 只能凭猜测
重排航班。

本模块把三个此前混在一起的概念拆开：

1. **阶段（TravelStage）**：用户处在旅行准备的哪一步。
2. **置信度（FieldStatus）**：每个字段从"未知"到"已预订"的确定程度。
3. **约束归属（locked / flexible）**：哪些能改、哪些不能。

设计原则：锁定是**逐字段**的，不是全局开关。用户可能已订酒店但仍未定机票，
"整份参数锁住"或"整份可改"都不对。
"""

from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field


class TravelStage(str, Enum):
    """旅行准备阶段。

    顺序大致递进，但不强制线性：用户可能在探索后直接跳到已预订。
    """

    EXPLORING = "exploring"        # 还在看去哪儿、什么季节
    RESEARCHING = "researching"    # 已定目的地，在做攻略
    BOOKING = "booking"            # 准备订机酒，还在比价
    BOOKED = "booked"              # 机酒已订，开始排具体行程
    UNKNOWN = "unknown"            # 无法判断


class FieldStatus(str, Enum):
    """字段的确定程度。

    顺序即置信度递增。这比布尔值多出的信息是"值从哪来"——
    用于区分事实与推断，正是路线文档要求的能力。
    """

    UNKNOWN = "unknown"        # 未知
    INFERRED = "inferred"      # 模型推断（必须在输出中标注）
    USER_PROVIDED = "user_provided"      # 用户口头提供
    TOOL_CANDIDATE = "tool_candidate"    # 工具返回的候选（未选定）
    USER_CONFIRMED = "user_confirmed"    # 用户明确确认
    BOOKED = "booked"          # 已完成预订（不可改）

    @property
    def is_locked(self) -> bool:
        """已预订的字段默认锁定。"""
        return self is FieldStatus.BOOKED

    @property
    def is_certain(self) -> bool:
        """用户确认或已预订视为确定事实。"""
        return self in (FieldStatus.USER_CONFIRMED, FieldStatus.BOOKED)


class FieldValue(BaseModel):
    """带来源与状态的字段值。

    ``source`` 记录值的出处（"用户第2轮消息" / "search_flights" / "llm推断"），
    支撑路线文档"事实与建议分开"与 Phase 5 的可追溯性要求。
    """

    value: Any = None
    status: FieldStatus = FieldStatus.UNKNOWN
    source: str = ""           # 值从哪来
    updated_turn: int = 0      # 最后更新的轮次，用于多轮冲突诊断
    locked: bool = False       # 显式锁定（覆盖 status 默认行为）

    @property
    def is_locked(self) -> bool:
        return self.locked or self.status.is_locked

    def is_set(self) -> bool:
        return self.value is not None and self.status is not FieldStatus.UNKNOWN


class LockedItem(BaseModel):
    """一项已确认的预订（机票/酒店/日期等）。

    这是修复"锁定项被丢弃"的关键：锁定项需要以**结构化条目**进入 planner 的
    输入，而不是散落在自然语言里。
    """

    kind: str                      # flight / hotel / train / date
    name: str                      # 用于校验行程中是否出现
    detail: dict = Field(default_factory=dict)   # 航班号、房型、时间等
    flexible: bool = False         # 是否允许在特定情况下调整（默认不可）


class MissingInfo(BaseModel):
    """缺失的关键信息及建议的追问。

    存在意义：路线文档要求"缺失信息时提出最少量的澄清问题，不生成伪确定结果"。
    把追问建模成结构化数据，才能被评估（追问准确率）和被前端消费。
    """

    field: str
    question: str
    blocking: bool = True          # 是否阻塞规划（否则可先给部分结果）


class TravelState(BaseModel):
    """一次规划请求的完整旅行状态。

    与 ``ParsedConstraint`` 的关系：后者是"扁平参数包"，本模型是"带元数据的参数包"。
    ``to_parsed()`` 提供向旧模型的单向兼容，让改造可以分步进行而非大爆炸。
    """

    stage: TravelStage = TravelStage.UNKNOWN
    stage_confidence: float = 0.0
    stage_reason: str = ""         # 路由依据，Phase 5 要能解释决策

    # 核心字段，各自带状态
    dest: FieldValue = Field(default_factory=FieldValue)
    origin: FieldValue = Field(default_factory=FieldValue)
    days: FieldValue = Field(default_factory=FieldValue)
    budget_cny: FieldValue = Field(default_factory=FieldValue)
    start_date: FieldValue = Field(default_factory=FieldValue)
    members: FieldValue = Field(default_factory=FieldValue)
    interests: FieldValue = Field(default_factory=FieldValue)

    # 锁定项与可调项
    locked_items: list[LockedItem] = Field(default_factory=list)
    flexible_notes: list[str] = Field(default_factory=list)

    # 追问
    missing: list[MissingInfo] = Field(default_factory=list)

    turn: int = 0                  # 当前轮次

    # --- 便捷访问 ---

    def field(self, name: str) -> FieldValue:
        fv = getattr(self, name, None)
        if not isinstance(fv, FieldValue):
            raise KeyError(f"不是可追踪字段: {name}")
        return fv

    def get(self, name: str, default: Any = None) -> Any:
        """取字段值，未设置时返回 default。"""
        try:
            fv = self.field(name)
        except KeyError:
            return default
        return fv.value if fv.is_set() else default

    def locks_for(self, kind: str) -> list[LockedItem]:
        return [li for li in self.locked_items if li.kind == kind]

    @property
    def has_blocking_missing(self) -> bool:
        return any(m.blocking for m in self.missing)

    def to_parsed(self) -> "ParsedConstraintLike":
        """转换为旧版扁平参数（保持下游兼容）。

        只取已设置的字段；未设置的用旧模型的默认值，避免把 None 塞进
        `days` 这类必填 int 导致下游崩溃。
        """
        from src.models import ParsedConstraint

        return ParsedConstraint(
            dest=self.get("dest", ""),
            origin=self.get("origin"),
            days=self.get("days", 1),
            budget_cny=self.get("budget_cny"),
            start_date=self.get("start_date"),
            members=self.get("members", ["成人"]),
            interests=self.get("interests", []),
            constraints=[li.name for li in self.locked_items] + list(self.flexible_notes),
        )


# 仅用于类型标注，避免循环导入
ParsedConstraintLike = Any
