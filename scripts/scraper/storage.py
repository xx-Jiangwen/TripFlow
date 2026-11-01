"""笔记存储：JSON 写入、去重、索引维护"""
import json
import re
from pathlib import Path
from datetime import datetime, timezone, timedelta

from scripts.scraper import config

CST = timezone(timedelta(hours=8))


def _sanitize_filename(name: str, max_len: int = 40) -> str:
    """清理文件名中的非法字符"""
    name = re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("_")
    return name[:max_len] or "note"


class Storage:
    """负责把单篇笔记写入文件系统，并维护去重索引"""

    def __init__(self, root: Path | None = None):
        self.root = root or config.OUTPUT_ROOT
        self.root.mkdir(parents=True, exist_ok=True)

    def _city_dir(self, city: str) -> Path:
        d = self.root / city
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _load_index(self, city: str) -> dict:
        idx_path = self._city_dir(city) / "meta_index.json"
        if idx_path.exists():
            return json.loads(idx_path.read_text(encoding="utf-8"))
        return {}

    def _save_index(self, city: str, index: dict):
        idx_path = self._city_dir(city) / "meta_index.json"
        idx_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")

    def collect(self, note: dict) -> bool:
        """保存一篇笔记。若 note_id 已存在返回 False，否则写入文件并更新索引。"""
        city = note["city"]
        note_id = note["note_id"]
        index = self._load_index(city)
        if note_id in index:
            return False

        date = datetime.now(CST).strftime("%Y-%m-%d")
        fname = f"{date}_{_sanitize_filename(note['title'])}_{note_id}.json"
        path = self._city_dir(city) / fname
        path.write_text(json.dumps(note, ensure_ascii=False, indent=2), encoding="utf-8")

        index[note_id] = path.name
        self._save_index(city, index)
        return True

    def mark_city_scraped(self, city: str):
        """在全局索引中标记城市已采集"""
        global_idx = self.root / "index.json"
        data = json.loads(global_idx.read_text(encoding="utf-8")) if global_idx.exists() else {}
        data[city] = datetime.now(CST).isoformat()
        global_idx.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def is_city_scraped(self, city: str) -> bool:
        global_idx = self.root / "index.json"
        if not global_idx.exists():
            return False
        data = json.loads(global_idx.read_text(encoding="utf-8"))
        return city in data