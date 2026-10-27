import pytest
from scripts.scraper.sources.base import BaseSource, ScrapeAborted

def test_base_source_is_abstract():
    with pytest.raises(TypeError):
        BaseSource()


def test_scrape_aborted_is_exception():
    with pytest.raises(ScrapeAborted):
        raise ScrapeAborted("登录墙")