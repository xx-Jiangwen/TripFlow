from scripts.scraper.extractor import (
    extract_note_id,
    is_login_wall,
    build_note,
    parse_stats,
)

def test_extract_note_id_from_url():
    assert extract_note_id("https://www.xiaohongshu.com/explore/abc123xyz") == "abc123xyz"
    assert extract_note_id("https://www.xiaohongshu.com/explore/note_456") == "note_456"

def test_extract_note_id_no_match():
    assert extract_note_id("https://example.com/foo") is None

def test_is_login_wall():
    assert is_login_wall("https://www.xiaohongshu.com/login") is True
    assert is_login_wall("https://www.xiaohongshu.com/passport/web/register") is True
    assert is_login_wall("https://www.xiaohongshu.com/explore/abc") is False


def test_is_login_wall_risk_control_forms():
    """风控错误页与老登录等价：website-login + error_code 均应识别"""
    assert is_login_wall("https://www.xiaohongshu.com/website-login/error?redirectPath=...&error_code=300012") is True
    assert is_login_wall("https://www.xiaohongshu.com/search_result?keyword=%E6%88%90%E9%83%BD&type=51") is False

def test_build_note_structure():
    note = build_note("abc", "https://xhs.cn/abc", "标题", "作者", "正文", ["tag"], {"likes": 1}, "成都")
    assert note["note_id"] == "abc"
    assert note["city"] == "成都"
    assert note["source"] == "xiaohongshu"
    assert note["collected_at"]  # 非空

def test_parse_stats():
    assert parse_stats("1.2万") == 12000
    assert parse_stats("3456") == 3456
    assert parse_stats("999+") == 999
    assert parse_stats("") == 0
