"""Trip 工作区的领域错误。

**为什么要单独定义而不是直接抛 HTTPException**：Store/Service 层不该知道
HTTP 状态码。把状态码写进业务层，会让"同一条业务规则从 CLI 或后台任务调用"
时被迫伪造一个 HTTP 语境；而把 SQL 异常直接透到 API 层，又会把库结构泄漏给
客户端（技术稿 §5.4 明确禁止）。

分工：本模块的错误只带**语义**；`router.py` 里有一个映射表把它翻成状态码。
"""

from __future__ import annotations

from typing import Any


class TripError(Exception):
    """Trip 工作区错误的基类。"""

    code = "internal_error"
    http_status = 500

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, Any] = details or {}


class NotFound(TripError):
    """资源不存在，**或存在但不属于该用户**。

    刻意把这两种情况合并成同一个错误：区分开会变成一个探测接口——
    攻击者可以据此枚举出哪些 trip_id 真实存在（技术稿 §5.4 推荐 404
    "不存在或不可访问"）。
    """

    code = "not_found"
    http_status = 404


class VersionConflict(TripError):
    """乐观并发冲突：客户端拿的版本不是最新版。"""

    code = "version_conflict"
    http_status = 409

    def __init__(self, message: str = "该资源已被更新，请刷新后重试",
                 details: dict[str, Any] | None = None) -> None:
        super().__init__(message, details)


class ValidationFailed(TripError):
    """业务规则校验失败（通过 Pydantic Schema 形状检查之后的那一层）。

    例如"end_date 早于 start_date"——它既是 schema 能表达的，
    也可能是跨字段/跨资源才能发现的（如"item 属于另一个 Trip"）。
    422 留给 Pydantic 的 schema 校验失败，这里用 400 区分开：
    "请求格式不对"与"请求合理但业务上不成立"是两件事，排查方向不同。
    """

    code = "validation_failed"
    http_status = 400


class Conflict(TripError):
    """资源状态冲突，但不是版本问题（如唯一约束撞车）。"""

    code = "conflict"
    http_status = 409


class Unauthorized(TripError):
    code = "unauthenticated"
    http_status = 401


class Forbidden(TripError):
    code = "csrf_failed"
    http_status = 403


class RequiredPluginCannotDisable(TripError):
    code = "required_plugin"
    http_status = 409


class RateLimited(TripError):
    code = "rate_limited"
    http_status = 429


class ServiceUnavailable(TripError):
    code = "service_unavailable"
    http_status = 503
