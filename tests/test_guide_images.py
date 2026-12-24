"""Local Xiaohongshu snapshot images: pool, enrichment, and image endpoint."""

from __future__ import annotations

import csv
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import httpx
import pytest

from src.agent import guide_images
from src.agent.guide_images import (
    XhsImageError,
    city_image_pool,
    enrich_itinerary_guides,
    image_url_for,
    resolve_xhs_image_path,
)
from src.agent.loop import AgentConfig, AgentRunner
from src.api import app
from src.agent.subagents import DELEGATE_SPECS
from src.models import DayPlan, Itinerary, PlanImage, PlanItem
from src.state.trip_state import TripState
from src.plugin_host.outcome import ToolStatus
from src.trips.router import get_principal
from tests.agent_fakes import ScriptedLLM
from tests.test_agent_host import FakeHost


def _write_city_notes(
    root: Path,
    province: str,
    city: str,
    notes: list[dict],
) -> list[list[object]]:
    rows: list[list[object]] = []
    for note in notes:
        note_id = note["note_id"]
        note_dir = root / province / city / "images" / note_id
        for filename in note.get("files", []):
            path = note_dir / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f"bytes:{note_id}:{filename}".encode())
        body = note.get("body", "")
        rows.append([
            province,
            city,
            note.get("title", ""),
            note.get("author", ""),
            note.get("likes", 0),
            note.get(
                "url",
                f"https://www.xiaohongshu.com/explore/{note_id}?xsec_token=x",
            ),
            body,
            len(note.get("files", [])),
            len(body),
            f"{province}/{city}/images/{note_id}",
        ])
    return rows


def _write_posts_csv(root: Path, rows: list[list[object]]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    with (root / "posts.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "省份", "城市", "标题", "作者", "点赞", "原文链接",
            "正文全文", "配图数", "字数", "配图目录",
        ])
        writer.writerows(rows)


def _note(note_id: str, **overrides) -> dict:
    note = {
        "note_id": note_id,
        "title": "",
        "author": "",
        "likes": 0,
        "body": "",
        "files": ["01.webp"],
    }
    note.update(overrides)
    return note


def _image_path_from_url(url: str) -> str:
    assert url.startswith("/api/knowledge/xhs-image?")
    query = parse_qs(urlparse(url).query)
    assert set(query) == {"path"}
    return unquote(query["path"][0])


def _snapshot(root: Path) -> list[tuple[str, bytes]]:
    return sorted(
        (path.relative_to(root).as_posix(), path.read_bytes())
        for path in root.rglob("*")
        if path.is_file()
    )


# ---------------------------------------------------------------------------
# city_image_pool
# ---------------------------------------------------------------------------


def test_city_image_pool_normalizes_city_orders_deterministically(tmp_path):
    root = tmp_path / "dataset"
    rows = _write_city_notes(root, "北京市", "北京", [
        _note(
            "b_high", title="故宫深度游", author="作者A", likes=20,
            body="故宫角楼与红墙", files=["02.webp", "01.webp"],
        ),
        _note(
            "a_tie", title="天坛散步", author="作者B", likes=20,
            body="天坛回音壁", files=["01.png"],
        ),
        _note(
            "c_low", title="胡同慢游", author="作者C", likes=5,
            body="南锣鼓巷", files=["01.jpg"],
        ),
    ])
    _write_posts_csv(root, rows)
    before = _snapshot(root)

    pool = city_image_pool(" 北京市 ", root=root)

    assert [asset.note_id for asset in pool] == ["a_tie", "b_high", "b_high", "c_low"]
    assert [Path(asset.path).name for asset in pool] == ["01.png", "01.webp", "02.webp", "01.jpg"]
    assert [asset.path for asset in pool] == [
        "北京市/北京/images/a_tie/01.png",
        "北京市/北京/images/b_high/01.webp",
        "北京市/北京/images/b_high/02.webp",
        "北京市/北京/images/c_low/01.jpg",
    ]
    first = pool[0]
    assert first.city == "北京"
    assert first.title == "天坛散步"
    assert first.author == "作者B"
    assert first.likes == 20
    assert first.url.startswith("https://www.xiaohongshu.com/explore/a_tie")
    assert first.source == "小红书《天坛散步》（作者B）"
    gull = image_url_for(first.path)
    assert gull.startswith("/api/knowledge/xhs-image?path=")
    assert _image_path_from_url(gull) == first.path

    limited = city_image_pool("北京", root=root, limit=2)
    assert [asset.path for asset in limited] == [
        "北京市/北京/images/a_tie/01.png",
        "北京市/北京/images/b_high/01.webp",
    ]
    assert city_image_pool("上海市", root=root) == []
    assert city_image_pool("北京", root=tmp_path / "missing") == []
    assert city_image_pool("", root=root) == []
    assert _snapshot(root) == before


