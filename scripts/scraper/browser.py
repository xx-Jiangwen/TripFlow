"""Playwright 浏览器管理"""
import os
import random
import shutil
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

# Linux 侧常见系统浏览器可执行文件（WSL2 中无法直接借用 Windows 侧 msedge/chrome，
# 跨边界远程调试管道会失败，故只探测 Linux 侧）
# 元素既可是可执行文件名（走 shutil.which），也可是绝对路径。
SYSTEM_BROWSERS = [
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "microsoft-edge",
    os.path.expanduser("~/Downloads/chrome-linux/chrome"),
]


def find_system_browser() -> str | None:
    """返回存在的系统浏览器可执行文件路径，找不到返回 None"""
    for name in SYSTEM_BROWSERS:
        if os.path.isabs(name):
            if os.path.exists(name):
                return name
            continue
        path = shutil.which(name)
        if path:
            return path
    return None


def install_browser():
    """安装 Chromium（首次运行用）"""
    subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=True)
    print("Chromium 安装完成")


def random_delay(rng: random.Random | None = None) -> float:
    """返回 [MIN_DELAY, MAX_DELAY] 内的随机延迟秒数"""
    rng = rng or random
    return rng.uniform(config.MIN_DELAY, config.MAX_DELAY)


def launch_browser(headless: bool = True, executable_path: str | None = None):
    """启动浏览器，返回 (playwright, browser, context)。

    - 若提供 executable_path 或检测到 Linux 系统浏览器，则用它（避免下载 Chromium）；
    - 否则回落到 Playwright 自带 Chromium。
    """
    p = sync_playwright().start()
    launch_kwargs = {"headless": headless}
    exe = executable_path or find_system_browser()
    if exe:
        launch_kwargs["executable_path"] = exe
    # WSL2 / 容器环境通常需要 --no-sandbox，否则 Chromium 会因沙箱不可用而退出
    launch_kwargs["args"] = ["--no-sandbox"]
    browser = p.chromium.launch(**launch_kwargs)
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