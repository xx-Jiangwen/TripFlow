"""Dataset resolution and pure Xiaohongshu guide retrieval."""

from __future__ import annotations

import csv

import pytest

import src.api as api
import src.knowledge.paths as knowledge_paths
import src.knowledge.search as knowledge_search
from src.knowledge.paths import xhs_available, xhs_dir
from src.knowledge.search import search_guides


def _body(extra: str = "") -> str:
    return extra + "这里记录路线、交通、住宿、餐饮和避坑信息。" * 8


def _row(
    city: str,
    note_id: str,
    title: str,
    *,
    author: str,
    body: str,
    likes: int,
    tags: str = "",
) -> dict[str, str]:
    return {
        "省份": city,
        "城市": city,
        "标题": title,
        "作者": author,
        "点赞": str(likes),
        "收藏": str(likes + 1),
        "评论": "3",
        "发布时间": "2026-10-01",
        "话题标签": tags,
        "正文全文": body,
        "字数": str(len(body)),
        "配图数": "2",
        "原文链接": f"https://www.xiaohongshu.com/explore/{note_id}",
        "配图目录": "",
    }


@pytest.fixture
def guide_dataset(tmp_path, monkeypatch):
    fields = list(_row("北京", "a", "t", author="a", body=_body(), likes=1))
    rows = [
        _row("北京", "title", "HOTPOT 标题命中", author="标题作者",
             body=_body(), likes=10),
        _row("北京", "tag", "北京散步", author="标签作者",
             body=_body(), likes=900, tags="#HOTPOT #胡同"),
        _row("北京", "body", "北京慢慢走", author="正文作者",
             body=_body("HOTPOT "), likes=5000),
        _row("北京", "general", "北京通用路线", author="通用作者",
             body=_body(), likes=700),
        _row("北京", "thin", "HOTPOT 太短", author="薄笔记",
             body="太短", likes=99999),
        _row("上海", "shanghai", "上海路线", author="上海作者",
             body=_body(), likes=20),
    ]
    with (tmp_path / "posts.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

    original_resolve = knowledge_search.resolve_dest

    def resolve_fixture_city(value):
        normalized = (value or "").strip()
        if normalized in {"北京", "北京市"}:
            return "北京"
        if normalized in {"上海", "上海市"}:
            return "上海"
        return original_resolve(value)

    monkeypatch.setattr(knowledge_search, "resolve_dest", resolve_fixture_city)
    return tmp_path


def test_xhs_dir_env_beats_config(monkeypatch, tmp_path):
    configured = tmp_path / "from-config"
    override = tmp_path / "from-env"
    config = tmp_path / "config.yaml"
    config.write_text(
        f"knowledge:\n  xhs_dir: {configured}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(knowledge_paths, "CONFIG_PATH", config)
    monkeypatch.setenv("TRIPFLOW_XHS_DIR", str(override))

    assert xhs_dir() == override.resolve()


def test_relative_config_path_is_anchored_at_repo_root(monkeypatch, tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "knowledge:\n  xhs_dir: fixture/snapshot\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("TRIPFLOW_XHS_DIR", raising=False)
    monkeypatch.setattr(knowledge_paths, "CONFIG_PATH", config)
    monkeypatch.chdir(tmp_path)

    assert xhs_dir() == (knowledge_paths.REPO_ROOT / "fixture/snapshot").resolve()


def test_default_dataset_path_follows_resolver(monkeypatch, tmp_path):
    snapshot = tmp_path / "snapshot"
    monkeypatch.setenv("TRIPFLOW_XHS_DIR", str(snapshot))
    from src.knowledge.xhs_parser import default_dataset_path

    assert default_dataset_path() == snapshot.resolve()


@pytest.mark.asyncio
async def test_lifespan_rejects_missing_snapshot_and_accepts_explicit_flag(
    monkeypatch, tmp_path,
):
    missing = tmp_path / "missing"
    monkeypatch.setenv("TRIPFLOW_XHS_DIR", str(missing))
    monkeypatch.delenv("TRIPFLOW_ALLOW_MISSING_XHS", raising=False)

    with pytest.raises(RuntimeError) as info:
        async with api._lifespan(api.app):
            pass
    message = str(info.value)
    assert str(missing.resolve()) in message
    assert "TRIPFLOW_XHS_DIR" in message
    assert "TRIPFLOW_ALLOW_MISSING_XHS=1" in message

    calls: list[str] = []

    async def startup_workspace():
        calls.append("workspace-start")

    async def startup_search():
        calls.append("search-start")

    async def shutdown_search():
        calls.append("search-stop")

    async def shutdown_workspace():
        calls.append("workspace-stop")

    monkeypatch.setenv("TRIPFLOW_ALLOW_MISSING_XHS", "1")
    monkeypatch.setattr(api, "_startup_trip_workspace", startup_workspace)
    monkeypatch.setattr(api, "_startup_search", startup_search)
    monkeypatch.setattr(api, "_shutdown_search", shutdown_search)
    monkeypatch.setattr(api, "_shutdown_trip_workspace", shutdown_workspace)
    async with api._lifespan(api.app):
        calls.append("serving")
    assert calls == [
        "workspace-start",
        "search-start",
        "serving",
        "search-stop",
        "workspace-stop",
    ]


def test_city_filter_normalization_and_thin_note_exclusion(guide_dataset):
    result = search_guides("北京市", dataset_dir=guide_dataset, top_k=10)

    assert result.city == "北京"
    assert {row["doc_id"] for row in result.rows} == {
        "xhs:北京:title",
        "xhs:北京:tag",
        "xhs:北京:body",
        "xhs:北京:general",
    }
    assert "xhs:北京:thin" not in {row["doc_id"] for row in result.rows}


def test_unsupported_city_returns_empty(guide_dataset):
    result = search_guides("火星", dataset_dir=guide_dataset)

    assert result.city is None
    assert result.hits == []
    assert result.rows == []
    assert result.markdown == ""


def test_topic_ranking_prioritizes_title_then_tags_then_body(guide_dataset):
    result = search_guides("北京", "HOTPOT", dataset_dir=guide_dataset, top_k=10)

    assert result.topic_matched is True
    assert [row["author"] for row in result.rows] == ["标题作者", "标签作者", "正文作者"]
    assert "北京通用路线" not in result.markdown
    assert len(result.markdown) <= 2000
    assert result.markdown.startswith(
        "## 北京 · 攻略笔记 3 篇"
        "（按主题「HOTPOT」筛选，小红书采集快照 2026-11-01）"
    )


def test_unmatched_topic_returns_all_city_notes_in_like_order(guide_dataset):
    result = search_guides("北京", "没有这个词", dataset_dir=guide_dataset, top_k=10)

    assert result.topic_matched is False
    assert [row["author"] for row in result.rows] == [
        "正文作者",
        "标签作者",
        "通用作者",
        "标题作者",
    ]
    assert "北京通用路线" in result.markdown
    assert len(result.markdown) <= 2000
    assert result.markdown.startswith(
        "## 北京 · 攻略笔记 4 篇"
        "（未命中主题「没有这个词」，以下为该城市全部笔记；"
        "小红书采集快照 2026-11-01）"
    )


def test_no_topic_has_none_match_and_like_order(guide_dataset):
    result = search_guides("北京", dataset_dir=guide_dataset, top_k=10)

    assert result.topic_matched is None
    assert [row["author"] for row in result.rows] == [
        "正文作者",
        "标签作者",
        "通用作者",
        "标题作者",
    ]
    assert "北京通用路线" in result.markdown
    assert result.markdown.startswith(
        "## 北京 · 攻略笔记 4 篇（小红书采集快照 2026-11-01）"
    )


@pytest.mark.parametrize(("top_k", "expected"), [(0, 1), (-8, 1), (99, 4)])
def test_top_k_is_clamped(guide_dataset, top_k, expected):
    result = search_guides("北京", dataset_dir=guide_dataset, top_k=top_k)

    assert len(result.hits) == expected


def test_digest_fits_host_budget_and_keeps_sources(guide_dataset):
    result = search_guides("北京", dataset_dir=guide_dataset, top_k=10)

    assert len(result.markdown) <= 2000
    for row in result.rows:
        assert row["title"] in result.markdown
        assert row["author"] in result.markdown
        assert row["url"] in result.markdown
        assert len(row["snippet"]) <= min(250, len(row["body"]))
    assert set(result.rows[0]) == {
        "title", "author", "likes", "favorites", "tags", "snippet", "body",
        "url", "published", "doc_id",
    }


def test_missing_snapshot_raises_instead_of_returning_empty(tmp_path):
    with pytest.raises(FileNotFoundError, match="posts.csv"):
        search_guides("北京", dataset_dir=tmp_path / "missing")


@pytest.mark.skipif(
    not xhs_available(),
    reason="XHS snapshot unavailable (set TRIPFLOW_XHS_DIR)",
)
def test_real_snapshot_chengdu_has_five_traceable_notes():
    result = search_guides("成都", dataset_dir=xhs_dir(), top_k=10)

    assert result.city == "成都"
    assert len(result.hits) == 5
    assert all(row["author"] and row["url"].startswith("https://") for row in result.rows)