def test_city_image_pool_falls_back_to_city_markdown_and_sanitizes_urls(tmp_path):
    root = tmp_path / "dataset"
    note_dir = root / "北京市" / "北京" / "images" / "mdnote"
    note_dir.mkdir(parents=True)
    (note_dir / "01.webp").write_bytes(b"md")
    (root / "北京市" / "北京" / "北京.md").write_text(
        "# 北京 · 旅游攻略笔记集\n\n"
        "| # | 标题 | 作者 | 点赞 | 收藏 | 评论 | 发布 | 图 | 字数 |\n"
        "|---|------|------|-----:|-----:|-----:|------|---:|-----:|\n"
        "| 1 | [故宫攻略](https://www.xiaohongshu.com/explore/mdnote?xsec_token=x) "
        "| 作者M | 88 | 10 | 2 | 08-01 | 1 | 50 |\n",
        encoding="utf-8",
    )
    orphan_dir = root / "北京市" / "北京" / "images" / "orphan"
    orphan_dir.mkdir(parents=True)
    (orphan_dir / "02.jpg").write_bytes(b"orphan")

    pool = city_image_pool("北京", root=root)

    assert [asset.note_id for asset in pool] == ["mdnote", "orphan"]
    assert pool[0].title == "故宫攻略"
    assert pool[0].author == "作者M"
    assert pool[0].likes == 88
    assert pool[0].url == "https://www.xiaohongshu.com/explore/mdnote?xsec_token=x"
    assert pool[0].source == "小红书《故宫攻略》（作者M）"
    assert pool[1].source == "小红书/北京"
    assert pool[1].url == ""
    assert pool[1].likes == 0

    # CSV metadata with a non-http URL keeps the note but clears source_url.
    root_csv = tmp_path / "csv-dataset"
    rows = _write_city_notes(root_csv, "北京市", "北京", [
        _note(
            "note_ftp", title="爬楼攻略", author="作者F", likes=1,
            url="ftp://www.xiaohongshu.com/explore/note_ftp",
        ),
    ])
    _write_posts_csv(root_csv, rows)
    csv_pool = city_image_pool("北京", root=root_csv)
    assert len(csv_pool) == 1
    assert csv_pool[0].title == "爬楼攻略"
    assert csv_pool[0].url == ""


# ---------------------------------------------------------------------------
# enrich_itinerary_guides
# ---------------------------------------------------------------------------


