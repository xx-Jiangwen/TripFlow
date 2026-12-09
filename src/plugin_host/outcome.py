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
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from .manifest import ToolSpec

TOOL_CONTENT_MAX_CHARS = 2000
DEMO_LABEL = "演示数据"
DEMO_NOTICE = "演示数据，非真实报价，不可作为预订依据"

_LIST_KEYS = {"flight-list": ("flights", "条航班"), "hotel-list": ("hotels", "家酒店"),
              "poi-list": ("pois", "个地点")}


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


def _truncate(text: str, limit: int = TOOL_CONTENT_MAX_CHARS) -> str:
    return text if len(text) <= limit else text[:limit] + "…（已截断）"


def _texts(result: Any) -> list[str]:
    return [getattr(c, "text", "") or "" for c in (getattr(result, "content", None) or [])]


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
              content_max_chars: int = TOOL_CONTENT_MAX_CHARS) -> ToolOutcome:
    """Turn a successful (non-``isError``) MCP ``CallToolResult`` into an outcome."""
    structured = _structured(result)
    text = "\n".join(t for t in _texts(result) if t).strip()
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
        if spec.extract or spec.renderer != "markdown":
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
        content = (f"[OK] {summary}\n[artifact:{artifact_id} 已展示给用户；无需复述全文，"
                   "不要改写其中的价格与链接]")
    if fallback:
        content = "【数据源不可用，以下为降级数据】" + content
        ui_summary = "降级数据 · " + ui_summary
    if demo:
        content = f"【{DEMO_NOTICE}】" + content
        ui_summary = f"{DEMO_LABEL} · " + ui_summary
    return ToolOutcome(status=status, content=content, artifact=artifact, duration_ms=duration_ms,
                       extra={"summary": ui_summary})
