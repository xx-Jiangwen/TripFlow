"""Plugin result cache, refresh, purge, and quota short-circuit behavior."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.agent.loop import AgentConfig, AgentRunner
from src.agent.transcript import TurnRecorder
from src.llm import LLMResponse, ToolCall
from src.plugin_host.cache import QuotaStore, ToolResultCache
from src.plugin_host.outcome import ToolStatus
from src.plugin_host.registry import PluginRegistry
from src.plugin_host.runtime import PluginHost


class _Clock:
    def __init__(self):
        self.value = 1000.0
        self.base = datetime(2026, 12, 9, 8, 0, tzinfo=timezone.utc)

    def __call__(self) -> float:
        return self.value

    def utcnow(self) -> datetime:
        return self.base + timedelta(seconds=self.value - 1000.0)

    def advance(self, seconds: float) -> None:
        self.value += seconds


class _Auth:
    async def is_enabled(self, _user: str, _plugin: str) -> bool:
        return True

    async def get_credentials(self, _user: str, _plugin: str) -> dict[str, str]:
        return {"API_KEY": "secret-not-logged"}


def _ok(text: str):
    return SimpleNamespace(
        is_error=False,
        content=[SimpleNamespace(text=text)],
    )


def _quota():
    return SimpleNamespace(
        is_error=True,
        content=[SimpleNamespace(text="Per-token daily limit exceeded (30).")],
    )


def _quota_overlap():
    return SimpleNamespace(
        is_error=True,
        content=[SimpleNamespace(text="quota exceeded")],
    )


async def _platform_host(clock: _Clock, call_fn, *, max_entries: int = 200):
    registry = await PluginRegistry().load()
    cache = ToolResultCache(
        max_entries=max_entries, clock=clock, utcnow=clock.utcnow,
    )
    quota = QuotaStore(ttl_s=1800, clock=clock)
    return PluginHost(
        registry, call_fn=call_fn, auth_store=_Auth(),
        cache=cache, quota_store=quota,
    ), cache, quota


@pytest.mark.asyncio
async def test_cache_hit_zero_requests_normalizes_query_and_hidden_params():
    clock = _Clock()
    calls: list[dict] = []

    async def remote(_server, _tool, args):
        calls.append(args)
        return _ok("Markdown result [link](https://m.ctrip.com/x) ¥1200")

    host, cache, _quota_store = await _platform_host(clock, remote)
    first = await host.call(
        "ctrip_wendao__search_info",
        {"query": "上海  去东京", "token": "first-hidden"},
        mount="transport", user_id="user-a", artifact_id="a_first",
    )
    second = await host.call(
        "ctrip_wendao__search_info",
        {"query": " 上海 去东京 ", "token": "second-hidden", "timeout": 99},
        mount="transport", user_id="user-a", artifact_id="a_second",
    )
    assert first.status is ToolStatus.OK and second.status is ToolStatus.OK
    assert len(calls) == 1 and calls[0] == {"query": "上海  去东京"}
    assert second.artifact.id == "a_second"
    assert second.artifact.provenance["cached"] is True
    assert second.artifact.provenance["cached_at"]
    assert second.artifact.provenance["fetched_at"] == "2026-12-09T08:00:00+00:00"
    assert "[缓存结果，0 分钟前取得，价格可能已变化]" in second.content
    assert "[artifact:a_second" in second.content
    assert len(cache) == 1


@pytest.mark.asyncio
async def test_cache_is_per_user_and_never_crosses_accounts():
    clock = _Clock()
    calls: list[str] = []

    async def remote(_server, _tool, _args):
        calls.append("call")
        return _ok("same query")

    host, _cache, _quota_store = await _platform_host(clock, remote)
    args = {"query": "上海去东京"}
    await host.call("ctrip_wendao__search_info", args, mount="transport", user_id="A")
    await host.call("ctrip_wendao__search_info", args, mount="transport", user_id="B")
    await host.call("ctrip_wendao__search_info", args, mount="transport", user_id="A")
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_cache_expiry_and_refresh_bypass_replace():
    clock = _Clock()
    calls = 0

    async def remote(_server, _tool, _args):
        nonlocal calls
        calls += 1
        return _ok(f"result-{calls}")

    host, _cache, _quota_store = await _platform_host(clock, remote)
    args = {"query": "东京航班"}
    first = await host.call(
        "ctrip_wendao__search_info", args, mount="transport", user_id="u",
    )
    refreshed = await host.call(
        "ctrip_wendao__search_info", args, mount="transport", user_id="u", refresh=True,
    )
    cached_refresh = await host.call(
        "ctrip_wendao__search_info", args, mount="transport", user_id="u",
    )
    assert calls == 2
    assert "result-1" in first.artifact.data["markdown"]
    assert "result-2" in refreshed.artifact.data["markdown"]
    assert "result-2" in cached_refresh.artifact.data["markdown"]
    clock.advance(1801)
    await host.call("ctrip_wendao__search_info", args, mount="transport", user_id="u")
    assert calls == 3


@pytest.mark.asyncio
async def test_only_ok_outcomes_are_cached():
    clock = _Clock()
    calls = 0

    async def empty(_server, _tool, _args):
        nonlocal calls
        calls += 1
        return SimpleNamespace(is_error=False, content=[SimpleNamespace(text="")])

    host, cache, _quota_store = await _platform_host(clock, empty)
    for _ in range(2):
        outcome = await host.call(
            "ctrip_wendao__search_info", {"query": "nothing"},
            mount="transport", user_id="u",
        )
        assert outcome.status is ToolStatus.EMPTY
    assert calls == 2 and len(cache) == 0


@pytest.mark.asyncio
async def test_bounded_lru_evicts_oldest_and_purge_is_scoped():
    clock = _Clock()

    async def remote(_server, _tool, args):
        return _ok(str(args["query"]))

    host, cache, _quota_store = await _platform_host(clock, remote, max_entries=2)
    for query in ("one", "two", "three"):
        await host.call(
            "ctrip_wendao__search_info", {"query": query},
            mount="transport", user_id="A",
        )
    assert len(cache) == 2
    assert cache.get("A", "ctrip-wendao", "search_info", {"query": "one"}) is None
    cache.purge("A", "ctrip-wendao")
    assert len(cache) == 0


@pytest.mark.asyncio
async def test_quota_error_short_circuits_for_30_minutes_then_success_clears():
    clock = _Clock()
    calls = 0

    async def remote(_server, _tool, _args):
        nonlocal calls
        calls += 1
        return _quota() if calls == 1 else _ok("recovered")

    host, _cache, quota = await _platform_host(clock, remote)
    args = {"query": "上海去东京"}
    first = await host.call(
        "ctrip_wendao__search_info", args, mount="transport", user_id="quota-user",
    )
    assert first.status is ToolStatus.ERROR
    assert first.error_code == "quota_exceeded"
    assert "携程问道今日额度已用完，请明天再试" in first.content
    assert "30" in first.content
    assert "secret-not-logged" not in first.content
    second = await host.call(
        "ctrip_wendao__search_info", args, mount="transport", user_id="quota-user",
    )
    assert second.error_code == "quota_exceeded"
    assert second.extra["quota_short_circuit"] is True
    assert calls == 1
    clock.advance(29 * 60)
    await host.call(
        "ctrip_wendao__search_info", args, mount="transport", user_id="quota-user",
    )
    assert calls == 1
    clock.advance(2 * 60)
    recovered = await host.call(
        "ctrip_wendao__search_info", args, mount="transport", user_id="quota-user",
    )
    assert recovered.status is ToolStatus.OK
    assert recovered.artifact.data["markdown"] == "recovered"
    assert calls == 2
    assert quota.get("quota-user", "ctrip-wendao") is None


@pytest.mark.asyncio
async def test_quota_text_takes_precedence_over_rate_limit_markers_and_short_circuits():
    clock = _Clock()
    calls = 0

    async def remote(_server, _tool, _args):
        nonlocal calls
        calls += 1
        return _quota_overlap()

    host, _cache, quota = await _platform_host(clock, remote)
    args = {"query": "上海去东京"}
    first = await host.call(
        "ctrip_wendao__search_info", args, mount="transport", user_id="overlap-user",
    )
    second = await host.call(
        "ctrip_wendao__search_info", args, mount="transport", user_id="overlap-user",
    )

    assert first.status is ToolStatus.ERROR
    assert first.error_code == "quota_exceeded"
    assert "今日额度已用完" in first.summary
    assert second.error_code == "quota_exceeded"
    assert second.extra["quota_short_circuit"] is True
    assert calls == 1
    assert quota.get("overlap-user", "ctrip-wendao") is not None

@pytest.mark.asyncio
async def test_loop_guard_serializes_same_plugin_and_short_circuits_second_quota_call():
    clock = _Clock()
    calls = 0

    async def remote(_server, _tool, _args):
        nonlocal calls
        calls += 1
        return _quota()

    host, _cache, _quota_store = await _platform_host(clock, remote)
    llm = __import__("tests.agent_fakes", fromlist=["ScriptedLLM"]).ScriptedLLM([
        LLMResponse(tool_calls=[
            ToolCall(id="q1", name="ctrip_wendao__search_info", arguments='{"query":"one"}'),
            ToolCall(id="q2", name="ctrip_wendao__search_info", arguments='{"query":"two"}'),
        ]),
        "今日额度已用完。",
    ])
    events = [item async for item in AgentRunner(
        llm, host, AgentConfig(max_parallel_tool_calls=2), mount="transport",
    ).run([{"role": "user", "content": "查两次"}], TurnRecorder(),
          context={"user_id": "loop-user"})]
    results = [data for event, data in events if event == "tool_result"]
    assert calls == 1
    assert [row["status"] for row in results] == ["ERROR", "ERROR"]
    assert [row["error_code"] for row in results] == ["quota_exceeded", "quota_exceeded"]
