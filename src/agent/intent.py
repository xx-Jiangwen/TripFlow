"""Typed TurnIntent and resolver contracts (design §8.3)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

IntentKind = Literal[
    "answer_pending",
    "answer_rejected",
    "continue",
    "switch_topic",
    "new_topic",
    "chitchat",
]
IntentSource = Literal["rule", "model", "fallback"]


class RelatedTopic(BaseModel):
    topic_id: str
    why: str = ""


class Ambiguity(BaseModel):
    question: str
    options: list[str] = Field(default_factory=list)


class GuideQuery(BaseModel):
    city: str
    topic: str | None = None


class TurnIntent(BaseModel):
    kind: IntentKind
    topic_id: str | None = None
    trip_ref: str | None = None
    rewritten: str = ""
    slot_answers: dict[str, Any] = Field(default_factory=dict)
    related: list[RelatedTopic] = Field(default_factory=list)
    needs_history: bool = False
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    source: IntentSource = "rule"
    ambiguity: Ambiguity | None = None
    guide_queries: list[GuideQuery] = Field(default_factory=list)
    trace: dict[str, Any] = Field(default_factory=dict)

    @field_validator("rewritten")
    @classmethod
    def _strip_rewrite(cls, value: str) -> str:
        return value.strip()

    def compact(self) -> dict[str, Any]:
        """The compact form injected into the current-round model context."""
        return {
            "kind": self.kind,
            "topic_id": self.topic_id,
            "trip_ref": self.trip_ref,
            "slot_answers": self.slot_answers,
            "related": [item.model_dump() for item in self.related],
            "needs_history": self.needs_history,
            "confidence": self.confidence,
            "ambiguity": self.ambiguity.model_dump() if self.ambiguity else None,
            "guide_queries": [query.model_dump() for query in self.guide_queries],
        }


class ResolverModelOutput(BaseModel):
    """The deliberately small model-facing schema; source/confidence are host-owned."""

    kind: IntentKind
    topic_id: str | None = None
    rewritten: str = ""
    related: list[RelatedTopic] | list[str] = Field(default_factory=list)
    needs_history: bool = False
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)

    @field_validator("rewritten")
    @classmethod
    def _strip_rewrite(cls, value: str) -> str:
        return value.strip()
