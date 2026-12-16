"""Authenticated memory-management API (design §8.6)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from src.auth.router import _csrf
from src.memory.store import MemoryStore
from src.trips.errors import ServiceUnavailable
from src.trips.router import get_principal

router = APIRouter(prefix="/api/memory", tags=["memory"])


def _pool(request: Request) -> Any:
    pool = getattr(request.app.state, "trip_pool", None)
    if pool is None:
        raise ServiceUnavailable("记忆服务当前不可用")
    return pool


def require_csrf(request: Request) -> None:
    _csrf(request.headers.get("X-Requested-With"))


def get_memory_store(request: Request) -> MemoryStore:
    return MemoryStore(_pool(request))


class MemoryPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: str | None = None
    value: Any = None
    scope: Literal["global", "trip"] | None = None
    trip_id: str | None = None
    status: Literal["proposed", "active", "archived"] | None = None
    evidence: dict[str, Any] | None = None
    expected_version: int | None = None


class ConfirmCandidates(BaseModel):
    model_config = ConfigDict(extra="forbid")
    candidate_ids: list[str]


@router.get("", dependencies=[Depends(require_csrf)])
async def list_memory(
    user_id: Annotated[str, Depends(get_principal)],
    store: Annotated[MemoryStore, Depends(get_memory_store)],
):
    return {"items": [item.model_dump(mode="json") for item in await store.list_items(user_id)]}


@router.patch("/{memory_id}", dependencies=[Depends(require_csrf)])
async def patch_memory(
    memory_id: str,
    payload: MemoryPatch,
    user_id: Annotated[str, Depends(get_principal)],
    store: Annotated[MemoryStore, Depends(get_memory_store)],
):
    if payload.expected_version is not None:
        current = await store.get(user_id, memory_id)
        if current.version != payload.expected_version:
            from src.trips.errors import Conflict

            raise Conflict("记忆已被修改，请刷新后重试")
    item = await store.update(
        user_id, memory_id,
        payload.model_dump(exclude={"expected_version"}, exclude_none=True),
    )
    return item.model_dump(mode="json")


@router.delete("/{memory_id}", dependencies=[Depends(require_csrf)])
async def delete_memory(
    memory_id: str,
    user_id: Annotated[str, Depends(get_principal)],
    store: Annotated[MemoryStore, Depends(get_memory_store)],
):
    item = await store.archive(user_id, memory_id)
    return {"archived": True, "item": item.model_dump(mode="json")}


@router.delete("/archived/purge", dependencies=[Depends(require_csrf)])
async def purge_archived_memory(
    user_id: Annotated[str, Depends(get_principal)],
    store: Annotated[MemoryStore, Depends(get_memory_store)],
):
    purged = await store.purge_archived(user_id)
    return {"purged": purged}


@router.delete("/{memory_id}/purge", dependencies=[Depends(require_csrf)])
async def purge_memory(
    memory_id: str,
    user_id: Annotated[str, Depends(get_principal)],
    store: Annotated[MemoryStore, Depends(get_memory_store)],
):
    await store.purge(user_id, memory_id)
    return {"purged": True, "id": memory_id}


@router.get("/export", dependencies=[Depends(require_csrf)])
async def export_memory(
    user_id: Annotated[str, Depends(get_principal)],
    store: Annotated[MemoryStore, Depends(get_memory_store)],
):
    payload = {
        "items": [item.model_dump(mode="json") for item in await store.list_items(user_id)],
    }
    return JSONResponse(
        payload,
        headers={"Content-Disposition": 'attachment; filename="tripflow-memory.json"'},
    )


@router.get("/candidates", dependencies=[Depends(require_csrf)])
async def memory_candidates(
    user_id: Annotated[str, Depends(get_principal)],
    store: Annotated[MemoryStore, Depends(get_memory_store)],
):
    return {
        "candidates": [
            candidate.model_dump(mode="json")
            for candidate in await store.candidates(user_id)
        ],
    }


@router.get("/suppressions", dependencies=[Depends(require_csrf)])
async def list_suppressions(
    user_id: Annotated[str, Depends(get_principal)],
    store: Annotated[MemoryStore, Depends(get_memory_store)],
):
    return {"suppressions": await store.list_suppressions(user_id)}


@router.delete("/suppressions/{category}", dependencies=[Depends(require_csrf)])
async def unsuppress_category(
    category: str,
    user_id: Annotated[str, Depends(get_principal)],
    store: Annotated[MemoryStore, Depends(get_memory_store)],
):
    removed = await store.unsuppress_category(user_id, category)
    return {"restored": removed, "category": category}


@router.post("/candidates/confirm", dependencies=[Depends(require_csrf)])
async def confirm_candidates(
    payload: ConfirmCandidates,
    user_id: Annotated[str, Depends(get_principal)],
    store: Annotated[MemoryStore, Depends(get_memory_store)],
):
    items = await store.confirm_candidates(user_id, payload.candidate_ids)
    return {"items": [item.model_dump(mode="json") for item in items]}
