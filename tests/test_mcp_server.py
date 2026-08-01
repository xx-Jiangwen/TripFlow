# tests/test_mcp_server.py
from src.mcp_server import MockMCPServer


def test_search_flights():
    mcp = MockMCPServer()
    flights = mcp.search_flights("上海", "东京")
    assert len(flights) >= 2
    assert flights[0].airline
    assert flights[0].price_cny > 0


def test_search_hotels():
    mcp = MockMCPServer()
    hotels = mcp.search_hotels("东京")
    assert len(hotels) >= 2
    assert hotels[0].name
    assert hotels[0].price_cny_per_night > 0


def test_search_hotels_with_max_price():
    mcp = MockMCPServer()
    hotels = mcp.search_hotels("东京", max_price=300)
    assert all(h.price_cny_per_night <= 300 for h in hotels)


def test_search_attractions():
    mcp = MockMCPServer()
    attractions = mcp.search_attractions("东京")
    assert len(attractions) >= 3
    assert attractions[0].lat is not None
    assert attractions[0].lng is not None