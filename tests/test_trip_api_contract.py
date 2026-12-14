"""`/api/trips` 的 HTTP 层契约：**所有错误必须同一个形状**。

不需要 MySQL：这里只验错误信封与路由本身，数据面已在
``test_trip_service.py`` 用真实库覆盖。池没建起来时 router 明确返回 503，
这恰好让本文件的用例不依赖数据库——而"依赖不可用时也给出正确信封"
本身就是该验的契约之一。

## 为什么单独立一条契约用例

技术稿 §5.4 规定错误响应是::

    {"error": {"code": "...", "message": "...", "details": {}}}

而 FastAPI 对 Pydantic 校验失败**默认返回另一套形状** ``{"detail": [...]}``。
于是同一个接口会吐出两种错误结构：客户端写完一种解析分支，上线后才撞上
另一种（典型现场是把数组当字符串渲染，界面显示 "[object Object]"）。
两套形状共存时，"哪种错误走哪条分支"取决于用户输入的第几位不合法，测试也
很难穷举——所以这里把"形状唯一"本身作为断言对象。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.asyncio

TRIPS = "/api/trips"


@pytest.fixture
def client():
    """TestClient。

    **不要假设它手里没有连接池**：``with TestClient(app)`` 会跑 lifespan，
    于是真的连上 MySQL 并建池（本机通常连得上）。早期版本这里写过
    ``app.state.trip_pool = None`` 想制造"无池"状态，但 lifespan 启动时又把它
    建了回来，那条用例于是拿到 200 而不是 503——**它测的是"MySQL 连不上"，
    而本机 MySQL 是通的**，所以它永远测不到自己声称要测的东西。

    "无池"分支改为直接构造该状态来测（见 test_service_unavailable_*）。
    """
    from src.api import app
    from src.trips.router import get_service

    previous = app.dependency_overrides.get(get_service)
    app.dependency_overrides[get_service] = lambda: object()
    try:
        with TestClient(app, raise_server_exceptions=False,
                        headers={"X-User-Id": "contract-test-user"}) as c:
            yield c
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_service, None)
        else:
            app.dependency_overrides[get_service] = previous


def _assert_error_envelope(body: dict, code: str | None = None) -> dict:
    """断言是统一错误信封，返回其中的 error 对象。"""
    assert "detail" not in body, (
        f"返回了 FastAPI 默认的 {{'detail': ...}} 形状，前端要为此写第二个"
        f"解析分支: {body}"
    )
    assert "error" in body, f"缺少错误信封: {body}"
    err = body["error"]
    assert set(err) >= {"code", "message", "details"}, f"信封字段不全: {err}"
    assert isinstance(err["code"], str) and err["code"], f"code 非空字符串: {err}"
    assert isinstance(err["message"], str) and err["message"], f"message 非空: {err}"
    assert isinstance(err["details"], dict), f"details 必须是对象: {err}"
    if code is not None:
        assert err["code"] == code, f"应为 {code}，实得 {err['code']}"
    return err


async def test_schema_validation_error_uses_the_same_envelope(client):
    """Pydantic 校验失败也走统一信封，code=validation_error。

    这里用空白 title：它同时是"长度合法"和"内容非法"（长度 2 的字符串），
    走的是 field_validator 而不是 Field(min_length=...)，即最容易漏的一种。
    """
    r = client.post(TRIPS, json={"title": "  "})
    assert r.status_code == 422, r.text
    err = _assert_error_envelope(r.json(), "validation_error")
    # 指出是哪个字段坏了：只说"格式不对"会让前端无从提示用户。
    assert err["details"]["problems"], "details.problems 应列出具体字段"
    assert err["details"]["problems"][0]["field"] == "title"


async def test_enum_violation_uses_the_same_envelope(client):
    """枚举值不合法（item_type）同样是统一信封。"""
    r = client.post(
        f"{TRIPS}/t1/days/d1/items", json={"title": "x", "item_type": "bogus"}
    )
    assert r.status_code == 422, r.text
    err = _assert_error_envelope(r.json(), "validation_error")
    assert err["details"]["problems"][0]["field"] == "item_type"


async def test_bad_date_format_uses_the_same_envelope(client):
    """日期解析失败也不能漏成默认形状。"""
    r = client.post(TRIPS, json={"title": "x", "start_date": "not-a-date"})
    assert r.status_code == 422, r.text
    _assert_error_envelope(r.json(), "validation_error")


async def test_service_unavailable_when_pool_missing():
    """MySQL 没连上时是 503 + 统一信封，而不是 500 或默认形状。

    503 而不是 500：池建不起来是**依赖暂时不可用**，换个时间重试可能就好，
    与"代码写错了"该有不同的处置方式（前者可重试，后者重试无用）。

    直接调依赖函数而不发请求：真实请求会经过 lifespan，而 lifespan 在本机
    连得上 MySQL 时会**把池建回来**，于是永远走不到这条分支。
    """
    from starlette.requests import Request

    from src.api import app
    from src.trips.router import get_service

    saved = getattr(app.state, "trip_pool", None)
    app.state.trip_pool = None
    try:
        request = Request({"type": "http", "app": app, "headers": []})
        with pytest.raises(Exception) as ei:
            get_service(request)
        exc = ei.value
        assert getattr(exc, "http_status", None) == 503, exc
        assert getattr(exc, "code", None) == "service_unavailable", exc
    finally:
        app.state.trip_pool = saved


async def test_unknown_route_does_not_leak_internals(client):
    """路径本身不存在时仍不能把堆栈或 SQL 漏出去。"""
    r = client.get(f"{TRIPS}/t1/days/d1/items")   # 这条路由不存在（缺 trip_id 语义）
    assert r.status_code in (404, 405, 422), r.text
    body = r.json()
    text = str(body)
    for leak in ("SELECT", "Traceback", "aiomysql", "pymysql"):
        assert leak not in text, f"错误响应泄漏了内部细节: {body}"


async def test_list_trips_exposes_origin(client):
    from datetime import datetime

    from src.api import app
    from src.trips.router import get_service

    class ListService:
        async def list_trips(self, _user_id):
            now = datetime(2026, 12, 14)
            return [{
                "trip_id": "draft-1", "user_id": "contract-test-user",
                "title": "东京草稿", "destinations": ["东京"],
                "start_date": None, "end_date": None, "notes": None,
                "origin": "topic", "version": 1,
                "created_at": now, "updated_at": now,
            }]

    previous = app.dependency_overrides.get(get_service)
    app.dependency_overrides[get_service] = lambda: ListService()
    try:
        response = client.get(TRIPS)
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_service, None)
        else:
            app.dependency_overrides[get_service] = previous

    assert response.status_code == 200, response.text
    assert response.json()[0]["origin"] == "topic"