def test_enrich_itinerary_guides_matches_names_limits_and_preserves_input(tmp_path):
    root = tmp_path / "dataset"
    rows = _write_city_notes(root, "北京市", "北京", [
        _note(
            "note_a", title="故宫攻略", author="作者A", likes=50,
            body="角楼拍照", files=["01.webp", "02.webp"],
        ),
        _note(
            "note_b", title="北京美食地图", author="作者B", likes=10,
            body="烤鸭推荐", files=["01.jpg", "02.jpg"],
        ),
        _note(
            "note_c", title="胡同散步", author="作者C", likes=5,
            body="南锣鼓巷小吃", files=["01.png"],
        ),
    ])
    _write_posts_csv(root, rows)
    itinerary = Itinerary(
        title="北京两日",
        total_cost_estimate=500,
        days=[
            DayPlan(
                day_index=1,
                city="北京",
                theme="老城",
                date="2026-12-23",
                items=[
                    PlanItem(
                        type="poi", name="故宫", source="test",
                        images=[PlanImage(url="https://keep.example/a.png")],
                    ),
                    PlanItem(type="meal", name="烤鸭", source="test", description="午餐"),
                    PlanItem(type="poi", name="故宫", source="test", description="红墙"),
                    PlanItem(type="transport", name="地铁", source="test"),
                    PlanItem(type="meal", name="南锣鼓巷小吃", source="test"),
                    PlanItem(type="poi", name="景山", source="test"),
                ],
            ),
        ],
    )
    before = itinerary.model_dump()
    before_files = _snapshot(root)

    enriched = enrich_itinerary_guides(itinerary, city_fallback="上海", root=root)

    assert itinerary.model_dump() == before
    assert _snapshot(root) == before_files
    assert enriched is not itinerary
    items = enriched.days[0].items

    # Existing images are never overwritten or counted against the pool.
    assert [image.url for image in items[0].images] == ["https://keep.example/a.png"]

    roast = items[1]
    assert len(roast.images) == 2
    assert all("note_b" in _image_path_from_url(image.url) for image in roast.images)
    assert roast.images[0].alt == "烤鸭 · 北京美食地图"
    assert roast.images[0].source == "小红书《北京美食地图》（作者B）"
    assert roast.images[0].source_url.startswith("https://www.xiaohongshu.com/explore/note_b")
    assert roast.description == "午餐"

    palace = items[2]
    assert len(palace.images) == 2
    assert all("note_a" in _image_path_from_url(image.url) for image in palace.images)
    assert palace.images[0].alt == "故宫 · 故宫攻略"
    assert palace.images[0].source == "小红书《故宫攻略》（作者A）"

    assert items[3].images == []
    snack = items[4]
    assert len(snack.images) == 1
    assert "note_c" in _image_path_from_url(snack.images[0].url)
    assert items[5].images == []

    all_urls = [
        image.url
        for item in items
        for image in item.images
        if image.url.startswith("/api/knowledge/xhs-image?")
    ]
    assert len(all_urls) == len(set(all_urls)) == 5


def test_enrich_itinerary_guides_city_cap_is_16_and_pool_never_cycles(tmp_path):
    root = tmp_path / "dataset"
    notes = [
        _note(f"n{index:02d}", title=f"攻略{index}", author="作者", likes=100 - index,
              files=["01.webp", "02.webp"])
        for index in range(12)
    ]
    _write_posts_csv(root, _write_city_notes(root, "广东省", "广州", notes))
    days = [
        DayPlan(
            day_index=index + 1,
            city="广州",
            theme=f"第{index + 1}天",
            items=[PlanItem(type="poi", name=f"景点{index}", source="test")],
        )
        for index in range(12)
    ]
    itinerary = Itinerary(title="广州多日", days=days)

    enriched = enrich_itinerary_guides(itinerary, root=root)

    counts = [len(day.items[0].images) for day in enriched.days]
    assert all(count <= 2 for count in counts)
    assert sum(counts) == 16
    assert counts[:8] == [2] * 8
    assert counts[8:] == [0] * 4
    urls = [image.url for day in enriched.days for image in day.items[0].images]
    assert len(urls) == len(set(urls))

    # Pool with one image is exhausted after one item; the next item gets none.
    small_root = tmp_path / "small"
    small_rows = _write_city_notes(small_root, "北京市", "北京", [
        _note("solo", title="only", author="作者", files=["01.webp"]),
    ])
    _write_posts_csv(small_root, small_rows)
    small = Itinerary(
        title="小池",
        days=[DayPlan(day_index=1, city="北京", theme="t", items=[
            PlanItem(type="poi", name="故宫", source="test"),
            PlanItem(type="poi", name="故宫", source="test"),
        ])],
    )
    small_enriched = enrich_itinerary_guides(small, root=small_root)
    assert [len(item.images) for item in small_enriched.days[0].items] == [1, 0]


