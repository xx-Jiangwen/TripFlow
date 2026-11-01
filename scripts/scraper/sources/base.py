"""采集源基类"""
from abc import ABC, abstractmethod


class ScrapeAborted(Exception):
    """采集被中断（登录墙/验证码/频率限制）"""


class BaseSource(ABC):
    """所有采集源的抽象基类"""

    name: str = "base"

    def __init__(self, storage):
        self.storage = storage

    @abstractmethod
    def scrape_city(self, city: str, context) -> list[dict]:
        """采集一个城市，返回采集到的笔记列表"""
        raise NotImplementedError