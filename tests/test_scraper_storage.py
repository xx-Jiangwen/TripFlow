import json
from pathlib import Path
from scripts.scraper.storage import Storage
from scripts.scraper import config

def test_collect_writes_json_and_index(tmp_path):
    # 覆盖输出根目录
    config.OUTPUT_ROOT = tmp_path
    storage = Storage()
    note = {
        "note_id": "abc123",
        "url": "https://www.xiaohongshu.com/explore/abc123",
        "title": "成都三日游",
        "author": "旅行者",
        "content": "第一天去宽窄巷子...",
        "tags": ["成都", "旅游"],
        "images": [],
        "stats": {"likes": 10, "collections": 2, "comments": 1},
        "collected_at": "2026-08-11T20:00:00+08:00",
        "city": "成都",
        "source": "xiaohongshu",
    }
    is_new = storage.collect(note)
    assert is_new is True
    # 文件已写入
    city_dir = tmp_path / "成都"
    files = [f for f in city_dir.glob("*.json") if f.name != "meta_index.json"]
    assert len(files) == 1
    saved = json.loads(files[0].read_text(encoding="utf-8"))
    assert saved["note_id"] == "abc123"
    # 索引已更新
    index = json.loads((city_dir / "meta_index.json").read_text(encoding="utf-8"))
    assert "abc123" in index

def test_collect_dedup_on_note_id(tmp_path):
    config.OUTPUT_ROOT = tmp_path
    storage = Storage()
    note = {"note_id": "abc123", "title": "t", "content": "c", "city": "成都", "url": "u", "author": "a", "tags": [], "images": [], "stats": {}, "collected_at": "", "source": "xiaohongshu"}
    storage.collect(note)
    is_new = storage.collect(note)  # 同 note_id
    assert is_new is False
    note_files = [f for f in (tmp_path / "成都").glob("*.json") if f.name != "meta_index.json"]
    assert len(note_files) == 1

def test_mark_and_is_city_scraped(tmp_path):
    config.OUTPUT_ROOT = tmp_path
    storage = Storage()
    assert storage.is_city_scraped("成都") is False
    storage.mark_city_scraped("成都")
    assert storage.is_city_scraped("成都") is True
