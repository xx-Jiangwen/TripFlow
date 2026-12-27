"""Typed, non-executable proposals produced by the semantic model."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SemanticIntent = Literal[
    "answer",
    "update_state",
    "change_state",
    "new_trip",
    "switch_topic",
    "cancel",
    "chitchat",
    "route_retry",
    "continue",
]
PatchTarget = Literal[
    "travel_state",
    "route_draft",
    "trip",
    "preference",
]
PatchOperation = Literal["set", "add", "remove", "replace", "clear"]


class Evidence(BaseModel):
    """A quote tying a proposal to the user or to an already persisted fact."""

    model_config = ConfigDict(extra="forbid")

    quote: str = Field(min_length=1, max_length=500)
    source: Literal["user", "current_state", "history"] = "user"
    field: str | None = None

    @field_validator("quote")
    @classmethod
    def _clean_quote(cls, value: str) -> str:
        return value.strip()


class StatePatch(BaseModel):
    """A proposed change. Only the host reducer may apply it."""

    model_config = ConfigDict(extra="forbid")

    target: PatchTarget
    field: str = Field(min_length=1, max_length=80)
    operation: PatchOperation = "set"
    value: Any = None
    evidence: Evidence
    explicit: bool = False

    @field_validator("field")
    @classmethod
    def _clean_field(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def _value_shape(self) -> "StatePatch":
        if self.operation in {"add", "set", "replace"} and self.value is None:
            raise ValueError("set/add/replace 必须提供 value")
        return self


class Clarification(BaseModel):
    """One targeted question the host may emit without invoking a tool."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=500)
    options: list[str] = Field(default_factory=list, max_length=20)
    field: str | None = Field(default=None, max_length=80)
    input_type: Literal["text", "date", "date_range", "party"] = "text"
    reason: str = Field(default="ambiguous", max_length=80)

    @field_validator("question")
    @classmethod
    def _clean_question(cls, value: str) -> str:
        return value.strip()

    @field_validator("options")
    @classmethod
    def _clean_options(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(value.strip() for value in values if value.strip()))


class PreferenceCandidate(BaseModel):
    """W2 integration placeholder; W1 records it but never writes memory."""

    model_config = ConfigDict(extra="forbid")

    category: str = Field(min_length=1, max_length=80)
    value: str = Field(min_length=1, max_length=500)
    evidence: Evidence
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class SemanticTurnPlan(BaseModel):
    """The complete model proposal for one user turn."""

    model_config = ConfigDict(extra="forbid")

    intent: SemanticIntent
    topic_target: str | None = Field(default=None, max_length=80)
    topic_id: str | None = Field(default=None, max_length=80)
    rewritten: str = Field(default="", max_length=2000)
    patches: list[StatePatch] = Field(default_factory=list, max_length=32)
    clarification: Clarification | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: list[Evidence] = Field(default_factory=list, max_length=32)
    guide_queries: list[dict[str, Any]] = Field(default_factory=list, max_length=3)
    related: list[dict[str, str]] = Field(default_factory=list, max_length=10)
    needs_history: bool = False
    preference_candidates: list[PreferenceCandidate] = Field(
        default_factory=list, max_length=5,
    )

    @model_validator(mode="after")
    def _ordered_proposal(self) -> "SemanticTurnPlan":
        if self.clarification is not None and self.patches:
            # A model cannot both make an ambiguous rewrite and partially commit it.
            raise ValueError("clarification 与 patches 不能同时存在")
        return self
