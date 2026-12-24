"""MCP tool result -> ``ToolOutcome`` (design §5.3).

Two channels leave every tool call:

* ``content`` — the short, model-facing text that goes back into the LLM
  context as the ``tool`` message.  It never carries the raw data: lists are
  reduced to a count plus at most three highlights, text is truncated.
* ``artifact`` — the full structured data for the UI renderer.  It is persisted
  in the ``artifacts`` table and pushed over SSE, but never enters the model
  context.

Host-enforced markings (demo data, fallback) are applied here from the
*manifest* — a tool cannot opt out by what it returns, and the model is never
asked to add them.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from .manifest import ToolSpec

TOOL_CONTENT_MAX_CHARS = 2000
DEMO_LABEL = "演示数据"
DEMO_NOTICE = "演示数据，非真实报价，不可作为预订依据"

_LIST_KEYS = {"flight-list": ("flights", "条航班"), "hotel-list": ("hotels", "家酒店"),
              "poi-list": ("pois", "个地点")}
_AUTH_FAILURE_MARKERS = (
    "401", "403", "unauthorized", "forbidden", "token invalid", "invalid token",
    "token expired", "access token expired", "authentication failed",
    "未授权", "令牌", "授权失效", "token 无效", "token无效",
)
QUOTA_MARKERS = (
    "daily limit", "limit exceeded", "quota", "rate limit",
    "额度", "次数", "限流",
)
RATE_LIMIT_ERROR_MARKERS = (
    "rate limit",
    "rate_limit",
    "too many requests",
    "频繁",
    "限流",
    "并发",
    "quota",
    "访问过快",
    "请求过多",
)


class ToolStatus(StrEnum):
    OK = "OK"
    EMPTY = "EMPTY"
    ERROR = "ERROR"
    TIMEOUT = "TIMEOUT"
    SKIPPED = "SKIPPED"
    NEEDS_AUTH = "NEEDS_AUTH"
    DENIED = "DENIED"


# Statuses the model must not retry in the same turn (design §5.2).  The loop
# enforces this in code; the "不要重试" text is only a courtesy to the model.
NON_RETRYABLE = frozenset({ToolStatus.NEEDS_AUTH, ToolStatus.DENIED, ToolStatus.EMPTY})


@dataclass
class Artifact:
    id: str
    renderer: str
    title: str
    data: dict[str, Any]
    provenance: dict[str, Any]

    def to_event(self) -> dict[str, Any]:
        return {"id": self.id, "renderer": self.renderer, "title": self.title,
                "data": self.data, "provenance": self.provenance}


@dataclass
class ToolOutcome:
    status: ToolStatus
    content: str
    artifact: Artifact | None = None
    duration_ms: int = 0
    error_code: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def summary(self) -> str:
        """Short UI line for the ``tool_result`` event (no artifact suffix)."""
        return self.extra.get("summary", self.content)


def failure(status: ToolStatus, message: str, *, code: str | None = None,
            duration_ms: int = 0) -> ToolOutcome:
    hint = " 不要重试。" if status in NON_RETRYABLE else ""
    return ToolOutcome(status=status, content=f"[{status}] {message}{hint}", duration_ms=duration_ms,
                       error_code=code, extra={"summary": message})


def _exception_status(exc: BaseException) -> int | None:
    """Find an HTTP status anywhere in a nested exception chain."""
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        status = getattr(current, "status_code", None)
        if not isinstance(status, int):
            status = getattr(getattr(current, "response", None), "status_code", None)
        if isinstance(status, int):
            return status
        for nested in (getattr(current, "exceptions", ()) or ()):
            if isinstance(nested, BaseException):
                stack.append(nested)
        for nested in (current.__cause__, current.__context__):
            if isinstance(nested, BaseException):
                stack.append(nested)
    return None


def _truncate(text: str, limit: int = TOOL_CONTENT_MAX_CHARS) -> str:
    return text if len(text) <= limit else text[:limit] + "…（已截断）"


def _texts(result: Any) -> list[str]:
    return [getattr(c, "text", "") or "" for c in (getattr(result, "content", None) or [])]


def redact_sensitive(value: Any, secrets: tuple[str, ...] | list[str] = ()) -> str:
    """Remove stored credentials and token-looking fragments from an error."""
    text = str(value or "")
    for secret in sorted({str(item) for item in secrets if str(item)}, key=len, reverse=True):
        text = text.replace(secret, "[REDACTED]")
    text = re.sub(
        r"(?i)\b(Bearer|Token)\s+[A-Za-z0-9._~+/=-]{6,}",
        r"\1 [REDACTED]",
        text,
    )
    text = re.sub(
        r"(?i)\b(api[_-]?key|access[_-]?token|token)\b\s*[:=]\s*[\"']?[^\s,;}\"']+",
        r"\1=[REDACTED]",
        text,
    )
    text = re.sub(r"(?i)\bsk-[A-Za-z0-9_-]{8,}", "[REDACTED]", text)
    return text


def is_auth_error(message: str) -> bool:
    lowered = message.casefold()
    return any(marker in lowered for marker in _AUTH_FAILURE_MARKERS)


def is_quota_error(message: str) -> bool:
    lowered = message.casefold()
    return any(marker.casefold() in lowered for marker in QUOTA_MARKERS)


def is_rate_limit_error(message: str) -> bool:
    lowered = str(message or "").casefold()
    return any(marker.casefold() in lowered for marker in RATE_LIMIT_ERROR_MARKERS)


def rate_limit_failure(
    message: str = "请求太频繁，请稍后重试",
    *,
    duration_ms: int = 0,
) -> ToolOutcome:
    outcome = failure(
        ToolStatus.ERROR,
        message,
        code="rate_limited",
        duration_ms=duration_ms,
    )
    outcome.content += " 不要重试。"
    return outcome


def quota_failure(
    display_name: str,
    upstream_message: str,
    *,
    sensitive_values: tuple[str, ...] | list[str] = (),
    duration_ms: int = 0,
) -> ToolOutcome:
    message = redact_sensitive(upstream_message, sensitive_values).strip()
    base = f"{display_name}今日额度已用完，请明天再试"
    user_message = base
    numbers = re.findall(r"\d+(?:\.\d+)?", message)
    if numbers:
        user_message += f"（上游信息：{message[:240]}）"
    content = (
        f"[ERROR] {user_message}。不要重试，本轮不要再次调用此工具；"
        "请直接告诉用户今日额度已用完。"
    )
    return ToolOutcome(
        ToolStatus.ERROR,
        content,
        duration_ms=duration_ms,
        error_code="quota_exceeded",
        extra={
            "summary": user_message,
            "quota_exceeded": True,
            "quota_numbers": numbers,
        },
    )


def _error_value(payload: Any) -> Any:
    if not isinstance(payload, dict):
        return None
    error = payload.get("error")
    if error is None or error == "" or error == {} or error == []:
        return None
    return error


def _error_message(error: Any) -> str:
    if isinstance(error, dict):
        for key in ("message", "detail", "description", "code"):
            if error.get(key):
                return str(error[key])
        return json.dumps(error, ensure_ascii=False)
    return str(error)


def _has_http_detail_url(value: Any, depth: int = 0) -> bool:
    if depth > 12:
        return False
    if isinstance(value, dict):
        detail = value.get("detailUrl")
        if isinstance(detail, str) and detail.startswith(("http://", "https://")):
            return True
        return any(_has_http_detail_url(item, depth + 1) for item in value.values())
    if isinstance(value, list):
        return any(_has_http_detail_url(item, depth + 1) for item in value)
    return False


def _structured(result: Any) -> Any:
    for attr in ("structured_content", "structuredContent"):
        value = getattr(result, attr, None)
        if value is not None:
            return value
    return None


def _highlight(renderer: str, row: dict) -> str:
    if renderer == "flight-list":
        parts = [row.get("airline"), f"{row.get('depart', '')}→{row.get('arrive', '')}".strip("→")]
        if row.get("price_cny") is not None:
            parts.append(f"¥{row['price_cny']}")
    elif renderer == "hotel-list":
        parts = [row.get("name"), row.get("area")]
        if row.get("price_cny_per_night") is not None:
            parts.append(f"¥{row['price_cny_per_night']}/晚")
    else:
        parts = [row.get("name"), row.get("category")]
    return " ".join(str(p) for p in parts if p)


def _count_summary(renderer: str, data: dict) -> tuple[str, bool]:
    key, unit = _LIST_KEYS.get(renderer, (None, "条"))
    rows = data.get(key) if key else None
    if not isinstance(rows, list):
        # Count strategy on a non-list renderer: fall back to text length.
        text = json.dumps(data, ensure_ascii=False)
        return _truncate(text, 400), not data
    if not rows:
        return f"返回 0 {unit}", True
    lines = [_highlight(renderer, r) for r in rows[:3] if isinstance(r, dict)]
    summary = f"返回 {len(rows)} {unit}"
    if renderer == "flight-list":
        prices = [r.get("price_cny") for r in rows if isinstance(r, dict) and isinstance(r.get("price_cny"), (int, float))]
        if prices:
            summary += f"，最低 ¥{min(prices):g}"
    if lines:
        summary += "：" + "；".join(lines) + ("；…" if len(rows) > 3 else "")
    return summary, False


def normalize(result: Any, *, plugin: str, tool: str, display_name: str, spec: ToolSpec,
              demo: bool, artifact_id: str, duration_ms: int = 0,
              content_max_chars: int = TOOL_CONTENT_MAX_CHARS,
              sensitive_values: tuple[str, ...] | list[str] = ()) -> ToolOutcome:
    """Turn a successful (non-``isError``) MCP ``CallToolResult`` into an outcome."""
    structured = _structured(result)
    # Plain Markdown is user-visible data. Do not strip leading invisible
    # characters or otherwise normalize the provider's text.
    text = "\n".join(t for t in _texts(result) if t)

    parsed_text: Any = None
    if text:
        try:
            parsed_text = json.loads(text)
        except ValueError:
            parsed_text = None

    structured_error = _error_value(structured)
    text_error = _error_value(parsed_text)
    if isinstance(structured, dict) and set(structured) == {"result"}:
        inner = structured["result"]
        structured_error = structured_error or _error_value(inner)
    error = structured_error or text_error
    if error is not None:
        message = redact_sensitive(_error_message(error), sensitive_values)[:300]
        if is_quota_error(message):
            return quota_failure(
                display_name, message,
                sensitive_values=sensitive_values, duration_ms=duration_ms,
            )
        if not is_auth_error(message) and is_rate_limit_error(message):
            return rate_limit_failure(duration_ms=duration_ms)
        status = ToolStatus.NEEDS_AUTH if is_auth_error(message) else ToolStatus.ERROR
        return failure(
            status,
            f"{display_name} 返回错误：{message or '上游服务未提供错误详情'}",
            code="needs_auth" if status is ToolStatus.NEEDS_AUTH else "upstream_error",
            duration_ms=duration_ms,
        )

    if isinstance(structured, dict) and set(structured) == {"result"}:
        # FastMCP wraps primitive return values as {"result": value}.
        inner = structured["result"]
        structured = inner if isinstance(inner, dict) else None
        if isinstance(inner, str):
            text = inner
    data: dict[str, Any]
    if isinstance(structured, dict):
        data = dict(structured)
    else:
        payload: Any = text
        # Markdown stays byte-for-byte for real prose, but a provider that
        # serializes structured JSON into the text channel must keep that
        # structure for visual renderers (Tianyi returns nested trip/hotel
        # objects this way).
        if (
            spec.extract
            or spec.renderer != "markdown"
            or text.lstrip().startswith("{")
        ):
            try:
                payload = json.loads(text) if text else {}
            except ValueError:
                payload = text
        if spec.extract and isinstance(payload, dict):
            payload = payload.get(spec.extract, "")
        if isinstance(payload, dict):
            data = payload
        else:
            data = {"markdown": payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)}

    fallback = bool(data.pop("fallback", False))
    source_url = data.pop("source_url", None)

    if spec.summary == "count":
        summary, empty = _count_summary(spec.renderer, data)
    else:
        body = data.get("markdown") if isinstance(data.get("markdown"), str) else json.dumps(data, ensure_ascii=False)
        empty = not (body or "").strip() or body in ("{}", "[]")
        key = _LIST_KEYS.get(spec.renderer, (None,))[0]
        if key and isinstance(data.get(key), list):
            empty = not data[key]
        summary = _truncate(body or "", max(1, content_max_chars))
    status = ToolStatus.EMPTY if empty else ToolStatus.OK

    title = display_name
    provenance = {"plugin": plugin, "tool": tool, "demo": demo, "fallback": fallback}
    if isinstance(source_url, str) and source_url.startswith(("http://", "https://")):
        provenance["source_url"] = source_url
    if demo:
        # Forced by the manifest's dataClass, in both channels. The renderer
        # also shows a badge from provenance.demo; data.demo_notice is there so
        # an exported / generic view still carries the marking.
        title = f"【{DEMO_LABEL}】{title}"
        data["demo_notice"] = DEMO_NOTICE
    if fallback:
        title += "（降级数据）"

    if status is ToolStatus.EMPTY:
        content = f"[EMPTY] {display_name} 没有找到结果。不要用同样的参数重试。"
        ui_summary = "没有找到结果"
        artifact = None
    else:
        ui_summary = summary.split("\n", 1)[0][:200]
        artifact = Artifact(id=artifact_id, renderer=spec.renderer, title=title, data=data,
                            provenance=provenance)
        link_notice = ""
        if (
            plugin == "tianyi-travel"
            and tool in {"check_flight", "check_train", "check_hotel"}
            and not _has_http_detail_url(data)
        ):
            link_notice = (
                "[链接状态：本次结果未提供 http(s) detailUrl。"
                "界面卡片展示航班/车次/酒店及价格，但没有详情或预订链接；"
                "不要声称可以点击卡片查看详情或预订。] "
            )
        content = (f"[OK] {link_notice}{summary}\n[artifact:{artifact_id} 已展示给用户；无需复述全文，"
                   "不要改写其中的价格与链接]")
    if fallback:
        content = "【数据源不可用，以下为降级数据】" + content
        ui_summary = "降级数据 · " + ui_summary
    if demo:
        content = f"【{DEMO_NOTICE}】" + content
        ui_summary = f"{DEMO_LABEL} · " + ui_summary
    return ToolOutcome(status=status, content=content, artifact=artifact, duration_ms=duration_ms,
                       extra={"summary": ui_summary})
