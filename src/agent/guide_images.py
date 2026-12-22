"""Deterministic local Xiaohongshu image attachment for itineraries.

Reads the read-only snapshot under `xhs_dir()` (or an injected root) and
attaches at most two images per poi/meal item without calling any LLM or
network service. Missing snapshots or cities simply produce no images.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from src.knowledge.paths import xhs_dir
from src.knowledge.xhs_parser import extract_note_id, load_xhs_docs
from src.models import Itinerary, PlanImage

IMAGE_SUFFIXES = {".webp", ".jpg", ".jpeg", ".png"}
MAX_IMAGES_PER_ITEM = 2
MAX_IMAGES_PER_CITY = 16
XHS_IMAGE_ENDPOINT = "/api/knowledge/xhs-image"
_HTTP_URL = re.compile(r"^https?://", re.IGNORECASE)
_MD_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


@dataclass(frozen=True)
class GuideAsset:
    path: str
    city: str
    note_id: str
    title: str = ""
    author: str = ""
    url: str = ""
    likes: int = 0
    body: str = ""

    @property
    def source(self) -> str:
        if self.title:
            label = f"小红书《{self.title}》"
            if self.author:
                label += f"（{self.author}）"
            return label
        return f"小红书/{self.city}"


@dataclass(frozen=True)
class _NoteMeta:
    title: str = ""
    author: str = ""
    url: str = ""
    likes: int = 0
    body: str = ""


def _normalize_city(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    city = value.strip()
    if city.endswith("市"):
        city = city[:-1].strip()
    return city


def _safe_url(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    return text if _HTTP_URL.match(text) else ""


def _find_city_dir(root: Path, city: str) -> Path | None:
    target = city.casefold()
    try:
        entries = sorted(root.iterdir(), key=lambda item: item.name)
    except OSError:
        return None
    for entry in entries:
        if not entry.is_dir():
            continue
        if _normalize_city(entry.name).casefold() == target and (entry / "images").is_dir():
            return entry
        try:
            children = sorted(entry.iterdir(), key=lambda item: item.name)
        except OSError:
            continue
        for child in children:
            if (
                child.is_dir()
                and _normalize_city(child.name).casefold() == target
                and (child / "images").is_dir()
            ):
                return child
    return None


def _metadata_from_city_md(city_dir: Path, city: str) -> dict[str, _NoteMeta]:
    md = city_dir / f"{city_dir.name}.md"
    if not md.is_file():
        candidates = sorted(city_dir.glob("*.md"))
        md = candidates[0] if candidates else md
    if not md.is_file():
        return {}
    try:
        lines = md.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    out: dict[str, _NoteMeta] = {}
    for line in lines:
        if not line.strip().startswith("|"):
            continue
        match = _MD_LINK.search(line)
        if match is None:
            continue
        title, url = match.group(1).strip(), match.group(2).strip()
        note_id = extract_note_id(url)
        if not note_id:
            continue
        parts = [part.strip() for part in line.strip().strip("|").split("|")]
        author = parts[2] if len(parts) > 2 else ""
        likes = 0
        if len(parts) > 3:
            try:
                likes = int(parts[3])
            except ValueError:
                likes = 0
        out[note_id] = _NoteMeta(
            title=title,
            author=author,
            url=_safe_url(url),
            likes=likes,
        )
    return out


def _load_metadata(root: Path, city_dir: Path, city: str) -> dict[str, _NoteMeta]:
    out: dict[str, _NoteMeta] = {}
    if (root / "posts.csv").is_file():
        try:
            for doc in load_xhs_docs(root):
                if _normalize_city(doc.city).casefold() != city.casefold():
                    continue
                out[doc.note_id] = _NoteMeta(
                    title=doc.title.strip(),
                    author=doc.author.strip(),
                    url=_safe_url(doc.url),
                    likes=int(doc.likes or 0),
                    body=doc.body,
                )
        except (OSError, ValueError):
            pass
    if not out:
        out = _metadata_from_city_md(city_dir, city)
    return out


def city_image_pool(
    city: str,
    *,
    root: Path | None = None,
    limit: int = 12,
) -> list[GuideAsset]:
    """Return deterministic image assets for a city, newest/least-liked last."""
    normalized = _normalize_city(city)
    if not normalized or limit <= 0:
        return []
    base = Path(root) if root is not None else xhs_dir()
    if not base.is_dir():
        return []
    city_dir = _find_city_dir(base, normalized)
    if city_dir is None:
        return []
    images_dir = city_dir / "images"
    metadata = _load_metadata(base, city_dir, normalized)
    notes: list[tuple[int, str, list[Path]]] = []
    try:
        note_dirs = sorted(
            (entry for entry in images_dir.iterdir() if entry.is_dir()),
            key=lambda item: item.name,
        )
    except OSError:
        return []
    for note_dir in note_dirs:
        try:
            files = sorted(
                (
                    path for path in note_dir.iterdir()
                    if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
                ),
                key=lambda item: item.name,
            )
        except OSError:
            continue
        if not files:
            continue
        meta = metadata.get(note_dir.name)
        likes = meta.likes if meta is not None else 0
        notes.append((likes, note_dir.name, files))
    notes.sort(key=lambda item: (-item[0], item[1]))
    assets: list[GuideAsset] = []
    for _, note_id, files in notes:
        meta = metadata.get(note_id)
        for path in files:
            if len(assets) >= limit:
                return assets
            try:
                rel = path.relative_to(base).as_posix()
            except ValueError:
                continue
            assets.append(GuideAsset(
                path=rel,
                city=normalized,
                note_id=note_id,
                title=meta.title if meta is not None else "",
                author=meta.author if meta is not None else "",
                url=meta.url if meta is not None else "",
                likes=meta.likes if meta is not None else 0,
                body=meta.body if meta is not None else "",
            ))
    return assets


class XhsImageError(Exception):
    def __init__(self, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


_MEDIA_TYPES = {
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}


def resolve_xhs_image_path(
    rel_path: str,
    *,
    root: Path | None = None,
) -> tuple[Path, str]:
    """Validate a relative snapshot image path without leaving the dataset."""
    if not isinstance(rel_path, str):
        raise XhsImageError("图片路径必须是相对路径", status=400)
    raw = rel_path.strip()
    if not raw or "\x00" in raw or "\\" in raw:
        raise XhsImageError("图片路径不合法", status=400)
    candidate_path = Path(raw)
    if candidate_path.is_absolute() or raw.startswith(("/", "\\")):
        raise XhsImageError("图片路径必须是相对路径", status=400)
    if candidate_path.suffix.lower() not in _MEDIA_TYPES:
        raise XhsImageError("不支持的图片格式", status=400)
    base = (Path(root) if root is not None else xhs_dir()).resolve()
    try:
        resolved = (base / candidate_path).resolve()
    except OSError:
        raise XhsImageError("图片路径不合法", status=400) from None
    try:
        resolved.relative_to(base)
    except ValueError:
        raise XhsImageError("图片路径越界", status=403) from None
    if resolved.suffix.lower() not in _MEDIA_TYPES:
        raise XhsImageError("不支持的图片格式", status=400)
    if not resolved.is_file():
        raise XhsImageError("图片不存在", status=404)
    return resolved, _MEDIA_TYPES[resolved.suffix.lower()]


def image_url_for(path: str) -> str:
    return f"{XHS_IMAGE_ENDPOINT}?path={quote(path, safe='')}"


def _matches_item(asset: GuideAsset, name: str) -> bool:
    key = name.strip().casefold()
    if len(key) < 2:
        return False
    haystack = f"{asset.title}\n{asset.body}".casefold()
    return key in haystack


def enrich_itinerary_guides(
    itinerary: Itinerary,
    *,
    city_fallback: str | None = None,
    root: Path | None = None,
) -> Itinerary:
    """Attach local snapshot images to poi/meal items; never mutates input."""
    result = itinerary.model_copy(deep=True)
    fallback = _normalize_city(city_fallback)
    pools: dict[str, list[GuideAsset]] = {}
    used: dict[str, set[str]] = {}
    assigned: dict[str, int] = {}
    for day in result.days:
        day_city = _normalize_city(day.city)
        city = day_city or fallback
        if not city:
            continue
        if city not in pools:
            pools[city] = city_image_pool(city, root=root, limit=MAX_IMAGES_PER_CITY * 4)
        pool = pools[city]
        if not pool:
            continue
        used_city = used.setdefault(city, set())
        count = assigned.get(city, 0)
        for item in day.items:
            if item.type not in {"poi", "meal"}:
                continue
            if item.images:
                continue
            if count >= MAX_IMAGES_PER_CITY:
                continue
            name = (item.name or "").strip()
            matched = [asset for asset in pool if _matches_item(asset, name)]
            others = [
                asset for asset in pool
                if asset not in matched and not _matches_item(asset, name)
            ]
            picked: list[GuideAsset] = []
            for asset in [*matched, *others]:
                if asset.path in used_city:
                    continue
                picked.append(asset)
                if len(picked) >= MAX_IMAGES_PER_ITEM:
                    break
            for asset in picked:
                if count >= MAX_IMAGES_PER_CITY:
                    break
                used_city.add(asset.path)
                count += 1
                title = asset.title.strip()
                alt = f"{name} · {title}" if title else f"{name} · {city}"
                item.images.append(PlanImage(
                    url=image_url_for(asset.path),
                    alt=alt,
                    source=asset.source,
                    source_url=asset.url,
                ))
        assigned[city] = count
    return result
