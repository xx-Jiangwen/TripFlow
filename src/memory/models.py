"""Contracts for the MySQL-backed long-term memory store (design §8.6)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

MemoryScope = Literal["global", "trip"]
MemorySource = Literal["user_explicit", "user_confirmed", "inferred"]
MemoryStatus = Literal["proposed", "active", "archived"]


class MemoryItem(BaseModel):
    id: str
    user_id: str
    scope: MemoryScope
    trip_id: str | None = None
    category: str
    value: Any
    source: MemorySource
    status: MemoryStatus
    evidence: dict[str, Any] = Field(default_factory=dict)
    updated_at: str | None = None
    expires_at: str | None = None
    version: int = 1


class MemoryProposal(BaseModel):
    category: str = "note"
    value: Any
    evidence: str


class MemoryCandidate(BaseModel):
    id: str
    category: str
    value: Any
    trip_ids: list[str]
    memory_ids: list[str]
    trip_count: int
