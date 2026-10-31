"""页面内容提取：纯函数，便于测试"""
import re
from datetime import datetime, timezone, timedelta

CST = timezone(timedelta(hours=8))


def extract_note_id(url: str) -> str | None:
    """从笔记 URL 提取 note_id"""
    m = re.search(r"/explore/([A-Za-z0-9_]+)", url)
    return m.group(1) if m else None


# 登录墙/风控墙 URL 特征：登录页、护照页、网站错误页、风控错误码
_LEGAL_WALL_KEYWORDS = ("login", "passport", "signin", "website-login", "error_code")


def is_login_wall(url: str) -> bool:
    """判断 URL 是否被重定向到登录页或风控错误页"""
    lowered = url.lower()
    return any(k in lowered for k in _LEGAL_WALL_KEYWORDS)


def parse_stats(text: str) -> int:
    """解析 '1.2万' / '999+' 等格式为数字"""
    if not text:
        return 0
    text = text.strip().replace("+", "")
    m = re.match(r"([\d.]+)\s*(万)?", text)
    if not m:
        return 0
    num = float(m.group(1))
    if m.group(2):  # 万
        num *= 10000
    return int(num)


def build_note(note_id, url, title, author, content, tags, stats, city) -> dict:
    """组装标准笔记结构"""
    return {
        "note_id": note_id,
        "url": url,
        "title": title,
        "author": author,
        "content": content,
        "tags": tags,
        "images": [],
        "stats": stats,
        "collected_at": datetime.now(CST).isoformat(timespec="seconds"),
        "city": city,
        "source": "xiaohongshu",
    }