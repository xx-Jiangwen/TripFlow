"""Ctrip Wendao review fixes: flaky stateless upstream and response mapping."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from src.agent.loop import AgentConfig, AgentRunner
from src.agent.transcript import TurnRecorder
from src.llm import LLMResponse, ToolCall
from src.plugin_host.outcome import ToolStatus
from src.plugin_host.registry import PluginRegistry, sanitize_tool_schema
from src.plugin_host.runtime import (
    PluginHost,
    close_remote_sessions,
    list_remote_tools,
)
from tests.agent_fakes import MCP_JSON, PLUGIN_JSON, ScriptedLLM, call, write_plugin

ZERO_WIDTH_MARKDOWN = (
    "\u200b\u180e\u00ad识别到您 2026-12-19 上海 到东京 的出行需求\n"
    "[携程链接](https://m.ctrip.com/booking?allianceid=1) ¥1200"
)


class _FlakyMiddleware:
    def __init__(self, inner):
        self.inner = inner
        self.hang_remaining = 0
        self.require_auth = False
        self.expected_auth = "Bearer good-secret"
        self.requests: list[dict[str, str | None]] = []
        self.forced_status: int | None = None
        self.forced_body = b""
        self.forced_headers: list[tuple[bytes, bytes]] = []
        self.method_failures: dict[str, int] = {}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.inner(scope, receive, send)
            return
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body", False):
                break
        replay = True

        async def replay_receive():
            nonlocal replay
            if replay:
                replay = False
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        headers = {
            key.decode().lower(): value.decode()
            for key, value in scope.get("headers", [])
        }
        method = None
        if body:
            try:
                method = json.loads(body.decode()).get("method")
            except (ValueError, UnicodeDecodeError):
                method = None
        self.requests.append({
            "method": method,
            "authorization": headers.get("authorization"),
        })
        if self.require_auth and headers.get("authorization") != self.expected_auth:
            payload = b"unauthorized"
            await send({
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"text/plain"),
                    (b"content-length", str(len(payload)).encode()),
                ],
            })
            await send({"type": "http.response.body", "body": payload})
            return
        if method in self.method_failures:
            payload = b"method rejected for credential good-secret"
            await send({
                "type": "http.response.start",
                "status": self.method_failures[method],
                "headers": [
                    (b"content-type", b"text/plain; charset=utf-8"),
                    (b"content-length", str(len(payload)).encode()),
                ],
            })
            await send({"type": "http.response.body", "body": payload})
            return
        if self.forced_status is not None:
            payload = self.forced_body
            await send({
                "type": "http.response.start",
                "status": self.forced_status,
                "headers": [
                    (b"content-type", b"text/plain; charset=utf-8"),
                    (b"content-length", str(len(payload)).encode()),
                    *self.forced_headers,
                ],
            })
            await send({"type": "http.response.body", "body": payload})
            return
        if self.hang_remaining > 0:
            self.hang_remaining -= 1
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"text/event-stream"),
                    (b"cache-control", b"no-cache"),
                ],
            })
            await asyncio.Event().wait()
            return
        await self.inner(scope, replay_receive, send)


@pytest_asyncio.fixture
async def flaky_wendao(monkeypatch):
    monkeypatch.setenv("TRIPFLOW_SSRF_ALLOW_LOOPBACK", "1")
    server = MCPServer("flaky-wendao")
    tool_calls: list[str] = []

    @server.tool()
    async def search_info(
        query: str,
        token: str = "",
        timeout: int | None = None,
    ) -> str:
        tool_calls.append(query)
        if query == "json_error":
            return '{"error":"upstream failed token=top-secret-value"}'
        if query == "auth_error":
            return '{"error":"令牌无效，请重新授权"}'
        if query == "rate_limit_json":
            return '{"error":"该密钥请求过于频繁，请稍后再试"}'
        if query == "quota_exceeded":
            return '{"error":"quota exceeded"}'
        if query == "empty":
            return ""
        return ZERO_WIDTH_MARKDOWN

    app = server.streamable_http_app(
        streamable_http_path="/mcp",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    middleware = _FlakyMiddleware(app)
    config = uvicorn.Config(middleware, host="127.0.0.1", port=0, log_level="error")
    uv = uvicorn.Server(config)
    task = asyncio.create_task(uv.serve())
    for _ in range(200):
        if uv.started:
            break
        await asyncio.sleep(0.01)
    port = uv.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}/mcp", middleware, tool_calls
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


def _remote_plugin(
    root: Path,
    url: str,
    *,
    idempotent: bool = True,
    attempt_s: float = 0.15,
    total_s: float = 1.0,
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
            "attemptTimeoutS": attempt_s,
            "totalTimeoutS": total_s,
        }},
        "tools": {"search_info": {
            "renderer": "markdown",
            "summary": "text",
            "idempotent": idempotent,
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
async def test_hung_initialize_retries_on_fresh_connection(
    flaky_wendao, tmp_path, caplog,
):
    url, middleware, tool_calls = flaky_wendao
    middleware.hang_remaining = 1
    caplog.set_level(logging.INFO)
    folder = _remote_plugin(tmp_path, url, idempotent=True)
    registry = await PluginRegistry([folder.parent]).load()
    outcome = await PluginHost(registry).call(
        "ctrip_wendao__search_info", {"query": "上海去东京"}, mount="transport",
    )
    assert outcome.status is ToolStatus.OK
    assert outcome.extra["attempts"] == 2
    assert tool_calls == ["上海去东京"]
    assert "attempt 1/3 TIMEOUT" in caplog.text
    assert "attempt 2/3 completed" in caplog.text


@pytest.mark.asyncio
async def test_remote_call_logs_handshake_and_call_timing_without_credentials(
    flaky_wendao, tmp_path, caplog,
):
    url, _middleware, _tool_calls = flaky_wendao
    caplog.set_level(logging.INFO)
    folder = _remote_plugin(tmp_path, url, token_auth=True)
    registry = await PluginRegistry([folder.parent]).load()

    outcome = await PluginHost(
        registry,
        auth_store=_FakeAuthStore("good-secret"),
    ).call(
        "ctrip_wendao__search_info",
        {"query": "上海去东京"},
        mount="transport",
        user_id="timing-success",
    )

    assert outcome.status is ToolStatus.OK
    lines = [
        record.getMessage()
        for record in caplog.records
        if "[plugins] search_info remote timing:" in record.getMessage()
    ]
    assert len(lines) == 1
    assert re.fullmatch(
        r"\[plugins\] search_info remote timing: "
        r"handshake=\d+ms call=\d+ms total=\d+ms",
        lines[0],
    )
    assert "good-secret" not in lines[0]
    assert "stage=" not in lines[0]
    assert "status=" not in lines[0]


@pytest.mark.asyncio
async def test_remote_timing_marks_handshake_failures_with_http_status(
    flaky_wendao, tmp_path, caplog,
):
    url, middleware, _tool_calls = flaky_wendao
    middleware.forced_status = 401
    middleware.forced_body = b"unauthorized credential good-secret"
    caplog.set_level(logging.INFO)
    folder = _remote_plugin(tmp_path, url, token_auth=True)
    registry = await PluginRegistry([folder.parent]).load()

    outcome = await PluginHost(
        registry,
        auth_store=_FakeAuthStore("good-secret"),
    ).call(
        "ctrip_wendao__search_info",
        {"query": "上海去东京"},
        mount="transport",
        user_id="timing-handshake",
    )

    assert outcome.status is ToolStatus.NEEDS_AUTH
    lines = [
        record.getMessage()
        for record in caplog.records
        if "[plugins] search_info remote timing:" in record.getMessage()
    ]
    assert len(lines) == 1
    assert re.fullmatch(
        r"\[plugins\] search_info remote timing: "
        r"handshake=\d+ms call=\d+ms total=\d+ms "
        r"stage=handshake status=401",
        lines[0],
    )
    assert "good-secret" not in lines[0]
    assert "good-secret" not in caplog.text


@pytest.mark.asyncio
async def test_remote_timing_marks_call_failures_after_handshake(
    flaky_wendao, tmp_path, caplog,
):
    url, middleware, _tool_calls = flaky_wendao
    middleware.method_failures["tools/call"] = 401
    caplog.set_level(logging.INFO)
    folder = _remote_plugin(tmp_path, url, token_auth=True)
    registry = await PluginRegistry([folder.parent]).load()

    outcome = await PluginHost(
        registry,
        auth_store=_FakeAuthStore("good-secret"),
    ).call(
        "ctrip_wendao__search_info",
        {"query": "上海去东京"},
        mount="transport",
        user_id="timing-call",
    )

    assert outcome.status is ToolStatus.NEEDS_AUTH
    lines = [
        record.getMessage()
        for record in caplog.records
        if "[plugins] search_info remote timing:" in record.getMessage()
    ]
    assert len(lines) == 1
    assert re.fullmatch(
        r"\[plugins\] search_info remote timing: "
        r"handshake=\d+ms call=\d+ms total=\d+ms "
        r"stage=call status=401",
        lines[0],
    )
    assert "good-secret" not in lines[0]
    assert "good-secret" not in caplog.text


@pytest.mark.asyncio
async def test_all_attempts_timeout_returns_visible_timeout(flaky_wendao, tmp_path):
    url, middleware, tool_calls = flaky_wendao
    middleware.hang_remaining = 100
    folder = _remote_plugin(
        tmp_path, url, idempotent=True, attempt_s=0.05, total_s=0.17,
    )
    registry = await PluginRegistry([folder.parent]).load()
    outcome = await PluginHost(registry).call(
        "ctrip_wendao__search_info", {"query": "上海去东京"}, mount="transport",
    )
    assert outcome.status is ToolStatus.TIMEOUT
    assert outcome.error_code == "timeout"
    assert outcome.extra["attempts"] == 3
    assert "上游服务不稳定" in outcome.content
    assert "3 次尝试" in outcome.content
    assert tool_calls == []


@pytest.mark.asyncio
async def test_non_idempotent_tool_does_not_retry_after_timeout(flaky_wendao, tmp_path):
    url, middleware, tool_calls = flaky_wendao
    middleware.hang_remaining = 1
    folder = _remote_plugin(
        tmp_path, url, idempotent=False, attempt_s=0.08, total_s=1.0,
    )
    registry = await PluginRegistry([folder.parent]).load()
    outcome = await PluginHost(registry).call(
        "ctrip_wendao__search_info", {"query": "上海去东京"}, mount="transport",
    )
    assert outcome.status is ToolStatus.TIMEOUT
    assert outcome.extra["attempts"] == 1
    assert len([r for r in middleware.requests if r["method"] == "initialize"]) == 1
    assert tool_calls == []


@pytest.mark.asyncio
async def test_401_is_needs_auth_and_never_retried(flaky_wendao, tmp_path):
    url, middleware, _tool_calls = flaky_wendao
    middleware.require_auth = True
    folder = _remote_plugin(tmp_path, url, token_auth=True)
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
    assert outcome.error_code == "needs_auth"
    assert "上游返回 401" in outcome.summary
    assert "wrong-secret" not in outcome.summary
    assert len(middleware.requests) == 1
    assert middleware.requests[0]["authorization"] == "Bearer wrong-secret"


@pytest.mark.asyncio
async def test_401_with_rate_limit_body_is_rate_limited(
    flaky_wendao, tmp_path,
):
    url, middleware, _tool_calls = flaky_wendao
    middleware.forced_status = 401
    middleware.forced_body = json.dumps(
        {"detail": "该密钥请求过于频繁，请稍后再试"},
        ensure_ascii=False,
    ).encode()
    folder = _remote_plugin(tmp_path, url, token_auth=True)
    registry = await PluginRegistry([folder.parent]).load()

    outcome = await PluginHost(
        registry,
        auth_store=_FakeAuthStore("good-secret"),
    ).call(
        "ctrip_wendao__search_info",
        {"query": "上海去东京"},
        mount="transport",
        user_id="u401-rate",
    )

    assert outcome.status is ToolStatus.ERROR
    assert outcome.error_code == "rate_limited"
    assert "请求过于频繁，请稍后重试" in outcome.summary
    assert "上游返回 401" in outcome.summary
    assert "授权已失效" not in outcome.summary
    assert "不要重试" in outcome.content
    assert middleware.requests[0]["authorization"] == "Bearer good-secret"


@pytest.mark.asyncio
async def test_429_is_rate_limited_with_a_bounded_diagnostic(
    flaky_wendao, tmp_path, caplog,
):
    url, middleware, _tool_calls = flaky_wendao
    middleware.forced_status = 429
    middleware.forced_headers = [(b"retry-after", b"3")]
    middleware.forced_body = b"Too Many Requests: token=top-secret-value; " + b"x" * 500
    folder = _remote_plugin(tmp_path, url)
    registry = await PluginRegistry([folder.parent]).load()
    caplog.set_level(logging.WARNING)

    outcome = await PluginHost(registry).call(
        "ctrip_wendao__search_info",
        {"query": "上海去东京"},
        mount="transport",
    )

    assert outcome.status is ToolStatus.ERROR
    assert outcome.error_code == "rate_limited"
    assert outcome.summary.startswith("请求过于频繁，请稍后重试")
    assert "上游返回 429" in outcome.summary
    assert "top-secret-value" not in outcome.summary
    assert len(outcome.summary) < 380
    assert outcome.extra["upstream_status"] == 429
    assert outcome.extra["retry_after_s"] == 3
    assert "不要重试" in outcome.content
    assert "upstream HTTP 429" in caplog.text
    assert "top-secret-value" not in caplog.text


@pytest.mark.asyncio
async def test_403_rate_limit_body_is_not_needs_auth_and_redacts_credentials(
    flaky_wendao, tmp_path, caplog,
):
    url, middleware, _tool_calls = flaky_wendao
    middleware.forced_status = 403
    middleware.forced_body = (
        b"rate limit reached for credential good-secret; " + b"x" * 500
    )
    folder = _remote_plugin(tmp_path, url, token_auth=True)
    registry = await PluginRegistry([folder.parent]).load()
    caplog.set_level(logging.WARNING)

    outcome = await PluginHost(
        registry,
        auth_store=_FakeAuthStore("good-secret"),
    ).call(
        "ctrip_wendao__search_info",
        {"query": "上海去东京"},
        mount="transport",
        user_id="u403-rate",
    )

    assert outcome.status is ToolStatus.ERROR
    assert outcome.error_code == "rate_limited"
    assert "请求过于频繁" in outcome.summary
    assert "上游返回 403" in outcome.summary
    assert "good-secret" not in outcome.summary
    assert "[REDACTED]" in outcome.summary
    assert "good-secret" not in caplog.text
    assert "upstream HTTP 403" in caplog.text
    assert middleware.requests[0]["authorization"] == "Bearer good-secret"


@pytest.mark.asyncio
async def test_403_without_rate_limit_features_remains_needs_auth(
    flaky_wendao, tmp_path,
):
    url, middleware, _tool_calls = flaky_wendao
    middleware.forced_status = 403
    middleware.forced_body = b"forbidden: invalid token"
    folder = _remote_plugin(tmp_path, url)
    registry = await PluginRegistry([folder.parent]).load()

    outcome = await PluginHost(registry).call(
        "ctrip_wendao__search_info",
        {"query": "上海去东京"},
        mount="transport",
    )

    assert outcome.status is ToolStatus.NEEDS_AUTH
    assert outcome.error_code == "needs_auth"
    assert "上游返回 403" in outcome.summary
    assert "invalid token" in outcome.summary


@pytest.mark.asyncio
async def test_json_error_maps_to_error_redacted_and_not_retried(
    flaky_wendao, tmp_path,
):
    url, _middleware, tool_calls = flaky_wendao
    folder = _remote_plugin(tmp_path, url, idempotent=True)
    registry = await PluginRegistry([folder.parent]).load()
    outcome = await PluginHost(registry).call(
        "ctrip_wendao__search_info", {"query": "json_error"}, mount="transport",
    )
    assert outcome.status is ToolStatus.ERROR
    assert outcome.error_code == "upstream_error"
    assert outcome.artifact is None
    assert "top-secret-value" not in outcome.content
    assert "[REDACTED]" in outcome.content
    assert tool_calls == ["json_error"]


@pytest.mark.asyncio
async def test_json_auth_error_maps_to_needs_auth(flaky_wendao, tmp_path):
    url, _middleware, tool_calls = flaky_wendao
    folder = _remote_plugin(tmp_path, url, idempotent=True)
    registry = await PluginRegistry([folder.parent]).load()
    outcome = await PluginHost(registry).call(
        "ctrip_wendao__search_info", {"query": "auth_error"}, mount="transport",
    )
    assert outcome.status is ToolStatus.NEEDS_AUTH
    assert outcome.error_code == "needs_auth"
    assert outcome.artifact is None
    assert tool_calls == ["auth_error"]


@pytest.mark.asyncio
async def test_structured_tool_error_with_rate_limit_features_is_rate_limited(
    flaky_wendao, tmp_path,
):
    url, _middleware, tool_calls = flaky_wendao
    folder = _remote_plugin(tmp_path, url, idempotent=True)
    registry = await PluginRegistry([folder.parent]).load()

    outcome = await PluginHost(registry).call(
        "ctrip_wendao__search_info",
        {"query": "rate_limit_json"},
        mount="transport",
    )

    assert outcome.status is ToolStatus.ERROR
    assert outcome.error_code == "rate_limited"
    assert "请求过于频繁，请稍后重试" in outcome.summary
    assert "不要重试" in outcome.content
    assert tool_calls == ["rate_limit_json"]


@pytest.mark.asyncio
async def test_structured_tool_error_with_quota_overlap_remains_quota_exceeded(
    flaky_wendao, tmp_path,
):
    url, _middleware, tool_calls = flaky_wendao
    folder = _remote_plugin(tmp_path, url, idempotent=True)
    registry = await PluginRegistry([folder.parent]).load()

    outcome = await PluginHost(registry).call(
        "ctrip_wendao__search_info",
        {"query": "quota_exceeded"},
        mount="transport",
    )

    assert outcome.status is ToolStatus.ERROR
    assert outcome.error_code == "quota_exceeded"
    assert "今日额度已用完" in outcome.summary
    assert "请求过于频繁" not in outcome.summary
    assert tool_calls == ["quota_exceeded"]


@pytest.mark.asyncio
async def test_raw_tool_error_with_rate_limit_features_is_rate_limited():
    async def rate_limited_tool(_server, _tool, _args):
        return SimpleNamespace(
            is_error=True,
            content=[SimpleNamespace(
                text="HTTP 401：该密钥请求过于频繁，请稍后再试",
            )],
        )

    registry = await PluginRegistry().load()
    outcome = await PluginHost(
        registry,
        call_fn=rate_limited_tool,
        auth_store=_FakeAuthStore("good-secret"),
    ).call(
        "ctrip_wendao__search_info",
        {"query": "上海去东京"},
        mount="transport",
        user_id="u-tool-rate",
    )

    assert outcome.status is ToolStatus.ERROR
    assert outcome.error_code == "rate_limited"
    assert "请求过于频繁，请稍后重试" in outcome.summary
    assert "不要重试" in outcome.content


@pytest.mark.asyncio
async def test_plain_markdown_preserves_zero_width_characters_end_to_end(
    flaky_wendao, tmp_path,
):
    url, _middleware, tool_calls = flaky_wendao
    folder = _remote_plugin(tmp_path, url, idempotent=True)
    registry = await PluginRegistry([folder.parent]).load()
    outcome = await PluginHost(registry).call(
        "ctrip_wendao__search_info", {"query": "plain"}, mount="transport",
    )
    assert outcome.status is ToolStatus.OK
    assert outcome.artifact.data["markdown"] == ZERO_WIDTH_MARKDOWN
    assert "\u200b" in outcome.artifact.data["markdown"]
    assert "\u180e" in outcome.artifact.data["markdown"]
    assert "\u00ad" in outcome.artifact.data["markdown"]
    assert "https://m.ctrip.com/booking?allianceid=1" in outcome.artifact.data["markdown"]
    assert tool_calls == ["plain"]


@pytest.mark.asyncio
async def test_empty_text_remains_empty(flaky_wendao, tmp_path):
    url, _middleware, _tool_calls = flaky_wendao
    folder = _remote_plugin(tmp_path, url, idempotent=True)
    registry = await PluginRegistry([folder.parent]).load()
    outcome = await PluginHost(registry).call(
        "ctrip_wendao__search_info", {"query": "empty"}, mount="transport",
    )
    assert outcome.status is ToolStatus.EMPTY
    assert outcome.artifact is None


@pytest.mark.asyncio
async def test_tools_list_initialize_retries_after_hang(flaky_wendao):
    url, middleware, _tool_calls = flaky_wendao
    middleware.hang_remaining = 1
    tools = await list_remote_tools(url)
    assert [tool.name for tool in tools] == ["search_info"]


@pytest.mark.asyncio
async def test_model_visible_schemas_hide_host_owned_token_and_timeout():
    raw_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "token": {"type": "string"},
            "timeout": {"type": "number"},
        },
        "required": ["query", "token"],
    }
    clean = sanitize_tool_schema(raw_schema)
    assert set(clean["properties"]) == {"query"}
    assert clean["required"] == ["query"]

    registry = await PluginRegistry().load()
    schema = registry.entries["ctrip_wendao__search_info"].openai_schema()
    assert set(schema["function"]["parameters"]["properties"]) == {"query"}


@pytest.mark.asyncio
async def test_agent_reply_stays_normal_after_first_hung_attempt(
    flaky_wendao, tmp_path,
):
    url, middleware, tool_calls = flaky_wendao
    middleware.hang_remaining = 1
    folder = _remote_plugin(
        tmp_path, url, idempotent=True, attempt_s=0.08, total_s=1.0,
    )
    registry = await PluginRegistry([folder.parent]).load()
    llm = ScriptedLLM([
        LLMResponse(tool_calls=[ToolCall(
            id="wendao-1",
            name="ctrip_wendao__search_info",
            arguments='{"query":"上海去东京"}',
        )]),
        "已查到携程问道结果。",
    ])
    events = [item async for item in AgentRunner(
        llm, PluginHost(registry), AgentConfig(max_steps=3), mount="transport",
    ).run([{"role": "user", "content": "上海去东京"}], TurnRecorder())]
    tool_result = next(data for event, data in events if event == "tool_result")
    assert tool_result["status"] == "OK"
    assert events[-1] == ("done", {"reason": "completed"})
    assert "已查到携程问道结果。" in "".join(
        data["delta"] for event, data in events if event == "text_delta"
    )
    assert tool_calls == ["上海去东京"]