def test_enrich_itinerary_guides_uses_city_fallback_and_handles_missing_data(tmp_path):
    root = tmp_path / "dataset"
    rows = _write_city_notes(root, "北京市", "北京", [
        _note("note_a", title="故宫攻略", author="作者A", files=["01.webp"], body="故宫"),
    ])
    _write_posts_csv(root, rows)

    fallback = Itinerary(
        title="单城",
        days=[DayPlan(day_index=1, theme="t", items=[
            PlanItem(type="poi", name="故宫", source="test", description="红墙"),
        ])],
    )
    enriched = enrich_itinerary_guides(fallback, city_fallback="北京市", root=root)
    assert len(enriched.days[0].items[0].images) == 1
    assert enriched.days[0].items[0].description == "红墙"

    # Explicit day city wins over the fallback even when it has no images.
    explicit = Itinerary(
        title="上海",
        days=[DayPlan(day_index=1, city="上海", theme="t", items=[
            PlanItem(type="poi", name="外滩", source="test"),
        ])],
    )
    no_images = enrich_itinerary_guides(explicit, city_fallback="北京", root=root)
    assert no_images.days[0].items[0].images == []
    assert no_images.model_dump() == explicit.model_dump()

    # No dataset at all: return a copy, never raise or invent images.
    empty = Itinerary(
        title="无数据",
        days=[DayPlan(day_index=1, city="北京", theme="t", items=[
            PlanItem(type="poi", name="故宫", source="test"),
            PlanItem(type="meal", name="烤鸭", source="test"),
        ])],
    )
    empty_enriched = enrich_itinerary_guides(empty, root=tmp_path / "missing")
    assert empty_enriched is not empty
    assert empty_enriched.model_dump() == empty.model_dump()
    assert all(item.images == [] for item in empty.days[0].items)


# ---------------------------------------------------------------------------
# resolve_xhs_image_path
# ---------------------------------------------------------------------------


def test_resolve_xhs_image_path_accepts_whitelisted_relative_files(tmp_path):
    root = tmp_path / "dataset"
    webp = root / "北京市" / "北京" / "images" / "n1" / "01.webp"
    png = root / "北京市" / "北京" / "images" / "n1" / "02.PNG"
    jpg = root / "北京市" / "北京" / "images" / "n1" / "03.jpeg"
    for path in (webp, png, jpg):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"img")

    assert resolve_xhs_image_path(
        "北京市/北京/images/n1/01.webp", root=root,
    ) == (webp.resolve(), "image/webp")
    assert resolve_xhs_image_path(
        "北京市/北京/images/n1/02.PNG", root=root,
    ) == (png.resolve(), "image/png")
    assert resolve_xhs_image_path(
        "北京市/北京/images/n1/03.jpeg", root=root,
    ) == (jpg.resolve(), "image/jpeg")


def test_resolve_xhs_image_path_rejects_escape_bad_suffix_and_directories(tmp_path):
    root = tmp_path / "dataset"
    root.mkdir()
    secret = tmp_path / "secret.webp"
    secret.write_bytes(b"secret")
    (root / "note.txt").write_text("not image", encoding="utf-8")
    (root / "dir.webp").mkdir()
    (root / "link.webp").symlink_to(secret)
    (root / "alias.webp").symlink_to(root / "note.txt")

    with pytest.raises(XhsImageError) as err:
        resolve_xhs_image_path("../secret.webp", root=root)
    assert err.value.status == 403

    with pytest.raises(XhsImageError) as err:
        resolve_xhs_image_path("link.webp", root=root)
    assert err.value.status == 403

    for bad in (
        str(secret),
        "",
        "a\\b.webp",
        "a\x00b.webp",
        "note.txt",
        "北京市/北京/images/n1/readme",
    ):
        with pytest.raises(XhsImageError) as err:
            resolve_xhs_image_path(bad, root=root)
        assert err.value.status == 400, bad

    with pytest.raises(XhsImageError) as err:
        resolve_xhs_image_path("alias.webp", root=root)
    assert err.value.status == 400

    with pytest.raises(XhsImageError) as err:
        resolve_xhs_image_path("dir.webp", root=root)
    assert err.value.status == 404

    with pytest.raises(XhsImageError) as err:
        resolve_xhs_image_path("北京市/北京/images/missing.webp", root=root)
    assert err.value.status == 404


