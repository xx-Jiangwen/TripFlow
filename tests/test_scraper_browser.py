# tests/test_scraper_browser.py
import random
from scripts.scraper.browser import random_delay
from scripts.scraper import config


def test_random_delay_within_range():
    rng = random.Random(42)
    for _ in range(100):
        d = random_delay(rng)
        assert config.MIN_DELAY <= d <= config.MAX_DELAY