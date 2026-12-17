"""Transcript rows and context assembly (design §8.2, §8.4).

A turn is stored as ordered rows in ``conversation_messages`` (same
``turn_index``, increasing ``seq``):

* ``user``      — the user's text                                (seq 0)
* ``assistant`` — text of one LLM step, plus the tool calls it made
* ``tool``      — one per call: the *model-facing* outcome text in ``content``,
                  ``{call_id, name, args, status, artifact_id, duration_ms}``
                  in ``tool_calls`` and the UI line in ``summary``

Artifact data is stored separately (``artifacts`` table) and is never part of
these rows, so it cannot leak into the model context by construction.

Context assembly replays recent turns *whole* (an assistant ``tool_calls``
message must be followed by its ``tool`` replies or the API rejects the
request) newest first, until the token budget is spent.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

from src.state.travel_state import TravelState

from .intent import TurnIntent

DEFAULT_BUDGET_TOKENS = 6000
_MESSAGE_OVERHEAD = 4
SKILLS_MARKER = "\n\n已安装的能力说明："
BREAKDOWN_KEYS = (
    "system", "skills", "tools", "memory", "history", "tool_results", "current",
)


def estimate_tokens(text: str) -> int:
    """Conservative token estimate without a tokenizer.

    CJK characters are ~1 token each on Qwen/OpenAI BPEs; other text is ~4
    characters per token.  Overestimating is the safe side for a budget.
    """
    if not text:
        return 0
    cjk = sum(1 for ch in text if "⺀" <= ch <= "鿿" or "가" <= ch <= "힯" or "＀" <= ch <= "￯")
    return cjk + math.ceil((len(text) - cjk) / 4)


def message_tokens(msg: dict[str, Any]) -> int:
    total = _MESSAGE_OVERHEAD + estimate_tokens(msg.get("content") or "")
    for call in msg.get("tool_calls") or []:
        fn = call.get("function", {})
        total += estimate_tokens(fn.get("name", "")) + estimate_tokens(fn.get("arguments", ""))
    return total


def estimate_prompt_breakdown(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
) -> dict[str, int]:
    """Estimate the model prompt by component without retaining message text."""
    breakdown = {key: 0 for key in BREAKDOWN_KEYS}
    user_indexes = [
        index for index, message in enumerate(messages)
        if message.get("role") == "user"
    ]
    current_start = user_indexes[-1] if user_indexes else len(messages)
    for index, message in enumerate(messages):
        role = message.get("role")
        content = str(message.get("content") or "")
        if role == "system" and index == 0 and SKILLS_MARKER in content:
            system, skills = content.split(SKILLS_MARKER, 1)
            breakdown["system"] += message_tokens({"role": "system", "content": system})
            breakdown["skills"] += message_tokens({
                "role": "system", "content": SKILLS_MARKER + skills,
            })
        elif role == "system":
            category = "memory" if _is_memory_context(content) else "system"
            breakdown[category] += message_tokens(message)
        elif role == "tool":
            breakdown["tool_results"] += message_tokens(message)
        elif index >= current_start:
            breakdown["current"] += message_tokens(message)
        else:
            breakdown["history"] += message_tokens(message)
    if tools:
        breakdown["tools"] = sum(
            estimate_tokens(json.dumps(tool, ensure_ascii=False, separators=(",", ":")))
            + _MESSAGE_OVERHEAD
            for tool in tools
        )
    return breakdown


def estimate_prompt_tokens(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
) -> int:
    return sum(estimate_prompt_breakdown(messages, tools).values())


def _is_memory_context(content: str) -> bool:
    return (
        content.startswith("用户长期记忆")
        or content.startswith("当前话题完整块：")
        or content.startswith("相关话题完整块：")
        or content.startswith("其他话题（仅索引）：")
    )


def _json(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        value = value.decode()
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def rows_to_messages(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One turn's stored rows -> OpenAI chat messages."""
    out: list[dict[str, Any]] = []
    pending: set[str] = set()
    for row in sorted(rows, key=lambda r: r.get("seq", 0)):
        role = row["role"]
        if role == "user":
            out.append({"role": "user", "content": row.get("content") or ""})
        elif role == "assistant":
            calls = _json(row.get("tool_calls")) or []
            msg: dict[str, Any] = {"role": "assistant", "content": row.get("content") or ""}
            if calls:
                msg["tool_calls"] = [{"id": c["id"], "type": "function",
                                      "function": {"name": c["name"], "arguments": c.get("arguments") or "{}"}}
                                     for c in calls]
                pending.update(c["id"] for c in calls)
            out.append(msg)
        elif role == "tool":
            meta = _json(row.get("tool_calls")) or {}
            call_id = meta.get("call_id")
            if call_id in pending:
                out.append({"role": "tool", "tool_call_id": call_id, "content": row.get("content") or ""})
                pending.discard(call_id)
    if pending:
        # A turn cut off between the assistant call and its tool replies (crash
        # mid-turn). Replaying it would be rejected by the API; keep the text only.
        out = [({k: v for k, v in m.items() if k != "tool_calls"} if m.get("tool_calls") else m)
               for m in out if m["role"] != "tool"]
    return out