# ---------------------------------------------------------------------------
# GET /api/knowledge/xhs-image
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_xhs_image_endpoint_serves_authenticated_relative_image(tmp_path, monkeypatch):
    root = tmp_path / "dataset"
    webp = root / "北京市" / "北京" / "images" / "n1" / "01.webp"
    png = root / "北京市" / "北京" / "images" / "n1" / "02.png"
    for path, content in ((webp, b"RIFF-webp-bytes"), (png, b"\x89PNG-bytes")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    monkeypatch.setattr(guide_images, "xhs_dir", lambda: root)
    app.dependency_overrides.clear()
    app.dependency_overrides[get_principal] = lambda: "owner-a"
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.get(
                "/api/knowledge/xhs-image",
                params={"path": "北京市/北京/images/n1/01.webp"},
            )
            assert resp.status_code == 200
            assert resp.content == b"RIFF-webp-bytes"
            assert resp.headers["content-type"].startswith("image/webp")
            assert resp.headers["cache-control"] == "private, max-age=86400"

            png_resp = await client.get(
                "/api/knowledge/xhs-image",
                params={"path": "北京市/北京/images/n1/02.png"},
            )
            assert png_resp.status_code == 200
            assert png_resp.content == b"\x89PNG-bytes"
            assert png_resp.headers["content-type"].startswith("image/png")
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_xhs_image_endpoint_requires_login(tmp_path, monkeypatch):
    root = tmp_path / "dataset"
    image = root / "北京市" / "北京" / "images" / "n1" / "01.webp"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"img")
    monkeypatch.setattr(guide_images, "xhs_dir", lambda: root)
    monkeypatch.delenv("TRIPFLOW_ENV", raising=False)
    previous_overrides = dict(app.dependency_overrides)
    app.dependency_overrides.clear()
    previous_pool = getattr(app.state, "trip_pool", None)
    app.state.trip_pool = None
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.get(
                "/api/knowledge/xhs-image",
                params={"path": "北京市/北京/images/n1/01.webp"},
            )
        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "unauthenticated"
    finally:
        app.state.trip_pool = previous_pool
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)


