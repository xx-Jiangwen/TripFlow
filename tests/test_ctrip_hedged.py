"""Stateless direct JSON-RPC hedging for Ctrip Wendao."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
import uvicorn

from src.agent.loop import AgentConfig, AgentRunner
from src.agent.transcript import TurnRecorder
from src.api import app
from src.llm import LLMResponse, ToolCall
from src.plugin_host.outcome import ToolStatus
from src.plugin_host.registry import PluginRegistry
from src.plugin_host.runtime import (
    PluginHost,
    close_remote_sessions,
    list_remote_tools,
    wait_for_direct_hedge_cleanup,
)
from src.trips.router import get_principal
from tests.agent_fakes import MCP_JSON, PLUGIN_JSON, ScriptedLLM, write_plugin

ZERO_WIDTH_MARKDOWN = (
    "\u200b\u180e\u00ad识别到您 2026-12-19 上海 到东京 的出行需求\n"
    "[携程链接](https://m.ctrip.com/booking?allianceid=1) ¥1200"
)


class _DirectServer:
    def __init__(self):
        self.behaviors: list[str] = []
        self.formats: list[str] = []
        self.requests: list[dict[str, Any]] = []
        self.require_auth = False
        self.expected_auth = "Bearer good-secret"
        self.cancelled_hangs = 0

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
            return
        if scope["type"] != "http":
            return
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body", False):
                break
        request = json.loads(body.decode())
        headers = {
            key.decode().lower(): value.decode()
            for key, value in scope.get("headers", [])
        }
        self.requests.append({
            "method": request.get("method"),
            "id": request.get("id"),
            "authorization": headers.get("authorization"),
            "accept": headers.get("accept"),
            "content_type": headers.get("content-type"),
        })
        if self.require_auth and headers.get("authorization") != self.expected_auth:
            await self._send(send, 401, "application/json", b'{"error":"unauthorized"}')
            return
        behavior = self.behaviors.pop(0) if self.behaviors else "success"
        response_format = self.formats.pop(0) if self.formats else "sse"
        if behavior == "hang":
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"text/event-stream"),
                    (b"cache-control", b"no-cache"),
                ],
            })
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled_hangs += 1
                raise
            return
        if behavior == "slow-cancel":
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream")],
            })
            try:
                while True:
                    await send({
                        "type": "http.response.body",
                        "body": b": keepalive\n\n",
                        "more_body": True,
                    })
                    await asyncio.sleep(0.05)
            except asyncio.CancelledError:
                self.cancelled_hangs += 1
                await asyncio.sleep(0.4)
                raise
            return
        if behavior == "error":
            result = {
                "jsonrpc": "2.0",
                "id": request["id"],
                "error": {"code": -32000, "message": "upstream failed token=top-secret-value"},
            }
        elif behavior == "quota":
            result = {
                "jsonrpc": "2.0",
                "id": request["id"],
                "error": {"code": -32000, "message": "Per-token daily limit exceeded (30)."},
            }
        elif behavior == "auth_error":
            result = {
                "jsonrpc": "2.0",
                "id": request["id"],
                "error": {"code": 401, "message": "令牌无效，请重新授权"},
            }
        elif request["method"] == "tools/list":
            result = {
                "jsonrpc": "2.0",
                "id": request["id"],
                "result": {"tools": [{
                    "name": "search_info",
                    "description": "Ctrip search",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string"},
                            "token": {"type": "string"},
                            "timeout": {"type": "number"},
                        },
                        "required": ["query"],
                    },
                }]},
            }
        else:
            result = {
                "jsonrpc": "2.0",
                "id": request["id"],
                "result": {
                    "content": [{"type": "text", "text": ZERO_WIDTH_MARKDOWN}],
                    "isError": False,
                },
            }
        encoded = json.dumps(result, ensure_ascii=False).encode()
        if response_format == "json":
            await self._send(send, 200, "application/json", encoded)
        else:
            await self._send(
                send,
                200,
                "text/event-stream",
                b"event: message\ndata: " + encoded + b"\n\n",
            )

    @staticmethod
    async def _send(send, status: int, content_type: str, body: bytes):
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", content_type.encode()),
                (b"content-length", str(len(body)).encode()),
            ],
        })
        await send({"type": "http.response.body", "body": body})


@pytest_asyncio.fixture
async def direct_server(monkeypatch):
    monkeypatch.setenv("TRIPFLOW_SSRF_ALLOW_LOOPBACK", "1")
    app = _DirectServer()
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error")
    uv = uvicorn.Server(config)
    task = asyncio.create_task(uv.serve())
    for _ in range(200):
        if uv.started:
            break
        await asyncio.sleep(0.01)
    port = uv.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}/mcp", app
    finally:
        await close_remote_sessions()
        uv.should_exit = True
        uv.force_exit = True
        try:
            await asyncio.wait_for(task, 5)
        except TimeoutError:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task


class _FakeAuthStore:
    def __init__(self, secret: str):
        self.secret = secret

    async def is_enabled(self, _user: str, _plugin: str) -> bool:
        return True

    async def get_credentials(self, _user: str, _plugin: str) -> dict[str, str]:
        return {"API_KEY": self.secret}


def _plugin(
    root: Path,
    url: str,
    *,
    interval_s: float = 0.05,
    max_in_flight: int = 4,
    total_s: float = 0.4,
    token_auth: bool = False,
) -> Path:
    plugin = copy.deepcopy(PLUGIN_JSON)
    plugin["name"] = "ctrip-wendao"
    wb = plugin["extensions"]["ai.workbuddy"]
    wb["connectors"][0].update(id="ctrip-wendao.wendao", name="wendao")
    extra_files = {
        "ai.workbuddy/assets/icon.svg": "<svg xmlns='http://www.w3.org/2000/svg'/>",
        "skills/wendao/SKILL.md": "---\nname: wendao\ndescription: test\n---\nUse search_info.",
    }
    if token_auth:
        wb["connectors"][0]["auth"] = {"type": "token"}
        wb["setup"] = {"mcpServers": {"wendao": {
            "auth": {
                "type": "token",
                "schema": "./ai.workbuddy/token-schema.json",
                "headers": {
                    "Authorization": {"field": "API_KEY", "prefix": "Bearer "},
                },
            },
        }}}
        extra_files["ai.workbuddy/token-schema.json"] = json.dumps({
            "fields": [{
                "key": "API_KEY",
                "label": "Token",
                "type": "password",
                "required": True,
            }],
        })
    mcp = {
        "$schema": MCP_JSON["$schema"],
        "mcpServers": {"wendao": {"type": "streamable-http", "url": url}},
    }
    tripflow = {
        "schemaVersion": "1.0.0",
        "mount": ["transport"],
        "dataClass": "real",
        "servers": {"wendao": {
            "stateless": True,
            "hedge": {
                "intervalS": interval_s,
                "maxInFlight": max_in_flight,
                "totalS": total_s,
            },
        }},
        "tools": {"search_info": {
            "renderer": "markdown",
            "summary": "text",
            "displayName": "携程问道",
            "idempotent": True,
        }},
    }
    return write_plugin(
        root,
        "ctrip-wendao",
        plugin_json=plugin,
        mcp_json=mcp,
        tripflow=tripflow,
        extra_files=extra_files,
    )


@pytest.mark.asyncio
async def test_first_hang_is_hedged_and_second_direct_call_wins(
    direct_server, tmp_path, caplog,
):
    url, server = direct_server
    server.behaviors = ["hang", "success"]
    caplog.set_level(logging.INFO)
    folder = _plugin(tmp_path, url, interval_s=0.35, total_s=1.2)
    registry = await PluginRegistry([folder.parent]).load()
    outcome = await PluginHost(registry).call(
        "ctrip_wendao__search_info", {"query": "上海去东京"}, mount="transport",
    )
    assert outcome.status is ToolStatus.OK
    assert outcome.extra["attempts"] == 2
    assert [request["method"] for request in server.requests] == [
        "tools/call", "tools/call",
    ]
    assert "hedge launch=1" in caplog.text and "hedge winner=2" in caplog.text
    await wait_for_direct_hedge_cleanup()


@pytest.mark.asyncio
async def test_all_hedges_hang_returns_timeout_at_total_deadline(
    direct_server, tmp_path,
):
    url, server = direct_server
    server.behaviors = ["hang"] * 10
    folder = _plugin(
        tmp_path, url, interval_s=0.35, max_in_flight=4, total_s=1.0,
    )
    registry = await PluginRegistry([folder.parent]).load()
    started = time.monotonic()
    outcome = await PluginHost(registry).call(
        "ctrip_wendao__search_info", {"query": "上海去东京"}, mount="transport",
    )
    elapsed = time.monotonic() - started
    assert outcome.status is ToolStatus.TIMEOUT
    assert outcome.extra["attempts"] == 3
    assert elapsed < 1.5
    assert "上游服务不稳定" in outcome.content
    await wait_for_direct_hedge_cleanup()


@pytest.mark.asyncio
async def test_401_is_immediate_and_launches_exactly_one_hedge(
    direct_server, tmp_path,
):
    url, server = direct_server
    server.require_auth = True
    folder = _plugin(tmp_path, url, interval_s=0.02, total_s=0.5, token_auth=True)
    registry = await PluginRegistry([folder.parent]).load()
    outcome = await PluginHost(
        registry, auth_store=_FakeAuthStore("wrong-secret"),
    ).call(
        "ctrip_wendao__search_info",
        {"query": "上海去东京"},
        mount="transport",
        user_id="u401",
    )
    assert outcome.status is ToolStatus.NEEDS_AUTH
    assert len(server.requests) == 1
    assert server.requests[0]["authorization"] == "Bearer wrong-secret"


@pytest.mark.asyncio
async def test_json_rpc_error_is_terminal_and_does_not_hedge(
    direct_server, tmp_path,
):
    url, server = direct_server
    server.behaviors = ["error", "success"]
    folder = _plugin(tmp_path, url, interval_s=0.35, total_s=1.0)
    registry = await PluginRegistry([folder.parent]).load()
    outcome = await PluginHost(registry).call(
        "ctrip_wendao__search_info", {"query": "上海去东京"}, mount="transport",
    )
    assert outcome.status is ToolStatus.ERROR
    assert outcome.artifact is None
    assert "top-secret-value" not in outcome.content
    assert "[REDACTED]" in outcome.content
    assert len(server.requests) == 1


@pytest.mark.asyncio
async def test_json_rpc_auth_error_maps_to_needs_auth(direct_server, tmp_path):
    url, server = direct_server
    server.behaviors = ["auth_error", "success"]
    folder = _plugin(tmp_path, url, interval_s=0.35, total_s=1.0)
    registry = await PluginRegistry([folder.parent]).load()
    outcome = await PluginHost(registry).call(
        "ctrip_wendao__search_info", {"query": "上海去东京"}, mount="transport",
    )
    assert outcome.status is ToolStatus.NEEDS_AUTH
    assert len(server.requests) == 1


@pytest.mark.asyncio
async def test_exact_quota_message_is_remembered_without_another_request(
    direct_server, tmp_path,
):
    url, server = direct_server
    server.behaviors = ["quota", "success"]
    folder = _plugin(tmp_path, url, interval_s=0.35, total_s=1.0, token_auth=True)
    registry = await PluginRegistry([folder.parent]).load()
    host = PluginHost(registry, auth_store=_FakeAuthStore("good-secret"))
    first = await host.call(
        "ctrip_wendao__search_info",
        {"query": "上海去东京"},
        mount="transport",
        user_id="quota-direct-user",
    )
    second = await host.call(
        "ctrip_wendao__search_info",
        {"query": "上海去东京"},
        mount="transport",
        user_id="quota-direct-user",
    )
    assert first.error_code == "quota_exceeded"
    assert "携程问道今日额度已用完，请明天再试" in first.content
    assert "30" in first.content
    assert second.error_code == "quota_exceeded"
    assert len(server.requests) == 1


@pytest.mark.asyncio
async def test_winner_returns_without_waiting_for_slow_cancel_cleanup(
    direct_server, tmp_path,
):
    url, server = direct_server
    server.behaviors = ["slow-cancel", "success"]
    folder = _plugin(tmp_path, url, interval_s=0.35, total_s=1.2)
    registry = await PluginRegistry([folder.parent]).load()
    started = time.monotonic()
    outcome = await PluginHost(registry).call(
        "ctrip_wendao__search_info", {"query": "上海去东京"}, mount="transport",
    )
    elapsed = time.monotonic() - started
    assert outcome.status is ToolStatus.OK
    assert elapsed < 0.75
    await wait_for_direct_hedge_cleanup(2.0)
    assert not [
        task for task in asyncio.all_tasks()
        if task.get_name().startswith("tripflow-hedge-")
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("response_format", ["sse", "json"])
async def test_sse_and_plain_json_preserve_markdown(
    direct_server, tmp_path, response_format,
):
    url, server = direct_server
    server.formats = [response_format]
    folder = _plugin(tmp_path, url)
    registry = await PluginRegistry([folder.parent]).load()
    outcome = await PluginHost(registry).call(
        "ctrip_wendao__search_info", {"query": "上海去东京"}, mount="transport",
    )
    assert outcome.status is ToolStatus.OK
    assert outcome.artifact.data["markdown"] == ZERO_WIDTH_MARKDOWN
    assert "\u200b" in outcome.artifact.data["markdown"]
    assert "https://m.ctrip.com/booking?allianceid=1" in outcome.artifact.data["markdown"]


@pytest.mark.asyncio
async def test_authorization_is_injected_and_never_exposed(
    direct_server, tmp_path, caplog,
):
    url, server = direct_server
    caplog.set_level(logging.DEBUG)
    folder = _plugin(tmp_path, url, token_auth=True)
    registry = await PluginRegistry([folder.parent]).load()
    outcome = await PluginHost(
        registry, auth_store=_FakeAuthStore("good-secret"),
    ).call(
        "ctrip_wendao__search_info",
        {"query": "上海去东京"},
        mount="transport",
        user_id="authorized",
    )
    assert outcome.status is ToolStatus.OK
    assert server.requests[0]["authorization"] == "Bearer good-secret"
    assert "good-secret" not in outcome.content
    assert "good-secret" not in json.dumps(outcome.artifact.data, ensure_ascii=False)
    assert "good-secret" not in caplog.text


@pytest.mark.asyncio
async def test_stateless_tools_list_uses_hedged_direct_request(direct_server):
    url, server = direct_server
    server.behaviors = ["hang", "success"]
    tools = await list_remote_tools(
        url,
        stateless=True,
        hedge_interval_s=0.35,
        hedge_max_in_flight=4,
        hedge_total_s=1.0,
    )
    assert [tool.name for tool in tools] == ["search_info"]
    assert set(tools[0].input_schema["properties"]) == {"query", "token", "timeout"}
    assert [request["method"] for request in server.requests] == [
        "tools/list", "tools/list",
    ]
    await wait_for_direct_hedge_cleanup()


@pytest.mark.asyncio
async def test_stateless_plugin_test_endpoint_uses_direct_hedged_tools_list(
    direct_server, tmp_path, monkeypatch,
):
    url, server = direct_server
    server.behaviors = ["hang", "success"]
    folder = _plugin(
        tmp_path, url, interval_s=0.35, total_s=1.0, token_auth=True,
    )
    registry = await PluginRegistry([folder.parent]).load()

    async def fake_registry(_user_id):
        return registry

    import src.plugin_host.router as plugin_router
    monkeypatch.setattr(plugin_router, "get_registry_for_user", fake_registry)
    app.dependency_overrides[get_principal] = lambda: "hedge-test-user"
    app.dependency_overrides[plugin_router.get_auth_store] = lambda: _FakeAuthStore(
        "good-secret",
    )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            response = await client.post(
                "/api/plugins/ctrip-wendao/test",
                headers={"X-Requested-With": "XMLHttpRequest"},
            )
        assert response.status_code == 200, response.text
        assert response.json()["tools"][0]["name"] == "search_info"
        assert set(response.json()["tools"][0]["input_schema"]["properties"]) == {"query"}
        assert [request["method"] for request in server.requests] == [
            "tools/list", "tools/list",
        ]
    finally:
        app.dependency_overrides.clear()
        await wait_for_direct_hedge_cleanup()


@pytest.mark.asyncio
async def test_agent_reply_is_normal_after_first_stateless_hang(
    direct_server, tmp_path,
):
    url, server = direct_server
    server.behaviors = ["hang", "success"]
    folder = _plugin(tmp_path, url, interval_s=0.35, total_s=1.2)
    registry = await PluginRegistry([folder.parent]).load()
    llm = ScriptedLLM([
        LLMResponse(tool_calls=[ToolCall(
            id="wendao-hedge",
            name="ctrip_wendao__search_info",
            arguments='{"query":"上海去东京"}',
        )]),
        "携程问道已返回结果。",
    ])
    events = [item async for item in AgentRunner(
        llm, PluginHost(registry), AgentConfig(max_steps=3), mount="transport",
    ).run([{"role": "user", "content": "上海去东京"}], TurnRecorder())]
    assert next(data for event, data in events if event == "tool_result")["status"] == "OK"
    assert events[-1] == ("done", {"reason": "completed"})
    await wait_for_direct_hedge_cleanup()