def group_turns(rows: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    turns: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        turns.setdefault(int(row["turn_index"]), []).append(row)
    return [turns[k] for k in sorted(turns)]


@dataclass
class ContextAssembly:
    messages: list[dict[str, Any]]
    evicted_current_rows: list[dict[str, Any]] = field(default_factory=list)
    included_turns: list[int] = field(default_factory=list)
    history_message_count: int = 0


def _summary_state(raw: Any) -> str:
    try:
        state = TravelState.model_validate(raw) if isinstance(raw, dict) else (
            TravelState.model_validate_json(raw) if isinstance(raw, str) and raw else TravelState()
        )
    except ValueError:
        state = TravelState()
    lines = ["当前话题 TravelState（冲突时以状态为准）"]
    for name, label in (
        ("dest", "目的地"), ("origin", "出发地"), ("start_date", "出发日期"), ("days", "天数"),
        ("members", "同行人"), ("budget_cny", "预算"), ("interests", "兴趣"),
    ):
        value = state.get(name)
        if value is not None:
            lines.append(f"- {label}: {json.dumps(value, ensure_ascii=False)}")
    if len(lines) == 1:
        lines.append("- 尚无已确认字段")
    return "\n".join(lines)


def _block_text(topic: dict[str, Any]) -> str:
    block = topic.get("block")
    if isinstance(block, (str, bytes, bytearray)):
        try:
            block = json.loads(block)
        except (TypeError, ValueError):
            block = None
    if not isinstance(block, dict):
        return ""
    lines = [f"话题：{topic.get('title') or block.get('title') or '未命名'}"]
    ranges = block.get("turn_ranges") or []
    if ranges:
        lines.append("轮次：" + "、".join(
            f"{pair[0]}–{pair[-1]}" if isinstance(pair, list) and pair else str(pair)
            for pair in ranges
        ))
    for key, label in (("decisions", "决定"), ("rejected", "已否决"),
                       ("open_questions", "待定"), ("artifacts", "卡片")):
        values = block.get(key) or []
        if values:
            lines.append(f"{label}：" + "；".join(str(value) for value in values))
    degraded = block.get("degraded_index") or []
    if degraded:
        lines.append("未摘要片段：" + "；".join(str(value) for value in degraded))
    return "\n".join(lines)


def _topic_line(topic: dict[str, Any]) -> str:
    return (
        f"- {topic.get('title') or '未命名'} | {topic.get('status') or 'active'} | "
        f"最后活跃第 {topic.get('last_turn_index') or 0} 轮 | "
        f"行程 {topic.get('trip_id') or '-'}"
    )


def assemble_topic_context(
    history_rows: list[dict[str, Any]],
    *,
    system_prompt: str,
    user_message: str,
    intent: TurnIntent,
    current_topic: dict[str, Any] | None,
    topics: list[dict[str, Any]] | None = None,
    travel_state: Any = None,
    artifact_cards: list[dict[str, Any]] | None = None,
    memory_context: str = "",
    retrieved_snippets: str = "",
    budget_tokens: int = DEFAULT_BUDGET_TOKENS,
) -> ContextAssembly:
    """Build the five layers from design §8.4 and report evicted topic rows.

    Cross-topic continuity (the last two conversation turns) is retained first.
    The remaining budget is filled newest-first for the current topic; pushing
    past the budget evicts the current topic's oldest turns, never its newest.
    Artifact rows are represented only by id/title lines.
    """
    topics = topics or []
    all_turns = group_turns(history_rows)
    recent_turn_ids = [int(turn[0]["turn_index"]) for turn in all_turns[-2:]]
    current_id = current_topic.get("topic_id") if current_topic else None
    current_turns = [
        turn for turn in all_turns
        if current_id and turn[0].get("topic_id") == current_id
    ]

    related_ids = {
        item.topic_id for item in intent.related
        if item.topic_id != current_id
    }
    current_block = _block_text(current_topic) if current_topic else ""
    related_blocks = [
        _block_text(topic) for topic in topics
        if topic.get("topic_id") in related_ids and _block_text(topic)
    ]
    other_lines = [
        _topic_line(topic) for topic in topics
        if topic.get("topic_id") != current_id and topic.get("topic_id") not in related_ids
    ]
    block_parts = []
    if current_block:
        block_parts.extend(["当前话题完整块：", current_block])
    if related_blocks:
        block_parts.extend(["相关话题完整块：", *related_blocks])
    if other_lines:
        block_parts.extend(["其他话题（仅索引）：", *other_lines])

    card_lines = [
        f"- {card.get('id')} | {card.get('title') or card.get('renderer') or '结果卡片'}"
        + ("（旧需求下的结果）" if card.get("stale") else "")
        for card in (artifact_cards or [])
    ]
    state_text = _summary_state(travel_state)
    if card_lines:
        state_text += "\n结果卡片索引：\n" + "\n".join(card_lines)

    prefix = [{"role": "system", "content": system_prompt}]
    if memory_context:
        prefix.append({"role": "system", "content": memory_context})
    if state_text:
        prefix.append({"role": "system", "content": state_text})
    if block_parts:
        prefix.append({"role": "system", "content": "\n\n".join(block_parts)})

    current_round = [{"role": "user", "content": user_message}]
    if intent.rewritten and intent.rewritten != user_message:
        current_round.append({"role": "user", "content": f"自洽改写：{intent.rewritten}"})
    current_round.append({
        "role": "system",
        "content": "TurnIntent：" + json.dumps(intent.compact(), ensure_ascii=False),
    })

    base_cost = sum(message_tokens(msg) for msg in [*prefix, *current_round])
    selected_ids = set(recent_turn_ids)
    selected = [turn for turn in all_turns if int(turn[0]["turn_index"]) in selected_ids]
    selected_ids.update(int(turn[0]["turn_index"]) for turn in current_turns)
    selected = [turn for turn in all_turns if int(turn[0]["turn_index"]) in selected_ids]

    def cost(turn: list[dict[str, Any]]) -> int:
        return sum(message_tokens(msg) for msg in rows_to_messages(turn))

    used = base_cost + sum(cost(turn) for turn in selected)
    evicted: list[dict[str, Any]] = []
    removable = sorted(
        [turn for turn in current_turns if int(turn[0]["turn_index"]) not in recent_turn_ids],
        key=lambda turn: int(turn[0]["turn_index"]),
    )
    for turn in removable:
        if used <= budget_tokens:
            break
        selected.remove(turn)
        used -= cost(turn)
        evicted.extend(turn)

    messages = list(prefix)
    for turn in selected:
        messages.extend(rows_to_messages(turn))
    history_message_count = len(messages)
    if retrieved_snippets:
        messages.append({
            "role": "system",
            "content": "检索片段（来自已被挤出窗口的历史原文，均标注轮次）：\n"
                       + retrieved_snippets,
        })
        history_message_count += 1
    messages.extend(current_round)
    return ContextAssembly(
        messages=messages,
        evicted_current_rows=evicted,
        included_turns=[int(turn[0]["turn_index"]) for turn in selected],
        history_message_count=history_message_count,
    )


def assemble_context(history_rows: list[dict[str, Any]], *, system_prompt: str,
                     user_message: str, memory_context: str = "",
                     retrieved_snippets: str = "",
                     budget_tokens: int = DEFAULT_BUDGET_TOKENS) -> list[dict[str, Any]]:
    """[system] + as many recent whole turns as fit ``budget_tokens`` + current user message.

    Eviction is oldest-first and by whole turn; the current message is always kept.
    """
    kept: list[list[dict[str, Any]]] = []
    used = 0
    for turn in reversed(group_turns(history_rows)):
        msgs = rows_to_messages(turn)
        cost = sum(message_tokens(m) for m in msgs)
        if used + cost > budget_tokens:
            break
        kept.append(msgs)
        used += cost
    messages = [{"role": "system", "content": system_prompt}]
    if memory_context:
        messages.append({"role": "system", "content": memory_context})
    for msgs in reversed(kept):
        messages.extend(msgs)
    if retrieved_snippets:
        messages.append({
            "role": "system",
            "content": "检索片段（来自已被挤出窗口的历史原文，均标注轮次）：\n"
                       + retrieved_snippets,
        })
    messages.append({"role": "user", "content": user_message})
    return messages


@dataclass
class TurnRecorder:
    """Collects the rows of the current turn (after the user row) for persistence."""

    rows: list[dict[str, Any]] = field(default_factory=list)
    _child_rows: dict[str, dict[str, Any]] = field(
        default_factory=dict, init=False, repr=False,
    )

    def assistant(self, text: str, tool_calls: list[dict[str, str]] | None = None) -> None:
        if not text and not tool_calls:
            return
        self.rows.append({"role": "assistant", "content": text or "",
                          "tool_calls": tool_calls or None, "summary": None})

    def tool(self, *, call_id: str, name: str, args: Any, status: str, content: str, summary: str,
             artifact_id: str | None, duration_ms: int, error_code: str | None = None) -> None:
        self.rows.append({"role": "tool", "content": content, "summary": summary,
                          "tool_calls": {"call_id": call_id, "name": name, "args": args, "status": status,
                                         "artifact_id": artifact_id, "duration_ms": duration_ms,
                                         "error_code": error_code}})

    def child_tool_call(self, *, call_id: str, parent_call_id: str, name: str,
                        display_name: str, args_preview: str) -> None:
        """Persist a nested sub-agent step without adding it to model context.

        ``rows_to_messages`` ignores tool rows whose call id is not pending from
        the immediately preceding assistant tool_calls. Child ids are always
        nested under the parent delegate id, so these rows survive reload while
        remaining invalid OpenAI transcript rows that are safely skipped.
        """
        row = {
            "role": "tool",
            "content": "",
            "summary": "",
            "tool_calls": {
                "call_id": call_id,
                "parent_call_id": parent_call_id,
                "name": name,
                "display_name": display_name,
                "args_preview": args_preview,
                "status": "RUNNING",
                "duration_ms": 0,
            },
        }
        self.rows.append(row)
        self._child_rows[call_id] = row

    def child_tool_result(self, *, call_id: str, parent_call_id: str,
                          status: str, summary: str, duration_ms: int,
                          error_code: str | None = None) -> None:
        row = self._child_rows.get(call_id)
        if row is None:
            # A result without a preceding call still belongs in the reloaded
            # tree; keep the fields available from the result event.
            row = {
                "role": "tool",
                "content": "",
                "summary": "",
                "tool_calls": {
                    "call_id": call_id,
                    "parent_call_id": parent_call_id,
                    "name": "",
                    "display_name": "",
                    "args_preview": "",
                    "status": "RUNNING",
                    "duration_ms": 0,
                },
            }
            self.rows.append(row)
            self._child_rows[call_id] = row
        row["summary"] = summary
        row["content"] = summary
        row["tool_calls"].update({
            "status": status,
            "duration_ms": duration_ms,
            "parent_call_id": parent_call_id,
            "error_code": error_code,
        })

    @property
    def full_text(self) -> str:
        return "".join(r["content"] for r in self.rows if r["role"] == "assistant")