@pytest.mark.asyncio
async def test_xhs_image_endpoint_maps_path_errors_to_explicit_codes(tmp_path, monkeypatch):
    root = tmp_path / "dataset"
    root.mkdir()
    outside = tmp_path / "outside.webp"
    outside.write_bytes(b"secret")
    (root / "dir.webp").mkdir()
    (root / "link.webp").symlink_to(outside)
    (root / "note.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(guide_images, "xhs_dir", lambda: root)
    app.dependency_overrides.clear()
    app.dependency_overrides[get_principal] = lambda: "owner-a"
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            async def get(path: str):
                return await client.get(
                    "/api/knowledge/xhs-image", params={"path": path},
                )

            missing = await get("北京市/北京/images/missing.webp")
            assert missing.status_code == 404
            assert missing.json()["error"]["code"] == "not_found"

            traversal = await get("../outside.webp")
            assert traversal.status_code == 403
            assert traversal.json()["error"]["code"] == "xhs_image_forbidden"

            symlink = await get("link.webp")
            assert symlink.status_code == 403
            assert symlink.json()["error"]["code"] == "xhs_image_forbidden"

            absolute = await get(str(outside))
            assert absolute.status_code == 400
            assert absolute.json()["error"]["code"] == "validation_failed"

            suffix = await get("note.txt")
            assert suffix.status_code == 400
            assert suffix.json()["error"]["code"] == "validation_failed"

            directory = await get("dir.webp")
            assert directory.status_code == 404
            assert directory.json()["error"]["code"] == "not_found"
    finally:
        app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# artifact enrichment integration
# ---------------------------------------------------------------------------


class _SingleCityPlanner:
    async def run(self, query, **kwargs):
        return TripState(
            request_id=kwargs["request_id"],
            raw_query=query,
            itinerary=Itinerary(
                title="北京行程",
                total_cost_estimate=123,
                days=[DayPlan(
                    day_index=1,
                    theme="皇城一日",
                    date="2026-12-23",
                    cost_estimate=123,
                    items=[
                        PlanItem(
                            type="poi", name="故宫", time="09:00", source="test",
                            description="红墙金瓦，适合清晨游览。",
                        ),
                        PlanItem(type="transport", name="地铁", time="08:30", source="test"),
                        PlanItem(
                            type="meal", name="烤鸭", time="12:00", source="test",
                            description="午餐吃烤鸭。",
                        ),
                    ],
                )],
            ),
        )


@pytest.mark.asyncio
async def test_single_city_itinerary_artifact_gets_guide_images_and_keeps_fields(
    tmp_path, monkeypatch,
):
    root = tmp_path / "dataset"
    rows = _write_city_notes(root, "北京市", "北京", [
        _note("note_palace", title="故宫深度游", author="作者A", likes=10,
              body="红墙金瓦", files=["01.webp", "02.webp"]),
        _note("note_duck", title="北京烤鸭地图", author="作者B", likes=5,
              body="脆皮烤鸭", files=["01.jpg", "02.jpg"]),
    ])
    _write_posts_csv(root, rows)
    monkeypatch.setattr(guide_images, "xhs_dir", lambda: root)
    runner = AgentRunner(
        ScriptedLLM([]),
        FakeHost(),
        AgentConfig(),
        orchestrator_factory=lambda: _SingleCityPlanner(),
    )
    outcome, _ = await runner._run_trip_planner(
        DELEGATE_SPECS["trip_planner"],
        {"request": "北京2天行程", "constraints": {"city": "北京", "days": 2}},
        {"user_id": "u1", "conversation_id": "c1", "today": date(2026, 12, 22)},
        "plan-bj",
    )

    assert outcome.status is ToolStatus.OK
    assert outcome.artifact is not None
    data = outcome.artifact.data
    assert outcome.artifact.title == "北京行程"
    assert data["title"] == "北京行程"
    assert data["total_cost_estimate"] == 123
    assert data["status"] == "ok"
    items = data["days"][0]["items"]
    assert items[0]["description"] == "红墙金瓦，适合清晨游览。"
    assert len(items[0]["images"]) == 2
    assert all(
        "note_palace" in _image_path_from_url(image["url"])
        for image in items[0]["images"]
    )
    assert items[0]["images"][0]["alt"] == "故宫 · 故宫深度游"
    assert items[0]["images"][0]["source"] == "小红书《故宫深度游》（作者A）"
    assert items[0]["images"][0]["source_url"].startswith(
        "https://www.xiaohongshu.com/explore/note_palace",
    )
    assert items[1]["images"] == []
    assert len(items[2]["images"]) == 2
    assert all(
        "note_duck" in _image_path_from_url(image["url"])
        for image in items[2]["images"]
    )
    assert items[2]["description"] == "午餐吃烤鸭。"


@pytest.mark.asyncio
async def test_multi_city_itinerary_artifact_gets_guide_images_and_keeps_fields(
    tmp_path, monkeypatch,
):
    from tests.test_route_itinerary import (
        FULL_CONSTRAINTS,
        SharedPlannerState,
        _context,
        _factory,
    )

    root = tmp_path / "dataset"
    all_rows: list[list[object]] = []
    for province, city in (("广东省", "广州"), ("上海市", "上海"), ("北京市", "北京")):
        notes = [
            _note(f"m{index:02d}", title=f"{city}攻略{index}", author=f"{city}作者",
                  likes=100 - index, files=["01.webp", "02.webp"])
            for index in range(5)
        ]
        all_rows.extend(_write_city_notes(root, province, city, notes))
    _write_posts_csv(root, all_rows)
    monkeypatch.setattr(guide_images, "xhs_dir", lambda: root)

    shared = SharedPlannerState()
    runner = AgentRunner(
        ScriptedLLM([]),
        FakeHost(),
        AgentConfig(),
        orchestrator_factory=_factory(shared),
    )
    outcome, nested = await runner._run_trip_planner(
        DELEGATE_SPECS["trip_planner"],
        {"request": "生成整条路线", "constraints": dict(FULL_CONSTRAINTS)},
        _context(),
        "plan-multi",
    )

    assert outcome.status is ToolStatus.OK
    artifact = outcome.artifact
    assert artifact is not None
    assert artifact.title == "广州→上海→北京 · 10 天行程"
    data = artifact.data
    assert data["title"] == "广州→上海→北京 · 10 天行程"
    assert data["total_cost_estimate"] == 1000
    assert data["status"] == "ok"
    days = data["days"]
    assert len(days) == 10
    assert [day["city"] for day in days] == ["广州"] * 3 + ["上海"] * 2 + ["北京"] * 5
    assert [day["date"] for day in days] == [
        f"2026-12-{number:02d}" for number in range(22, 32)
    ]
    for day in days:
        item = day["items"][0]
        assert len(item["images"]) == 2
        for image in item["images"]:
            path = _image_path_from_url(image["url"])
            assert (root / path).is_file()
            assert day["city"] in path
            assert image["source"].startswith("小红书《")
            assert image["source_url"].startswith("https://www.xiaohongshu.com/explore/")
            assert image["alt"]
    assert len(shared.calls) == 3
    artifacts = [data for event, data in nested if event == "artifact"]
    assert len(artifacts) == 1
    assert artifacts[0]["data"]["days"] == days
