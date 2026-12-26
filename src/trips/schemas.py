"""Trip 工作区的 API Schema（请求/响应契约）。

依据 docs/technical/TripFlow_Core_Travel_Workspace_Technical_Design.md §4/§5/§6。

**这里刻意区分「创建」「更新」「读取」三套模型**，不共用一个：

- 读取模型（``TripOut`` 等）带 ``trip_id``/时间戳/``version``，字段由库落盘后
  回填。把它直接当创建模型用，会让客户端以为可以自己指定主键和版本号。
- 更新模型（``TripPatch`` 等）**全部字段可选**，并用 ``model_fields_set``
  区分"没传这个字段"与"显式传了 null"——``start_date: str | None = None``
  无法区分这两种意图，而它们语义相反（不改 vs 清空）。

字段命名沿用技术稿：外部用 snake_case，与文档中的示例 JSON 一致。
"""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

# --- 受控取值集合（技术稿 §6「输入校验」）-------------------------------

ITEM_TYPES = ("poi", "transport", "meal", "stay", "note")
DOCUMENT_CATEGORIES = (
    "hotel", "flight", "ticket", "transport", "restaurant", "other",
)

# --- 与列类型对齐的上界 ------------------------------------------------
# 这些上界不是"防呆"，而是**列类型要求**：重排顺序时 Store 会把整组临时
# 平移到高位区（见 store.renormalize_*），落位前的临时值必须仍在列内，
# 否则 MySQL 报 "Out of range value"。
#
# 天序：day_index 是 SMALLINT UNSIGNED（上限 65535），临时区从 30000 起，
# 因此序号本身最多只能到 35535。取 1000 留足余量，同时远超任何真实行程。
#
# 项目顺序：sort_order 是 INT UNSIGNED（上限 4294967295），临时区从
# 2_000_000 起，序号上界取 1_000_000 与之不重叠。
MAX_SORT_ORDER = 1_000_000
MAX_DAY_INDEX = 1000

ItemType = Literal["poi", "transport", "meal", "stay", "note"]
DocumentCategory = Literal[
    "hotel", "flight", "ticket", "transport", "restaurant", "other"
]


