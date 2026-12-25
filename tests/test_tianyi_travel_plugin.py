from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from src.api import app
from src.auth.deps import get_principal
from src.plugin_host import router as plugin_router
from src.plugin_host.manifest import ToolSpec, load_manifest
from src.plugin_host.outcome import ToolStatus, normalize
from src.plugin_host.registry import PluginRegistry
from src.plugin_host.runtime import PluginHost, close_remote_sessions


PLUGIN_ROOT = Path(__file__).resolve().parents[1] / "plugins" / "builtin" / "tianyi-travel"


def test_tianyi_travel_manifest_and_offline_tool_contracts():
    manifest = load_manifest(PLUGIN_ROOT, builtin=True)

    assert manifest.name == "tianyi-travel"
    assert manifest.display_name == "天翼出行"
    assert manifest.data_class == "real"
    assert manifest.mounts == ("transport",)
    assert manifest.auth_headers["tianyi-travel"]["X-API-Key"] == {
        "field": "API_KEY",
    }
    assert manifest.token_fields["API_KEY"]["type"] == "password"
    assert set(manifest.tools) == {
        "check_flight",
        "check_train",
        "check_hotel",
        "check_flight_info",
        "check_online_reviews",
        "rag_retrieve",
        "search_web",
        "check_weather",
    }
    assert manifest.tool_spec("check_flight").input_schema["required"] == [
        "ori_cityname",
        "des_cityname",
        "date",
    ]
    assert manifest.tool_spec("check_weather").input_schema["required"] == [
        "city",
        "date",
    ]


@pytest.mark.asyncio
async def test_registry_projects_declared_tianyi_tool_schema():
    registry = await PluginRegistry([PLUGIN_ROOT.parent], builtin=True).load()
    flight = registry.entries["tianyi_travel__check_flight"]

    assert flight.plugin == "tianyi-travel"
    assert flight.server == "tianyi-travel"
    assert set(flight.input_schema["properties"]) >= {
        "ori_cityname",
        "des_cityname",
        "date",
    }
    assert flight.input_schema["required"] == [
        "ori_cityname",
        "des_cityname",
        "date",
    ]
    assert "tianyi-travel" not in registry.load_errors


def test_tianyi_result_without_detail_url_tells_model_not_to_claim_links():
    result = SimpleNamespace(
        content=[],
        structured_content={
            "code": 200,
            "data": {
                "tripList": [{
                    "flightItineraryList": [{
                        "flightSegments": [],
                        "minPrice": 520,
                    }],
                }],
            },
        },
    )

    outcome = normalize(
        result,
        plugin="tianyi-travel",
        tool="check_flight",
        display_name="天翼出行 · 查机票",
        spec=ToolSpec(renderer="markdown", summary="text"),
        demo=False,
        artifact_id="a_test",
    )

    assert outcome.status is ToolStatus.OK
    assert "未提供 http(s) detailUrl" in outcome.content
    assert "不要声称可以点击卡片查看详情或预订" in outcome.content


class _LiveAuth:
    def __init__(self, key: str):
        self.key = key

    async def is_enabled(self, _user_id: str, _plugin: str) -> bool:
        return True

    async def get_credentials(self, _user_id: str, _plugin: str) -> dict[str, str]:
        return {"API_KEY": self.key}


class _HeaderMiddleware:
    def __init__(self, inner, *, expected_key: str | set[str], requests: list[dict[str, str]]):
        self.inner = inner
        self.expected_key = expected_key
        self.requests = requests

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = {key.decode().lower(): value.decode() for key, value in scope["headers"]}
            self.requests.append({"x-api-key": headers.get("x-api-key", "")})
            expected = (
                self.expected_key
                if isinstance(self.expected_key, str)
                else set(self.expected_key)
            )
            if headers.get("x-api-key") not in expected:
                body = b"unauthorized"
                await send({
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"text/plain"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                })
                await send({"type": "http.response.body", "body": body})
                return
        await self.inner(scope, receive, send)


