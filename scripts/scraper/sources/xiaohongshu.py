"""小红书采集器：Playwright 抓取搜索页与笔记详情页"""
from datetime import datetime
import time

from playwright.sync_api import TimeoutError as PlaywrightTimeout

from scripts.scraper import config
from scripts.scraper.browser import new_page, random_delay
from scripts.scraper.extractor import CST, extract_note_id, is_login_wall
from scripts.scraper.sources.base import BaseSource, ScrapeAborted


def search_url(city: str) -> str:
    """构造搜索 URL"""
    kw = f"{city}旅游攻略"
    return f"https://www.xiaohongshu.com/search_result?keyword={kw}"


def _collect_note_urls(page, max_notes: int) -> list[str]:
    """从当前搜索页滚动收集笔记 URL（去重）"""
    urls = []
    seen = set()
    for _ in range(5):  # 最多滚动 5 次
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        time.sleep(random_delay())
        # 收集页面中所有 /explore/ 链接
        hrefs = page.eval_on_selector_all(
            "a[href*='/explore/']",
            "els => els.map(e => e.href)",
        )
        for href in hrefs:
            nid = extract_note_id(href)
            if nid and nid not in seen:
                seen.add(nid)
                urls.append(href)
            if len(urls) >= max_notes:
                return urls
    return urls


def _extract_note_from_page(page, url, city) -> dict | None:
    """从已加载的详情页提取笔记内容"""
    nid = extract_note_id(url)
    if not nid:
        return None

    # 尝试从 __INITIAL_STATE__ 提取（部分页面可用）
    state = page.evaluate("() => window.__INITIAL_STATE__ || null")
    note = None
    if state:
        try:
            note = _note_from_initial_state(state, nid)
        except (KeyError, TypeError, AttributeError):
            note = None

    if note is None:
        note = _note_from_dom(page, url, city)

    if not note:
        return None

    # 统一输出 spec 约定的笔记结构（note_id/url/title/author/content/tags/images/stats/collected_at/city/source）
    return {
        "note_id": nid,
        "url": url,
        "title": note.get("title", ""),
        "author": note.get("author", ""),
        "content": note.get("content", ""),
        "tags": note.get("tags", []),
        "images": note.get("images", []),
        "stats": note.get("stats", {"likes": 0, "collections": 0, "comments": 0}),
        "collected_at": datetime.now(CST).isoformat(timespec="seconds"),
        "city": city,
        "source": "xiaohongshu",
    }


def _extract_tags(tag_list):
    tags = []
    for t in tag_list or []:
        if isinstance(t, str):
            tags.append(t)
        elif isinstance(t, dict) and t.get("name"):
            tags.append(t["name"])
    return tags


def _note_from_initial_state(state, nid):
    """从 __INITIAL_STATE__.note 中提取（对 None / 非 dict 中间值做防御）"""
    # 端到端结构：state["note"]["noteDetailMap"][nid]["note"]
    note = state.get("note") if isinstance(state, dict) else {}
    note_map = note.get("noteDetailMap", {}) if isinstance(note, dict) else {}
    if not isinstance(note_map, dict) or nid not in note_map:
        raise KeyError(nid)
    entry = note_map[nid]
    raw = entry.get("note", {}) if isinstance(entry, dict) else {}
    if not isinstance(raw, dict):
        raw = {}
    user = raw.get("user", {})
    if not isinstance(user, dict):
        user = {}
    interact = raw.get("interactInfo", {})
    if not isinstance(interact, dict):
        interact = {}
    tag_list = raw.get("tagList", [])
    if not isinstance(tag_list, list):
        tag_list = []
    return {
        "title": raw.get("title", ""),
        "author": user.get("nickname", ""),
        "content": raw.get("desc", ""),
        "tags": _extract_tags(tag_list),
        "stats": {
            "likes": interact.get("likedCount", 0),
            "collections": interact.get("collectedCount", 0),
            "comments": interact.get("commentCount", 0),
        },
    }


def _note_from_dom(page, url, city):
    """从 DOM 提取：标题、正文、标签"""
    try:
        title = page.locator("h1").first.inner_text(timeout=5000).strip()
    except PlaywrightTimeout:
        title = ""
    # 正文较大，取页面主体文本
    try:
        body = page.locator("body").inner_text(timeout=5000)
    except PlaywrightTimeout:
        body = ""
    # 简化：正文 = body 文本中标题之后的部分（启发式）
    content = body.replace(title, "", 1).strip() if title else body.strip()
    return {
        "title": title,
        "author": "",
        "content": content,
        "tags": [],
        "stats": {"likes": 0, "collections": 0, "comments": 0},
    }


class XiaohongshuSource(BaseSource):
    """小红书采集源"""

    name = "xiaohongshu"

    def scrape_city(self, city: str, context) -> list[dict]:
        """采集一个城市的笔记。返回新采集的笔记列表。"""
        page = new_page(context)
        collected = []
        try:
            page.goto(search_url(city), timeout=30000)
            # 等待首帧加载，给客户端/服务端二次重定向（登录墙、风控错误页）留出时间
            page.wait_for_load_state("domcontentloaded", timeout=15000)
            time.sleep(random_delay())

            # 登录墙/风控墙检测：重定向到 website-login/error、含 login/passport/signin 的 URL 均视为被拦截
            if is_login_wall(page.url):
                raise ScrapeAborted(f"{city}: 被重定向到登录页/风控页 ({page.url[:120]})")

            urls = _collect_note_urls(page, config.MAX_NOTES_PER_CITY)
            if not urls:
                # 搜索页未找到笔记：可能是已加载成功但无结果，也可能是风控返回空壳页
                print(f"[{city}] 搜索页未找到笔记，可能被风控（URL: {page.url[:120]}）")
                return collected

            for url in urls:
                detail = new_page(context)
                try:
                    detail.goto(url, timeout=30000)
                    # XHS 详情页有持久 websocket/analytics 连接，networkidle 永不 settle；
                    # 改用 domcontentloaded + 软等待笔记内容就绪信号。
                    detail.wait_for_load_state("domcontentloaded", timeout=15000)
                    try:
                        detail.wait_for_function(
                            "() => window.__INITIAL_STATE__ !== undefined"
                            " || document.querySelector('#detail-desc') !== null",
                            timeout=8000,
                        )
                    except PlaywrightTimeout:
                        pass  # 软信号：超时仍继续尝试 DOM 提取
                    time.sleep(random_delay())
                    note = _extract_note_from_page(detail, url, city)
                    if note and self.storage.collect(note):
                        collected.append(note)
                        print(f"  ✓ 保存: {note['title'][:30]}")
                except PlaywrightTimeout:
                    print(f"  ✗ 超时: {url}")
                finally:
                    detail.close()
        finally:
            page.close()
        return collected
