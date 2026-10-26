"""Playwright 浏览器管理"""
import random
import subprocess
import sys

from playwright.sync_api import sync_playwright

from scripts.scraper import config

# 一组常见桌面浏览器 UA
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/118.0.0.0 Safari/537.36",
]


def install_browser():
    """安装 Chromium（首次运行用）"""
    subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=True)
    print("Chromium 安装完成")


def random_delay(rng: random.Random | None = None) -> float:
    """返回 [MIN_DELAY, MAX_DELAY] 内的随机延迟秒数"""
    rng = rng or random
    return rng.uniform(config.MIN_DELAY, config.MAX_DELAY)


def launch_browser(headless: bool = True):
    """启动浏览器，返回 (playwright, browser, context)"""
    p = sync_playwright().start()
    browser = p.chromium.launch(headless=headless)
    context = browser.new_context(
        user_agent=random.choice(USER_AGENTS),
        viewport={"width": 1440, "height": 900},
        locale="zh-CN",
    )
    return p, browser, context


def new_page(context):
    """在当前 context 打开新页面"""
    return context.new_page()


def close_browser(p, browser):
    browser.close()
    p.stop()