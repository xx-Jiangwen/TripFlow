"""Pure write-time matching decision table for explicit statements (§2A.4).

No storage, model or network dependency: the store loads candidates and applies
the returned plan.  Rows are numbered as in the plan:

1. no existing item -> create
2. canonical key equal -> same (append quote)
3. same value, opposite polarity, no correction cue -> conflict
4. correction cue with an opposite-polarity target -> archive target, create
5. single-valued category, different value -> conflict
6. multi-valued, same polarity, different value, similarity >= same -> same?
7. otherwise -> compatible (create silently)
8. unknown old key -> treated as a different value, rows 5-7 by category
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from src.memory.rules import (
    SINGLE_VALUED_CATEGORIES,
    canonical_key,
    human_value,
    opposite_polarity_key,
    polarity as value_polarity,
)

CONFLICT_OPTIONS = ("改成新的", "两条都留")
SAME_OPTIONS = ("同一个意思", "两条都留")

CHOICE_REPLACE = "改成新的"
CHOICE_MERGE = "同一个意思"
CHOICE_KEEP = "两条都留"


@dataclass(frozen=True)
class ExistingMemory:
    id: str
    category: str
    value: Any
    key: str | None
    polarity: str
    similarity: float | None = None
    updated_at: str | None = None
    quote: str = ""

    @classmethod
    def from_item(cls, item: Any, similarity: float | None = None) -> "ExistingMemory":
        return cls(
            id=str(item.id),
            category=item.category,
            value=item.value,
            key=canonical_key(item.category, item.value),
            polarity=value_polarity(item.category, item.value),
            similarity=similarity,
            updated_at=getattr(item, "updated_at", None),
            quote=_item_quote(item),
        )


def _item_quote(item: Any) -> str:
    evidence = getattr(item, "evidence", None)
    if not isinstance(evidence, dict):
        return ""
    quotes = evidence.get("quotes")
    if isinstance(quotes, list) and quotes:
        return str(quotes[-1] or "")
    return str(evidence.get("quote") or "")


@dataclass(frozen=True)
class MemoryQuestion:
    kind: str  # "conflict" | "same"
    existing_id: str
    new_id: str
    existing_text: str
    new_text: str
    new_quote: str
    question: str
    options: tuple[str, ...]

    @property
    def field(self) -> str:
        return "memory"

    def pending_payload(self, *, conversation_id: str | None = None,
                        turn_index: int | None = None,
                        category: str = "") -> dict[str, Any]:
        return {
            "kind": "memory",
            "relation": self.kind,
            "existing_id": self.existing_id,
            "new_id": self.new_id,
            "existing_text": self.existing_text,
            "new_text": self.new_text,
            "new_quote": self.new_quote,
            "question": self.question,
            "options": list(self.options),
            "field": "memory",
            "slot": "memory",
            "category": category,
            "conversation_id": conversation_id,
            "turn_index": turn_index,
        }

    def event_payload(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "options": list(self.options),
            "field": "memory",
        }


def build_question(kind: str, *, existing_item: Any, new_item: Any,
                   new_quote: str) -> MemoryQuestion:
    old_text = human_value(existing_item.category, existing_item.value)
    new_text = human_value(new_item.category, new_item.value)
    if kind == "same":
        question = (
            f"你之前记的是『{old_text}』，这次说的是『{new_text}』。是同一个意思吗？"
        )
        options = SAME_OPTIONS
    else:
        question = (
            f"你之前记的是『{old_text}』，这次说的是『{new_text}』。"
            "要改成新的，还是两条都留？"
        )
        options = CONFLICT_OPTIONS
    return MemoryQuestion(
        kind=kind,
        existing_id=str(existing_item.id),
        new_id=str(new_item.id),
        existing_text=old_text,
        new_text=new_text,
        new_quote=new_quote,
        question=question,
        options=tuple(options),
    )


@dataclass
class WritePlan:
    relation: str
    create: bool
    archive_ids: list[str] = field(default_factory=list)
    append_to: str | None = None
    question_kind: str | None = None
    question_against: str | None = None
    reason: str = ""


def _nearest(candidates: list[ExistingMemory]) -> ExistingMemory | None:
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda item: (
            item.similarity if item.similarity is not None else float("-inf"),
            item.updated_at or "",
        ),
    )


def decide_write(
    existing: list[ExistingMemory],
    *,
    category: str,
    value: Any,
    correction: bool,
    same_threshold: float,
) -> WritePlan:
    """Apply the explicit-statement decision table to one memory statement."""
    key = canonical_key(category, value)
    new_polarity = value_polarity(category, value)

    # Row 1: nothing to compare against.
    if not existing:
        return WritePlan("create", create=True, reason="row1_no_existing")

    # Row 2: the same canonical key in other words.
    same_key = [item for item in existing if key is not None and item.key == key]
    if same_key:
        return WritePlan(
            "same",
            create=False,
            append_to=same_key[0].id,
            reason="row2_canonical_key_equal",
        )

    # Row 4: correction cue with an opposite-polarity target.
    opposite_key = opposite_polarity_key(category, value)
    if correction:
        targets = [
            item for item in existing
            if item.key is not None
            and opposite_key is not None
            and item.key == opposite_key
            and item.polarity != new_polarity
        ]
        if targets:
            return WritePlan(
                "correction",
                create=True,
                archive_ids=[item.id for item in targets],
                reason="row4_correction_target",
            )

    # Row 3: same value, opposite polarity, without a correction cue.
    if not correction and opposite_key is not None:
        opposite = [
            item for item in existing
            if item.key == opposite_key and item.polarity != new_polarity
        ]
        if opposite:
            return WritePlan(
                "conflict",
                create=True,
                question_kind="conflict",
                question_against=opposite[0].id,
                reason="row3_same_value_opposite_polarity",
            )

    # Row 5: single-valued category with a different canonical value.
    if category in SINGLE_VALUED_CATEGORIES:
        return WritePlan(
            "conflict",
            create=True,
            question_kind="conflict",
            question_against=existing[0].id,
            reason="row5_single_valued_different_value",
        )

    # Row 6/7: multi-valued category, different canonical value.
    same_polarity = [item for item in existing if item.polarity == new_polarity]
    nearest = _nearest(same_polarity)
    if (
        nearest is not None
        and nearest.similarity is not None
        and nearest.similarity >= same_threshold
    ):
        reason = (
            "row8_unknown_key_high_similarity"
            if nearest.key is None else "row6_multi_valued_high_similarity"
        )
        return WritePlan(
            "same?",
            create=True,
            question_kind="same",
            question_against=nearest.id,
            reason=reason,
        )
    return WritePlan("compatible", create=True, reason="row7_multi_valued_compatible")


def match_answer(question: dict[str, Any] | None, message: str) -> str | None:
    """Return the host choice when ``message`` answers the pending question."""
    if not isinstance(question, dict) or question.get("kind") != "memory":
        return None
    text = _normalize_answer(message)
    if not text:
        return None
    options = [str(option) for option in question.get("options") or []]
    for option in options:
        normalized = _normalize_answer(option)
        if not normalized:
            continue
        pattern = re.compile(
            rf"^(?:(?:我选|那就|选|要|就))?{re.escape(normalized)}"
            r"(?:吧|呀|啊|了|呢|哦)?$"
        )
        if pattern.fullmatch(text):
            return option
    return None


_ANSWER_PUNCTUATION = re.compile(
    r"[\s，。！？；：、,.!?;:…~～\"'“”‘’()（）\[\]【】《》<>]+"
)


def _normalize_answer(value: str) -> str:
    return _ANSWER_PUNCTUATION.sub("", value or "")