@pytest.mark.asyncio
async def test_tianyi_tool_calls_survive_as_visual_artifacts_from_fake_server(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("TRIPFLOW_SSRF_ALLOW_LOOPBACK", "1")
    requests: list[dict[str, str]] = []
    server = MCPServer("fake-tianyi")

    @server.tool()
    async def check_flight(ori_cityname: str, des_cityname: str, date: str):
        return {
            "code": 200,
            "data": {
                "ai_flightDate": date,
                "carrierInfos": [{"carrierCode": "MU", "carrierShortName": "东方航空"}],
                "tripList": [{
                    "flightItineraryList": [{
                        "minPrice": 680,
                        "detailUrl": "https://example.test/flight",
                        "flightSegments": [{
                            "duration": 135,
                            "flightList": [{
                                "carrierCode": "MU",
                                "flightNo": "521",
                                "takeoffTime": f"{date} 08:15",
                                "arriveTime": f"{date} 10:30",
                                "depAirportName": "虹桥",
                                "depTerminal": "T1",
                                "arrAirportName": "羽田",
                                "arrTerminal": "T3",
                            }],
                        }],
                        "priceList": [{
                            "cabinName": "经济舱",
                            "totalSalePrice": 680,
                        }],
                    }],
                }],
            },
        }

    @server.tool()
    async def check_hotel(cityname: str, datein: str):
        return {
            "code": 200,
            "data": {
                "hotelList": [{
                    "hotelName": "东京湾测试酒店",
                    "shortHotelName": "测试酒店",
                    "busiZoneName": "东京湾",
                    "score": 4.8,
                    "star": 4,
                    "memberLowestRoomPrice": 720,
                    "detailUrl": "https://example.test/hotel",
                    "coverImage": "https://example.test/hotel.jpg",
                    "tagList": ["含早餐", "近地铁"],
                }],
            },
        }

    inner = server.streamable_http_app(
        streamable_http_path="/mcp",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    app = _HeaderMiddleware(
        inner,
        expected_key="offline-fake-key",
        requests=requests,
    )
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error")
    uv = uvicorn.Server(config)
    task = asyncio.create_task(uv.serve())
    for _ in range(200):
        if uv.started:
            break
        await asyncio.sleep(0.01)
    assert uv.started
    port = uv.servers[0].sockets[0].getsockname()[1]
    try:
        package = tmp_path / "tianyi-travel"
        shutil.copytree(PLUGIN_ROOT, package)
        mcp_path = package / "mcp.json"
        mcp = json.loads(mcp_path.read_text(encoding="utf-8"))
        mcp["mcpServers"]["tianyi-travel"]["url"] = f"http://127.0.0.1:{port}/mcp"
        mcp_path.write_text(json.dumps(mcp), encoding="utf-8")

        registry = await PluginRegistry([tmp_path], builtin=True).load()
        host = PluginHost(registry, auth_store=_LiveAuth("offline-fake-key"))
        flight = await host.call(
            "tianyi_travel__check_flight",
            {"ori_cityname": "上海", "des_cityname": "东京", "date": "2026-12-19"},
            mount="transport",
            user_id="offline-user",
            refresh=True,
        )
        hotel = await host.call(
            "tianyi_travel__check_hotel",
            {"cityname": "东京", "datein": "2026-12-19"},
            mount="transport",
            user_id="offline-user",
            refresh=True,
        )

        assert flight.status is ToolStatus.OK
        assert hotel.status is ToolStatus.OK
        assert flight.artifact.provenance["plugin"] == "tianyi-travel"
        assert hotel.artifact.provenance["plugin"] == "tianyi-travel"
        flight_row = (
            flight.artifact.data["data"]["tripList"][0]["flightItineraryList"][0]
        )
        hotel_row = hotel.artifact.data["data"]["hotelList"][0]
        assert flight_row["detailUrl"] == "https://example.test/flight"
        assert flight_row["priceList"][0]["totalSalePrice"] == 680
        assert hotel_row["detailUrl"] == "https://example.test/hotel"
        assert hotel_row["memberLowestRoomPrice"] == 720
        assert requests and all(
            request["x-api-key"] == "offline-fake-key" for request in requests
        )
    finally:
        await close_remote_sessions()
        uv.should_exit = True
        await asyncio.wait_for(task, 5)


class _CandidateAuth:
    def __init__(self, saved: dict[str, str]):
        self.saved = dict(saved)
        self.writes: list[dict[str, str]] = []

    async def get_credentials(self, _user_id: str, _plugin: str) -> dict[str, str]:
        return dict(self.saved)

    async def save_credentials(
        self,
        _user_id: str,
        _plugin: str,
        credentials: dict[str, str],
    ) -> None:
        self.writes.append(dict(credentials))
        self.saved = dict(credentials)


@pytest.mark.asyncio
async def test_plugin_connection_test_uses_candidate_without_persisting_and_masks_auth(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("TRIPFLOW_SSRF_ALLOW_LOOPBACK", "1")
    requests: list[dict[str, str]] = []
    server = MCPServer("fake-connection-test")

    @server.tool()
    async def check_hotel(cityname: str, datein: str):
        return {"city": cityname, "date": datein}

    inner = server.streamable_http_app(
        streamable_http_path="/mcp",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    app_with_auth = _HeaderMiddleware(
        inner,
        expected_key={"saved-valid", "candidate-valid"},
        requests=requests,
    )
    config = uvicorn.Config(app_with_auth, host="127.0.0.1", port=0, log_level="error")
    uv = uvicorn.Server(config)
    task = asyncio.create_task(uv.serve())
    for _ in range(200):
        if uv.started:
            break
        await asyncio.sleep(0.01)
    assert uv.started
    port = uv.servers[0].sockets[0].getsockname()[1]
    try:
        package = tmp_path / "tianyi-travel"
        shutil.copytree(PLUGIN_ROOT, package)
        mcp_path = package / "mcp.json"
        mcp = json.loads(mcp_path.read_text(encoding="utf-8"))
        mcp["mcpServers"]["tianyi-travel"]["url"] = f"http://127.0.0.1:{port}/mcp"
        mcp_path.write_text(json.dumps(mcp), encoding="utf-8")
        registry = await PluginRegistry([tmp_path], builtin=True).load()
        auth = _CandidateAuth({"API_KEY": "saved-valid"})

        async def registry_for_user(_user_id: str, **_kwargs):
            return registry

        monkeypatch.setattr(
            plugin_router,
            "get_user_package",
            lambda *_: SimpleNamespace(version="1.0.0"),
        )
        monkeypatch.setattr(plugin_router, "record_tool_contract", lambda *_: None)
        monkeypatch.setattr(plugin_router, "get_registry_for_user", registry_for_user)
        previous_overrides = dict(app.dependency_overrides)
        app.dependency_overrides[get_principal] = lambda: "offline-user"
        app.dependency_overrides[plugin_router.get_auth_store] = lambda: auth
        app.dependency_overrides[plugin_router.get_plugin_registry] = lambda: registry
        headers = {"X-Requested-With": "XMLHttpRequest"}
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
            ) as client:
                for endpoint, custom in (
                    ("/api/plugins/tianyi-travel/test", False),
                    ("/api/plugins/custom/tianyi-travel/test", True),
                ):
                    saved = await client.post(endpoint, headers=headers)
                    assert saved.status_code == 200, saved.text
                    assert saved.json()["ok"] is True

                    candidate = await client.post(
                        endpoint,
                        headers=headers,
                        json={"credentials": {
                            "API_KEY": "candidate-valid",
                            "NOT_IN_MANIFEST": "ignored",
                        }},
                    )
                    assert candidate.status_code == 200, candidate.text
                    body = candidate.json()
                    assert body["ok"] is True
                    assert body["id"] == "tianyi-travel"
                    assert [tool["name"] for tool in body["tools"]] == ["check_hotel"]
                    if custom:
                        assert body["version"] == "1.0.0"

                    wrong = await client.post(
                        endpoint,
                        headers=headers,
                        json={"credentials": {"API_KEY": "123"}},
                    )
                    assert wrong.status_code == 502
                    assert wrong.json()["error"]["message"] == (
                        "插件连接失败：API Key 无效或未授权"
                    )
                    assert "unauthorized" not in wrong.text
                    assert "123" not in wrong.text

                    missing = await client.post(
                        endpoint,
                        headers=headers,
                        json={"credentials": {"NOT_IN_MANIFEST": "ignored"}},
                    )
                    assert missing.status_code == 400
                    assert missing.json()["error"]["message"] == "缺少必填授权字段"

            assert auth.writes == []
            assert auth.saved == {"API_KEY": "saved-valid"}
            assert {"x-api-key": "candidate-valid"} in requests
            assert {"x-api-key": "123"} in requests
        finally:
            app.dependency_overrides.clear()
            app.dependency_overrides.update(previous_overrides)
    finally:
        await close_remote_sessions()
        uv.should_exit = True
        await asyncio.wait_for(task, 5)


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.getenv("TIANYI_TRAVEL_LIVE") != "1" or not os.getenv("TIANYI_API_KEY"),
    reason="set TIANYI_TRAVEL_LIVE=1 and TIANYI_API_KEY for the live integration test",
)
async def test_tianyi_travel_live_weather_through_plugin_host():
    registry = await PluginRegistry([PLUGIN_ROOT.parent], builtin=True).load()
    host = PluginHost(registry, auth_store=_LiveAuth(os.environ["TIANYI_API_KEY"]))

    outcome = await host.call(
        "tianyi_travel__check_weather",
        {"city": "上海", "date": "2026-12-10"},
        mount="transport",
        user_id="live-test",
        refresh=True,
    )

    assert outcome.status is ToolStatus.OK, outcome.content
    assert outcome.artifact is not None
    assert outcome.artifact.provenance["plugin"] == "tianyi-travel"
    assert "上海" in str(outcome.artifact.data)
    assert os.environ["TIANYI_API_KEY"] not in outcome.content
