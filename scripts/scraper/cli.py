#!/usr/bin/env python3
"""小红书知识库采集器 CLI 逻辑

用法:
  python3 scripts/run_scraper.py --city 成都
  python3 scripts/run_scraper.py --city 成都,杭州 --headless
  python3 scripts/run_scraper.py --city 成都 --pages 5
"""
import argparse

from scripts.scraper import config
from scripts.scraper.browser import close_browser, launch_browser
from scripts.scraper.sources.base import ScrapeAborted
from scripts.scraper.sources.xiaohongshu import XiaohongshuSource
from scripts.scraper.storage import Storage


def cli_parse(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="小红书知识库采集器")
    parser.add_argument("--city", type=str, default=",".join(config.DEFAULT_CITIES),
                        help="城市列表，逗号分隔")
    parser.add_argument("--headless", action="store_true",
                        help="无头模式（更快但更易被检测，默认有头）")
    parser.add_argument("--pages", type=int, default=3,
                        help="滚动页数（默认 3）")
    parser.add_argument("--force", action="store_true",
                        help="强制重新抓取（跳过已采集标记）")
    parser.add_argument("--install", action="store_true",
                        help="安装 Chromium 浏览器")
    args = parser.parse_args(argv)
    args.cities = [c.strip() for c in args.city.split(",") if c.strip()]
    return args


def main(argv=None) -> int:
    args = cli_parse(argv)
    if args.install:
        from scripts.scraper.browser import install_browser
        install_browser()
        return 0

    storage = Storage()
    source = XiaohongshuSource(storage)

    p, browser, context = launch_browser(headless=args.headless)
    total = 0
    try:
        for city in args.cities:
            if storage.is_city_scraped(city) and not args.force:
                print(f"[{city}] 已采集过，跳过（用 --force 重新抓取）")
                continue
            print(f"\n=== 开始采集: {city} ===")
            try:
                notes = source.scrape_city(city, context)
                if notes:
                    storage.mark_city_scraped(city)
                    total += len(notes)
                    print(f"[{city}] 新增 {len(notes)} 篇")
            except ScrapeAborted as e:
                print(f"[{city}] 采集中断: {e}")
            except Exception as e:
                print(f"[{city}] 采集出错: {e}")
    finally:
        close_browser(p, browser)

    print(f"\n完成，共新增 {total} 篇笔记")
    return 0