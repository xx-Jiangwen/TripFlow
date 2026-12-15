"""Pure, source-attributed search over the Xiaohongshu snapshot."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from src.destinations import resolve_dest
from src.knowledge.paths import xhs_dir
from src.knowledge.xhs_parser import (
    SNAPSHOT_DATE,
    KnowledgeDoc,
    load_xhs_docs,
)

DIGEST_LIMIT = 2000
SNIPPET_MAX_CHARS = 250

_PARSE_CACHE: dict[tuple[str, int, int], list[KnowledgeDoc]] = {}


@dataclass(frozen=True)
class GuideSearchResult:
    city: str | None
    hits: list[KnowledgeDoc]
    topic_matched: bool | None
    snapshot_date: str
    markdown: str
    rows: list[dict]


def _cached_docs(dataset_dir: Path) -> list[KnowledgeDoc]:
    posts = dataset_dir / "posts.csv"
    try:
        stat = posts.stat()
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"XHS 采集快照不存在: {posts}") from exc
    key = (str(posts.resolve()), stat.st_size, stat.st_mtime_ns)
    cached = _PARSE_CACHE.get(key)
    if cached is not None:
        return cached
    docs = load_xhs_docs(dataset_dir)
    _PARSE_CACHE.clear()
    _PARSE_CACHE[key] = docs
    return docs


def _count(text: str, needle: str) -> int:
    return text.casefold().count(needle.casefold()) if needle else 0


def _topic_score(doc: KnowledgeDoc, topic: str) -> int:
    # The title is the strongest signal, followed by explicit tags and body text.
    title_hits = _count(doc.title, topic)
    tag_hits = sum(_count(tag, topic) for tag in doc.tags)
    return title_hits * 3 + tag_hits * 2 + _count(doc.body, topic)


def _plain_snippet(body: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", body or "").strip()
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit == 1:
        return "…"
    return text[: limit - 1] + "…"


def _build_digest(
    city: str,
    hits: list[KnowledgeDoc],
    snapshot_date: str,
    topic: str | None,
    topic_matched: bool | None,
) -> tuple[str, list[dict]]:
    if topic and topic_matched:
        context = f"按主题「{topic}」筛选，小红书采集快照 {snapshot_date}"
    elif topic and topic_matched is False:
        context = (
            f"未命中主题「{topic}」，以下为该城市全部笔记；"
            f"小红书采集快照 {snapshot_date}"
        )
    else:
        context = f"小红书采集快照 {snapshot_date}"
    header = f"## {city} · 攻略笔记 {len(hits)} 篇（{context}）"
    prefixes = [
        f"### {doc.title.strip() or doc.note_id}\n@{doc.author.strip() or '未知作者'} · 赞 {doc.likes}\n"
        for doc in hits
    ]
    suffixes = [f"\n[原文]({doc.url})" for doc in hits]
    desired = [_plain_snippet(doc.body, SNIPPET_MAX_CHARS) for doc in hits]
    separators = max(0, len(hits) - 1) * 2
    fixed = len(header) + 2 + separators + sum(
        len(prefix) + len(suffix)
        for prefix, suffix in zip(prefixes, suffixes, strict=True)
    )
    available = max(0, DIGEST_LIMIT - fixed)
    budgets = [0] * len(hits)
    if sum(map(len, desired)) <= available:
        budgets = list(map(len, desired))
    else:
        active = {i for i, snippet in enumerate(desired) if snippet}
        while available and active:
            progressed = False
            for i in sorted(active):
                if budgets[i] >= len(desired[i]):
                    active.discard(i)
                    continue
                budgets[i] += 1
                available -= 1
                progressed = True
                if not available:
                    break
            if not progressed:
                break

    blocks: list[str] = []
    rows: list[dict] = []
    for doc, prefix, suffix, snippet_limit in zip(
        hits, prefixes, suffixes, budgets, strict=True,
    ):
        snippet = _plain_snippet(doc.body, snippet_limit)
        blocks.append(prefix + snippet + suffix)
        rows.append({
            "title": doc.title,
            "author": doc.author,
            "likes": doc.likes,
            "favorites": doc.favorites,
            "tags": list(doc.tags),
            "snippet": snippet,
            "body": doc.body,
            "url": doc.url,
            "published": doc.publish_time,
            "doc_id": doc.doc_id,
        })
    markdown = header + "\n\n" + "\n\n".join(blocks) if blocks else header
    return markdown, rows


def search_guides(
    city: str,
    topic: str | None = None,
    *,
    top_k: int = 5,
    dataset_dir: str | Path | None = None,
) -> GuideSearchResult:
    """Search usable advice notes for a supported city.

    A configured-but-missing snapshot always raises ``FileNotFoundError`` so a
    deployment problem cannot be mistaken for a city with no guide notes.
    """
    base = Path(dataset_dir).expanduser().resolve() if dataset_dir else xhs_dir()
    docs = _cached_docs(base)
    try:
        limit = max(1, min(10, int(top_k)))
    except (TypeError, ValueError):
        limit = 5

    resolved = resolve_dest(city)
    if resolved is None:
        return GuideSearchResult(
            city=None,
            hits=[],
            topic_matched=None,
            snapshot_date=SNAPSHOT_DATE,
            markdown="",
            rows=[],
        )

    candidates = [
        doc for doc in docs
        if doc.city == resolved and doc.is_usable_advice
    ]
    normalized_topic = (topic or "").strip()
    if not normalized_topic:
        ordered = sorted(candidates, key=lambda doc: (-doc.likes, doc.doc_id))
        topic_matched = None
    else:
        scored = [(_topic_score(doc, normalized_topic), doc) for doc in candidates]
        any_match = any(score > 0 for score, _ in scored)
        ranked = sorted(
            scored,
            key=lambda pair: (-pair[0], -pair[1].likes, pair[1].doc_id),
        )
        if any_match:
            ranked = [pair for pair in ranked if pair[0] > 0]
        ordered = [doc for _, doc in ranked]
        topic_matched = True if any_match else False

    hits = ordered[:limit]
    if not hits:
        return GuideSearchResult(
            city=resolved,
            hits=[],
            topic_matched=topic_matched,
            snapshot_date=SNAPSHOT_DATE,
            markdown="",
            rows=[],
        )

    snapshot_date = hits[0].snapshot_date or SNAPSHOT_DATE
    markdown, rows = _build_digest(
        resolved,
        hits,
        snapshot_date,
        normalized_topic or None,
        topic_matched,
    )
    return GuideSearchResult(
        city=resolved,
        hits=hits,
        topic_matched=topic_matched,
        snapshot_date=snapshot_date,
        markdown=markdown,
        rows=rows,
    )