class ErrorBody(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ErrorResponse(BaseModel):
    """统一错误响应（技术稿 §5.4）。

    **不把 SQL 或堆栈发给客户端**：内部异常在 API 层统一转成这个形状，
    细节只进服务端日志。
    """

    error: ErrorBody


# ---------------------------------------------------------------------------
# Trip
# ---------------------------------------------------------------------------


class TripCreate(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    destinations: list[str] = Field(default_factory=list)
    start_date: date | None = None
    end_date: date | None = None
    notes: str | None = None

    @field_validator("title")
    @classmethod
    def _title_not_blank(cls, v: str) -> str:
        # 只写 min_length 挡不住 "   "——那是一个长度 3 的合法字符串。
        if not v.strip():
            raise ValueError("title 不能为空白")
        return v.strip()

    @field_validator("destinations")
    @classmethod
    def _clean_destinations(cls, v: list[str]) -> list[str]:
        # 去空白、丢空串、按出现顺序去重。目的地是给人看的标签，
        # 重复项对用户没有意义，留着只会在界面上重复渲染。
        out: list[str] = []
        for d in v:
            s = (d or "").strip()
            if s and s not in out:
                out.append(s)
        return out

    @model_validator(mode="after")
    def _end_after_start(self):
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("end_date 不能早于 start_date")
        return self


class TripPatch(BaseModel):
    """部分更新。**必须带 expected_version**，由 API 层强制（见 router）。"""

    title: str | None = Field(default=None, max_length=160)
    destinations: list[str] | None = None
    start_date: date | None = None
    end_date: date | None = None
    notes: str | None = None

    @field_validator("title")
    @classmethod
    def _title_not_blank(cls, v: str | None) -> str | None:
        if v is None:
            return None
        if not v.strip():
            raise ValueError("title 不能为空白")
        return v.strip()

    @field_validator("destinations")
    @classmethod
    def _clean_destinations(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        out: list[str] = []
        for d in v:
            s = (d or "").strip()
            if s and s not in out:
                out.append(s)
        return out


class TripOut(BaseModel):
    trip_id: str
    user_id: str
    title: str
    destinations: list[str]
    start_date: date | None
    end_date: date | None
    notes: str | None
    origin: Literal["topic", "saved"]
    status: str = "active"
    lifecycle_state: Literal["planning", "ongoing", "ended"] | None = None
    version: int
    created_at: datetime
    updated_at: datetime


class TripDetail(TripOut):
    """详情：附 days/items/documents。

    技术稿要求"避免无界返回完整资料"，因此这里带的是**概要计数**与
    按天分组的 items，而不是把 documents 全量塞进来；资料列表有独立入口。
    """

    days: list["DayOut"] = Field(default_factory=list)
    items: list["ItemOut"] = Field(default_factory=list)
    document_count: int = 0


# ---------------------------------------------------------------------------
# Day
# ---------------------------------------------------------------------------


class DayCreate(BaseModel):
    day_date: date | None = None
    day_index: int | None = Field(
        default=None, ge=1, le=MAX_DAY_INDEX,
        description="不传则追加到末尾；传则插入到该位置，其后各天依次后移",
    )
    notes: str | None = None


class DayPatch(BaseModel):
    day_date: date | None = None
    day_index: int | None = Field(default=None, ge=1, le=MAX_DAY_INDEX)
    notes: str | None = None
    expected_version: int | None = None


class DayOut(BaseModel):
    day_id: str
    trip_id: str
    day_date: date | None
    day_index: int
    notes: str | None
    version: int
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# Item
# ---------------------------------------------------------------------------


class ItemCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    item_type: ItemType = "note"
    start_time: time | None = None
    end_time: time | None = None
    duration_min: int | None = Field(default=None, ge=0)
    place_name: str | None = Field(default=None, max_length=200)
    address: str | None = Field(default=None, max_length=500)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    notes: str | None = None
    sort_order: int | None = Field(default=None, ge=0, le=MAX_SORT_ORDER)

    @field_validator("title")
    @classmethod
    def _title_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("title 不能为空白")
        return v.strip()

    @model_validator(mode="after")
    def _coords_pair_and_time_order(self):
        # 坐标必须成对（技术稿 §6）。只给经度不给纬度画不出点，
        # 而这种数据一旦落库，下游要到处判空。
        if (self.lat is None) != (self.lng is None):
            raise ValueError("lat 与 lng 必须同时提供或同时为空")
        # 时间成对且有序。跨天（end < start，例如 23:00→01:00 的红眼航班）
        # **刻意允许**：那不是数据错误，是真实行程，拒绝它反而挡住了正常用例。
        # 这里只拒绝"开始与结束完全相同"这种无意义输入。
        if self.start_time and self.end_time and self.start_time == self.end_time:
            raise ValueError("start_time 与 end_time 不能相同")
        return self


class ItemPatch(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    item_type: ItemType | None = None
    start_time: time | None = None
    end_time: time | None = None
    duration_min: int | None = Field(default=None, ge=0)
    place_name: str | None = Field(default=None, max_length=200)
    address: str | None = Field(default=None, max_length=500)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    notes: str | None = None
    sort_order: int | None = Field(default=None, ge=0, le=MAX_SORT_ORDER)
    expected_version: int | None = None

    @field_validator("title")
    @classmethod
    def _title_not_blank(cls, v: str | None) -> str | None:
        if v is None:
            return None
        if not v.strip():
            raise ValueError("title 不能为空白")
        return v.strip()


class ItemMove(BaseModel):
    target_day_id: str
    position: int | None = Field(
        default=None, ge=0,
        description="目标日内的 0 起插入位置；不传表示追加到该日末尾",
    )


class ItemReorder(BaseModel):
    """同日相邻上移/下移；显式携带相邻项版本以保护两项时间交换。"""

    direction: Literal["up", "down"]
    neighbor_item_id: str
    expected_version: int = Field(ge=1)
    neighbor_expected_version: int = Field(ge=1)


class ItemOut(BaseModel):
    item_id: str
    trip_id: str
    day_id: str
    item_type: str
    title: str
    # Store normalizes MySQL TIME (aiomysql returns timedelta) to the public
    # HH:MM[:SS] string contract before Pydantic response validation.
    start_time: str | None
    end_time: str | None
    duration_min: int | None
    place_name: str | None
    address: str | None
    lat: float | None
    lng: float | None
    notes: str | None
    sort_order: int
    version: int
    created_at: datetime
    updated_at: datetime


class ItemReorderOut(BaseModel):
    """重排后受影响的两项，按重排后的 sort_order 排列。"""

    items: list[ItemOut]


# ---------------------------------------------------------------------------
# TravelDocument
# ---------------------------------------------------------------------------


class DocumentCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    category: DocumentCategory = "other"
    day_id: str | None = None
    item_id: str | None = None
    event_start: datetime | None = None
    event_end: datetime | None = None
    address: str | None = Field(default=None, max_length=500)
    url: str | None = Field(default=None, max_length=2048)
    confirmation_code: str | None = Field(default=None, max_length=128)
    notes: str | None = None

    @field_validator("title")
    @classmethod
    def _title_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("title 不能为空白")
        return v.strip()


class DocumentPatch(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    category: DocumentCategory | None = None
    day_id: str | None = None
    item_id: str | None = None
    event_start: datetime | None = None
    event_end: datetime | None = None
    address: str | None = Field(default=None, max_length=500)
    url: str | None = Field(default=None, max_length=2048)
    confirmation_code: str | None = Field(default=None, max_length=128)
    notes: str | None = None
    expected_version: int | None = None


class DocumentOut(BaseModel):
    document_id: str
    trip_id: str
    day_id: str | None
    item_id: str | None
    category: str
    title: str
    event_start: datetime | None
    event_end: datetime | None
    address: str | None
    url: str | None
    # 确认号是敏感字段：仅在**单条读取**时回显，列表接口置 None。
    # 见 store.list_documents 的 mask 参数。
    confirmation_code: str | None
    notes: str | None
    version: int
    created_at: datetime
    updated_at: datetime


TripDetail.model_rebuild()
