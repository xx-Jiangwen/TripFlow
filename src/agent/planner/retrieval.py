"""宿主 planner 的并行检索分支：景点与小红书攻略快照。"""

from __future__ import annotations

import asyncio
import inspect
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from src.models import (
    KnowledgeChunk,
    ParsedConstraint,
    TaskOutcome,
    TaskReport,
)
from src.providers import select_provider

from . import config

ATTRACTION_BRANCH = "search_attractions"
GUIDE_BRANCH = "rag"


@dataclass
class RetrievalBundle:
    attractions: list[dict[str, Any]] = field(default_factory=list)
    knowledge: list[KnowledgeChunk] = field(default_factory=list)
    reports: list[TaskReport] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _default_guide_search(city: str, topic: str | None = None, *, top_k: int = 5):
    from src.knowledge.search import search_guides

    return search_guides(city, topic=topic, top_k=top_k)


def _attraction_rows(value: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for row in value or []:
        if isinstance(row, dict):
            rows.append(dict(row))
        elif hasattr(row, "model_dump"):
            rows.append(row.model_dump())
        else:
            rows.append({
                key: getattr(row, key)
                for key in ("name", "rating", "duration_min", "category", "lat", "lng", "cost")
                if hasattr(row, key)
            })
    return rows


def _guide_chunks(value: Any) -> list[KnowledgeChunk]:
    """兼容快照结果、纯行列表以及测试替身返回的 KnowledgeChunk。"""

    rows = value
    if hasattr(value, "rows"):
        rows = value.rows
    elif isinstance(value, dict):
        rows = value.get("rows") or value.get("hits") or []

    chunks: list[KnowledgeChunk] = []
    for row in rows or []:
        if isinstance(row, KnowledgeChunk):
            chunks.append(row)
            continue
        if hasattr(row, "model_dump"):
            row = row.model_dump()
        if not isinstance(row, dict):
            content = getattr(row, "body", None) or getattr(row, "snippet", None) or ""
            src = getattr(row, "url", None) or getattr(row, "title", None) or ""
            chunks.append(KnowledgeChunk(content=str(content), src=str(src)))
            continue
        content = str(row.get("content") or row.get("body") or row.get("snippet") or "")
        src = str(row.get("url") or row.get("src") or row.get("title") or "")
        metadata = row.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {
                key: row[key]
                for key in ("title", "author", "likes", "favorites", "tags", "published", "doc_id")
                if key in row
            }
        chunks.append(KnowledgeChunk(content=content, src=src, metadata=metadata))
    return [chunk for chunk in chunks if chunk.content or chunk.src]


class PlannerRetriever:
    """执行可注入、可分别重试的两条检索分支。"""

    def __init__(
        self,
        *,
        provider_factory: Callable[[], Any] | Any | None = None,
        guide_search: Callable[..., Any] | None = None,
    ):
        self.provider_factory = provider_factory or select_provider
        self.guide_search = guide_search or _default_guide_search

    def _provider(self) -> Any:
        factory = self.provider_factory
        return factory() if callable(factory) else factory

    async def _call(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        if inspect.iscoroutinefunction(func):
            return await func(*args, **kwargs)
        result = await asyncio.to_thread(func, *args, **kwargs)
        if inspect.isawaitable(result):
            return await result
        return result

    async def _attractions(
        self, parsed: ParsedConstraint, baseline: float,
    ) -> tuple[list[dict[str, Any]], TaskReport, str | None]:
        started = time.perf_counter()
        try:
            provider = self._provider()
            value = await asyncio.wait_for(
                self._call(provider.search_attractions, parsed.dest, parsed.interests),
                timeout=config.RETRIEVAL_TIMEOUT_S,
            )
            rows = _attraction_rows(value)
            status = TaskOutcome.OK if rows else TaskOutcome.EMPTY
            report = TaskReport(
                name=ATTRACTION_BRANCH,
                status=status,
                n_results=len(rows),
                started_at=round(started - baseline, 4),
                ended_at=round(time.perf_counter() - baseline, 4),
                elapsed_s=round(time.perf_counter() - started, 4),
            )
            return rows, report, None
        except asyncio.TimeoutError:
            msg = f"{ATTRACTION_BRANCH} 超时(>{config.RETRIEVAL_TIMEOUT_S}s)"
            report = TaskReport(
                name=ATTRACTION_BRANCH,
                status=TaskOutcome.TIMEOUT,
                error=msg,
                reason=msg,
                started_at=round(started - baseline, 4),
                ended_at=round(time.perf_counter() - baseline, 4),
                elapsed_s=round(time.perf_counter() - started, 4),
            )
            return [], report, msg
        except Exception as exc:  # noqa: BLE001 - one data source must not fail planning
            msg = f"{ATTRACTION_BRANCH} 失败: {type(exc).__name__}: {exc}"
            report = TaskReport(
                name=ATTRACTION_BRANCH,
                status=TaskOutcome.ERROR,
                error=msg,
                reason=msg,
                started_at=round(started - baseline, 4),
                ended_at=round(time.perf_counter() - baseline, 4),
                elapsed_s=round(time.perf_counter() - started, 4),
            )
            return [], report, msg

    async def _guides(
        self, parsed: ParsedConstraint, baseline: float,
    ) -> tuple[list[KnowledgeChunk], TaskReport, str | None]:
        started = time.perf_counter()
        try:
            value = await asyncio.wait_for(
                self._call(self.guide_search, parsed.dest, topic=None, top_k=5),
                timeout=config.RETRIEVAL_TIMEOUT_S,
            )
            chunks = _guide_chunks(value)[:5]
            status = TaskOutcome.OK if chunks else TaskOutcome.EMPTY
            report = TaskReport(
                name=GUIDE_BRANCH,
                status=status,
                n_results=len(chunks),
                started_at=round(started - baseline, 4),
                ended_at=round(time.perf_counter() - baseline, 4),
                elapsed_s=round(time.perf_counter() - started, 4),
            )
            return chunks, report, None
        except asyncio.TimeoutError:
            msg = f"{GUIDE_BRANCH} 超时(>{config.RETRIEVAL_TIMEOUT_S}s)"
            report = TaskReport(
                name=GUIDE_BRANCH,
                status=TaskOutcome.TIMEOUT,
                error=msg,
                reason=msg,
                started_at=round(started - baseline, 4),
                ended_at=round(time.perf_counter() - baseline, 4),
                elapsed_s=round(time.perf_counter() - started, 4),
            )
            return [], report, msg
        except Exception as exc:  # noqa: BLE001 - guide coverage is optional
            msg = f"{GUIDE_BRANCH} 失败: {type(exc).__name__}: {exc}"
            report = TaskReport(
                name=GUIDE_BRANCH,
                status=TaskOutcome.ERROR,
                error=msg,
                reason=msg,
                started_at=round(started - baseline, 4),
                ended_at=round(time.perf_counter() - baseline, 4),
                elapsed_s=round(time.perf_counter() - started, 4),
            )
            return [], report, msg

    async def retrieve(
        self,
        parsed: ParsedConstraint,
        *,
        baseline: float,
        only: set[str] | None = None,
    ) -> RetrievalBundle:
        """并行执行所需分支；``only`` 用于只重试 timeout/error 的分支。"""

        names = set(only) if only is not None else {ATTRACTION_BRANCH, GUIDE_BRANCH}
        tasks: dict[str, asyncio.Task] = {}
        if ATTRACTION_BRANCH in names:
            tasks[ATTRACTION_BRANCH] = asyncio.create_task(
                self._attractions(parsed, baseline),
            )
        if GUIDE_BRANCH in names:
            tasks[GUIDE_BRANCH] = asyncio.create_task(self._guides(parsed, baseline))

        values = await asyncio.gather(*tasks.values())
        by_name = dict(zip(tasks, values, strict=True))
        bundle = RetrievalBundle()
        if ATTRACTION_BRANCH in by_name:
            rows, report, error = by_name[ATTRACTION_BRANCH]
            bundle.attractions = rows
            bundle.reports.append(report)
            if error:
                bundle.errors.append(error)
        if GUIDE_BRANCH in by_name:
            chunks, report, error = by_name[GUIDE_BRANCH]
            bundle.knowledge = chunks
            bundle.reports.append(report)
            if error:
                bundle.errors.append(error)
        return bundle

