from scripts.scraper.cli import cli_parse

def test_cli_parse_city():
    args = cli_parse(["--city", "成都,杭州"])
    assert args.cities == ["成都", "杭州"]

def test_cli_parse_default_city():
    args = cli_parse([])
    assert "成都" in args.cities

def test_cli_parse_headless_flag():
    assert cli_parse(["--headless"]).headless is True
    assert cli_parse([]).headless is False  # 默认有头