"""Topic blocks and incremental summaries (design §8.5)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

from src.agents.json_utils import extract_json
from src.state.travel_state import FieldValue, TravelState
from src.agent.store import TurnFenced

logger = logging.getLogger("tripflow")

_BACKGROUND: set[asyncio.Task] = set()
_TRACKED = ("dest", "origin", "days", "budget_cny", "start_date", "members", "interests")


class TopicBlock(BaseModel):
    topic_id: str
    title: str
    trip_id: str | None = None
    turn_ranges: list[list[int]] = Field(default_factory=list)
    decisions: list[str] = Field(default_factory=list)
    rejected: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    artifacts: list[str] = Field(default_factory=list)
    degraded_index: list[str] = Field(default_factory=list)
    summary_version: int = 0


@dataclass
class TopicSummaryResult:
    block: TopicBlock | None = None
    index_lines: list[str] = field(default_factory=list)
    error: str | None = None
    stripped_facts: list[str] = field(default_factory=list)


def _range_for(turns: list[int]) -> list[list[int]]:
    values = sorted(set(turns))
    if not values:
        return []
    ranges: list[list[int]] = []
    start = previous = values[0]
    for value in values[1:]:
        if value == previous + 1:
            previous = value
            continue
        ranges.append([start, previous])
        start = previous = value
    ranges.append([start, previous])
    return ranges


def merge_turn_ranges(*groups: list[list[int]]) -> list[list[int]]:
    turns = [n for group in groups for pair in group for n in pair]
    return _range_for(turns)


def _state_values(state: TravelState | dict[str, Any] | None) -> set[str]:
    if state is None:
        return set()
    if isinstance(state, dict):
        try:
            state = TravelState.model_validate(state)
        except ValueError:
            return set()
    values: set[str] = set()
    for name in _TRACKED:
        field_value = getattr(state, name, None)
        if not isinstance(field_value, FieldValue) or not field_value.is_set():
            continue
        value = field_value.value
        if isinstance(value, list):
            values.update(str(item).strip() for item in value if str(item).strip())
        elif value is not None and str(value).strip():
            values.add(str(value).strip())
    return values


def strip_state_facts(block: TopicBlock, state: TravelState | dict[str, Any] | None) -> list[str]:
    """Remove TravelState values from every text field, deterministically."""
    values = sorted(_state_values(state), key=len, reverse=True)
    stripped: list[str] = []
    if not values:
        return stripped
    for attr in ("decisions", "rejected", "open_questions"):
        cleaned: list[str] = []
        for text in getattr(block, attr):
            original = text
            for value in values:
                if value in text:
                    text = text.replace(value, "")
                    stripped.append(value)
            text = re.sub(r"\s+", " ", text).strip(" ，,；;：:+")
            if text and text != original:
                text = f"{text}（事实见旅行状态）"
            if text:
                cleaned.append(text[:400])
        setattr(block, attr, cleaned)
    if stripped:
        logger.info("[topics] stripped TravelState facts from block %s: %s",
                    block.topic_id, ",".join(sorted(set(stripped))))
    return sorted(set(stripped))


def _text_length(block: TopicBlock) -> int:
    return sum(len(text) for attr in ("decisions", "rejected", "open_questions")
               for text in getattr(block, attr))


def enforce_block_cap(block: TopicBlock, cap: int) -> None:
    """A deterministic final guard after the optional re-compression call."""
    if _text_length(block) <= cap:
        return
    remaining = cap
    for attr in ("decisions", "rejected", "open_questions"):
        kept: list[str] = []
        for text in getattr(block, attr):
            if remaining <= 0:
                break
            item = text[:remaining]
            kept.append(item)
            remaining -= len(item)
        setattr(block, attr, kept)


def _json(value: Any) -> Any:
    if isinstance(value, (str, bytes, bytearray)):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return None
    return value


def first_user_sentence(rows: list[dict[str, Any]]) -> str:
    for row in sorted(rows, key=lambda item: (item.get("turn_index", 0), item.get("seq", 0))):
        if row.get("role") == "user" and (row.get("content") or "").strip():
            text = str(row["content"]).strip().replace("\n", " ")
            match = re.match(r"(.+?[。！？!?])", text)
            return (match.group(1) if match else text)[:120]
    return "（无用户原文）"


def degraded_index_lines(rows: list[dict[str, Any]]) -> list[str]:
    turns = sorted({int(row["turn_index"]) for row in rows})
    lines: list[str] = []
    for start, end in _range_for(turns):
        segment = [row for row in rows if start <= int(row["turn_index"]) <= end]
        prefix = f"第 {start} 轮" if start == end else f"第 {start}–{end} 轮"
        lines.append(f"{prefix}：{first_user_sentence(segment)}")
    return lines


def _parse_block(raw: Any, *, topic_id: str, title: str, trip_id: str | None,
                 version: int) -> TopicBlock | None:
    raw = _json(raw)
    if not isinstance(raw, dict):
        return None
    try:
        block = TopicBlock.model_validate(raw)
    except ValueError:
        return None
    block.topic_id = topic_id
    block.title = title
    block.trip_id = trip_id
    block.summary_version = version
    return block


def prior_block(topic: dict[str, Any]) -> TopicBlock | None:
    return _parse_block(
        topic.get("block"),
        topic_id=str(topic["topic_id"]),
        title=str(topic.get("title") or "旅行话题"),
        trip_id=topic.get("trip_id"),
        version=int(topic.get("summary_version") or 0),
    )


def _artifact_ids(rows: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for row in rows:
        if row.get("role") != "tool":
            continue
        meta = _json(row.get("tool_calls")) or {}
        artifact_id = meta.get("artifact_id") if isinstance(meta, dict) else None
        if isinstance(artifact_id, str) and artifact_id and artifact_id not in out:
            out.append(artifact_id)
    return out


async def _model_block(llm: Any, *, topic: dict[str, Any], old: TopicBlock | None,
                       rows: list[dict[str, Any]], cap: int) -> TopicBlock:
    prompt = (
        "把话题增量整理成结构化 JSON，只记讨论过程、决定、否决和未决问题。"
        "禁止写入日期、目的地、人数等已经进入 TravelState 的事实。"
        f"文本字段总长不超过 {cap} 字。输出字段：decisions, rejected, open_questions，"
        "均为字符串数组。"
    )
    payload = {
        "topic": {"title": topic.get("title"), "trip_id": topic.get("trip_id")},
        "old_block": old.model_dump(mode="json") if old else None,
        "new_turns": [
            {
                "turn_index": row.get("turn_index"),
                "role": row.get("role"),
                "content": (row.get("content") or "")[:1200],
            }
            for row in sorted(rows, key=lambda item: (item.get("turn_index", 0), item.get("seq", 0)))
        ],
    }
    response = await llm.chat_messages(
        [{"role": "system", "content": prompt},
         {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
        stream=False,
        disable_thinking=True,
        response_format={"type": "json_object"},
    )
    data = extract_json(response.content or "")
    if not isinstance(data, dict):
        raise ValueError("topic summary is not a JSON object")
    return TopicBlock(
        topic_id=str(topic["topic_id"]),
        title=str(topic.get("title") or "旅行话题"),
        trip_id=topic.get("trip_id"),
        turn_ranges=merge_turn_ranges(
            old.turn_ranges if old else [],
            _range_for([int(row["turn_index"]) for row in rows]),
        ),
        decisions=[str(x)[:400] for x in data.get("decisions") or [] if str(x).strip()],
        rejected=[str(x)[:400] for x in data.get("rejected") or [] if str(x).strip()],
        open_questions=[str(x)[:400] for x in data.get("open_questions") or [] if str(x).strip()],
        artifacts=list(dict.fromkeys([
            *(old.artifacts if old else []),
            *_artifact_ids(rows),
        ])),
        degraded_index=list(old.degraded_index if old else []),
        summary_version=(old.summary_version if old else 0) + 1,
    )


async def summarize_topic(
    llm: Any,
    *,
    topic: dict[str, Any],
    evicted_rows: list[dict[str, Any]],
    travel_state: TravelState | dict[str, Any] | None,
    char_cap: int = 400,
    timeout_s: float = 20.0,
) -> TopicSummaryResult:
    """Summarize one evicted segment; never raises into the reply path."""
    if not evicted_rows:
        return TopicSummaryResult()
    old = prior_block(topic)
    try:
        block = await asyncio.wait_for(
            _model_block(llm, topic=topic, old=old, rows=evicted_rows, cap=char_cap),
            timeout_s,
        )
        if _text_length(block) > char_cap:
            # Re-compress the block itself. The prompt states the hard cap.
            compressed = await asyncio.wait_for(
                _model_block(llm, topic=topic, old=block, rows=[], cap=char_cap),
                timeout_s,
            )
            compressed.turn_ranges = block.turn_ranges
            compressed.artifacts = block.artifacts
            block = compressed
        enforce_block_cap(block, char_cap)
        stripped = strip_state_facts(block, travel_state)
        enforce_block_cap(block, char_cap)
        if str(topic.get("title") or "").strip() == "闲聊":
            block.decisions = block.decisions[:1]
            block.rejected = []
            block.open_questions = []
        return TopicSummaryResult(block=block, stripped_facts=stripped)
    except Exception as exc:  # noqa: BLE001 - summary failure must degrade, not block
        logger.warning("[topics] summary failed for %s: %s",
                       topic.get("topic_id"), type(exc).__name__)
        return TopicSummaryResult(index_lines=degraded_index_lines(evicted_rows),
                                  error=type(exc).__name__)


def schedule_topic_summary(
    store: Any,
    llm: Any,
    *,
    user_id: str,
    conversation_id: str,
    topic: dict[str, Any],
    evicted_rows: list[dict[str, Any]],
    travel_state: TravelState | dict[str, Any] | None,
    char_cap: int = 400,
) -> asyncio.Task | None:
    """Persist an incremental block in the background; the reply never waits."""
    if llm is None or not evicted_rows:
        return None

    async def run() -> None:
        result = await summarize_topic(
            llm,
            topic=topic,
            evicted_rows=evicted_rows,
            travel_state=travel_state,
            char_cap=char_cap,
        )
        if result.block is None:
            logger.warning("[topics] keeping segment as an index line: %s",
                           result.index_lines)
            if result.index_lines:
                current = prior_block(topic)
                raw = topic.get("block") if isinstance(topic.get("block"), dict) else {}
                raw = {
                    **raw,
                    "topic_id": topic.get("topic_id"),
                    "title": topic.get("title"),
                    "trip_id": topic.get("trip_id"),
                    "turn_ranges": raw.get("turn_ranges") or (
                        current.turn_ranges if current else []
                    ),
                    "decisions": raw.get("decisions") or (
                        current.decisions if current else []
                    ),
                    "rejected": raw.get("rejected") or (
                        current.rejected if current else []
                    ),
                    "open_questions": raw.get("open_questions") or (
                        current.open_questions if current else []
                    ),
                    "artifacts": raw.get("artifacts") or (
                        current.artifacts if current else []
                    ),
                    "degraded_index": list(dict.fromkeys([
                        *(raw.get("degraded_index") or []),
                        *result.index_lines,
                    ])),
                    "summary_version": raw.get("summary_version") or (
                        current.summary_version if current else 0
                    ),
                }
                try:
                    await store.save_topic_index(
                        user_id, conversation_id, str(topic["topic_id"]), raw,
                    )
                except TurnFenced:
                    logger.info(
                        "[topics] fenced summary write refused for %s",
                        topic["topic_id"],
                    )
            return
        try:
            applied = await store.save_topic_block(
                user_id,
                conversation_id,
                str(topic["topic_id"]),
                result.block.model_dump(mode="json"),
                expected_version=int(topic.get("summary_version") or 0),
            )
        except TurnFenced:
            logger.info(
                "[topics] fenced summary write refused for %s",
                topic["topic_id"],
            )
            return
        if not applied:
            logger.info("[topics] stale summary write refused for %s", topic["topic_id"])

    task = asyncio.create_task(run())
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)
    return task


async def wait_background_summaries() -> None:
    """Test/shutdown helper; application turns never wait on this."""
    while _BACKGROUND:
        await asyncio.gather(*list(_BACKGROUND), return_exceptions=True)
