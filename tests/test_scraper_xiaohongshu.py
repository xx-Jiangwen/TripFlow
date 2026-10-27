from scripts.scraper.sources.xiaohongshu import search_url

def test_search_url():
    url = search_url("成都")
    assert "成都" in url
    assert "search_result" in url
    assert "keyword" in url
