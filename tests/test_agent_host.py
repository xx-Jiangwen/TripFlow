"""Plugin host + agent loop unit tests (design §15: manifest, runtime/outcome, loop,
context assembly, demo marking). No network, no MySQL, no real LLM."""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src.agent import events as ev
from src.agent.loop import (
    AgentConfig,
    AgentRunner,
    build_system_prompt,
    extract_dates,
    fold_oldest_tool_results,
    transport_missing_input,
)
from src.agent.route_parsing import parse_date_value
from src.agent.transcript import (TurnRecorder, assemble_context, estimate_tokens, group_turns,
                                  estimate_prompt_tokens, rows_to_messages)
from src.agent.subagents import SubAgentReport
from src.agent.travel_state import AgentTravelState
from src.llm import LLMResponse, ToolCall
from src.plugin_host.manifest import ManifestError, load_manifest, tool_name
from src.plugin_host.outcome import Artifact, ToolOutcome, ToolStatus, failure
from src.plugin_host.registry import BUILTIN_ROOT, PluginRegistry, SkillEntry
from src.plugin_host.runtime import PluginHost
from tests.agent_fakes import MCP_JSON, PLUGIN_JSON, ScriptedLLM, call, write_plugin

FIXTURES = Path(__file__).parent / "fixtures" / "plugins"

# ---------------------------------------------------------------------------
# manifest
# ---------------------------------------------------------------------------


def test_builtin_packages_validate_cleanly():
    expected = {
        "flight-hotel-mock": ("transport",),
        "poi-search": ("research",),
        "guide-search": ("research",),
        "trip-workspace": ("main",),
        "ctrip-wendao": ("transport",),
    }
    for name, mounts in expected.items():
        m = load_manifest(BUILTIN_ROOT / name, builtin=True)
        assert not [w for w in m.warnings if "icon" not in w], m.warnings
        assert m.mounts == mounts
        assert m.skills and m.skills[0].description
    assert load_manifest(BUILTIN_ROOT / "flight-hotel-mock", builtin=True).demo is True
    assert load_manifest(BUILTIN_ROOT / "poi-search", builtin=True).demo is False
    ctrip = load_manifest(BUILTIN_ROOT / "ctrip-wendao", builtin=True)
    assert ctrip.servers["wendao"].attempt_timeout_s == 12
    assert ctrip.servers["wendao"].total_timeout_s == 45
    assert ctrip.servers["wendao"].stateless is True
    assert ctrip.servers["wendao"].hedge_interval_s == 9
    assert ctrip.servers["wendao"].hedge_max_in_flight == 4
    assert ctrip.servers["wendao"].hedge_total_s == 45
    assert ctrip.tools["search_info"].idempotent is True
    assert ctrip.tools["search_info"].cache_ttl_s == 1800


def test_wb_hello_toolkit_is_accepted_with_defaults():
    """WB spec §6 example package: no ai.TripFlow -> mount main, real data, markdown renderer."""
    m = load_manifest(FIXTURES / "hello-toolkit", builtin=True)
    assert m.name == "hello-toolkit" and m.mounts == ("main",) and m.data_class == "real"
    assert m.tool_spec("anything").renderer == "markdown"
    assert m.skills[0].name == "hello-guide"
    assert set(m.servers) == {"hello"}


def _mutate(path: str, value):
    def apply(pj, mj, tf):
        target = {"plugin": pj, "mcp": mj, "tf": tf}
        head, *rest = path.split("/")
        obj = target[head]
        for key in rest[:-1]:
            obj = obj[int(key)] if isinstance(obj, list) else obj[key]
        last = rest[-1]
        if value is _DELETE:
            del obj[last]
        elif isinstance(obj, list):
            obj[int(last)] = value
        else:
            obj[last] = value
    return apply


_DELETE = object()
_WB = "plugin/extensions/ai.workbuddy"

_BAD_CASES = {
    "top_level_displayName": (_mutate("plugin/displayName", "x"), "不允许字段"),
    "schema_mismatch": (_mutate("plugin/$schema", "https://example.com/x.json"), "$schema"),
    "bad_semver": (_mutate("plugin/version", "1.0"), "语义化版本"),
    "empty_description": (_mutate("plugin/description", " "), "description"),
    "unknown_extension": (_mutate("plugin/extensions/ai.TripFlow", {}), "不允许字段"),
    "wrong_wb_schema_version": (_mutate(f"{_WB}/schemaVersion", "2.0.0"), "schemaVersion"),
    "display_icon_rejected": (_mutate(f"{_WB}/display/icon", "https://x/icon.svg"), "不允许字段"),
    "display_extra_lang": (_mutate(f"{_WB}/display/displayName", {"zh": "a", "ja": "b"}), "zh/en"),
    "connector_mcpServerName": (_mutate(f"{_WB}/connectors/0/mcpServerName", "svc"), "不允许字段"),
    "unbound_server": (_mutate("mcp/mcpServers/other", {"type": "stdio", "command": "python3"}), "未在 connectors"),
    "unbound_connector": (_mutate(f"{_WB}/connectors/0/name", "ghost"), "没有对应的 mcp 服务"),
    "http_type": (_mutate("mcp/mcpServers/svc", {"type": "http", "url": "https://a.example"}), "streamable-http"),
    "stdio_timeout_field": (_mutate("mcp/mcpServers/svc/timeout", 5), "不允许字段"),
    "absolute_command": (_mutate("mcp/mcpServers/svc/command", "/usr/bin/python3"), "command"),
    "sensitive_header": (_mutate("mcp/mcpServers/svc", {"type": "streamable-http", "url": "https://a.example/mcp",
                                                        "headers": {"Authorization": "Bearer x"}}), "敏感头"),
    "plain_http_remote": (_mutate("mcp/mcpServers/svc", {"type": "streamable-http", "url": "http://a.example/mcp"}), "HTTPS"),
    "server_side_auth": (_mutate(f"{_WB}/connectors/0/auth", {"type": "server-side"}), "server-side"),
    "token_without_schema": (_mutate(f"{_WB}/connectors/0/auth", {"type": "token"}), "token-schema"),
    "tf_unknown_key": (_mutate("tf/extensions", {}), "不允许字段"),
    "tf_unknown_mount": (_mutate("tf/mount", ["main", "planner"]), "未知 Agent"),
    "tf_empty_mount": (_mutate("tf/mount", []), "mount"),
    "tf_bad_renderer": (_mutate("tf/tools/echo/renderer", "html"), "renderer"),
    "tf_bad_summary": (_mutate("tf/tools/echo/summary", "all"), "count/text"),
    "tf_timeout_too_long": (_mutate("tf/servers/svc/timeoutS", 600), "timeoutS"),
    "tf_attempt_too_long": (_mutate("tf/servers/svc/attemptTimeoutS", 600), "attemptTimeoutS"),
    "tf_total_too_small": (_mutate("tf/servers/svc/attemptTimeoutS", 100), "totalTimeoutS"),
    "tf_bad_idempotent": (_mutate("tf/tools/echo/idempotent", "yes"), "idempotent"),
    "tf_cache_not_idempotent": (_mutate("tf/tools/echo/cache", {"ttlS": 30}), "idempotent=true"),
    "tf_bad_cache_ttl": (_mutate("tf/tools/echo/cache", {"ttlS": 0}), "ttlS"),
    "tf_bad_stateless": (_mutate("tf/servers/svc/stateless", "yes"), "stateless"),
    "tf_hedge_without_stateless": (_mutate("tf/servers/svc/hedge", {}), "stateless=true"),
    "tf_bad_hedge_interval": (_mutate("tf/servers/svc/hedge", {"intervalS": 0}), "intervalS"),
    "tf_bad_hedge_inflight": (_mutate("tf/servers/svc/hedge", {"maxInFlight": 5}), "maxInFlight"),
    "tf_inprocess_unknown_server": (_mutate("tf/inProcess", {"nope": "./server.py:mcp"}), "不是 mcp.json"),
    "tf_inprocess_escape": (_mutate("tf/inProcess", {"svc": "./../evil.py:mcp"}), "越出"),
}


def _base_tf():
    return {"schemaVersion": "1.0.0", "mount": ["main"], "dataClass": "real",
            "inProcess": {"svc": "./server.py:mcp"}, "servers": {"svc": {"timeoutS": 5}},
            "tools": {"echo": {"renderer": "markdown", "summary": "text"}}}


@pytest.mark.parametrize("case", sorted(_BAD_CASES))
def test_manifest_rejects(case, tmp_path):
    mutate, needle = _BAD_CASES[case]
    pj, mj, tf = copy.deepcopy(PLUGIN_JSON), copy.deepcopy(MCP_JSON), _base_tf()
    pj["name"] = "bad"
    pj["extensions"]["ai.workbuddy"]["connectors"][0]["id"] = "bad.svc"
    mutate(pj, mj, tf)
    folder = write_plugin(tmp_path, "bad", plugin_json=pj, mcp_json=mj, tripflow=tf, server_code="")
    with pytest.raises(ManifestError) as info:
        load_manifest(folder, builtin=True)
    assert any(needle in e for e in info.value.errors), info.value.errors


def test_manifest_name_must_match_directory(tmp_path):
    pj = copy.deepcopy(PLUGIN_JSON)
    pj["name"] = "other-name"
    folder = write_plugin(tmp_path, "dir-name", plugin_json=pj)
    with pytest.raises(ManifestError, match="目录名"):
        load_manifest(folder, builtin=True)


def test_manifest_collects_all_errors_at_once(tmp_path):
    pj = copy.deepcopy(PLUGIN_JSON)
    pj["version"], pj["displayName"] = "x", "y"
    folder = write_plugin(tmp_path, "multi", plugin_json=pj, tripflow={"mount": ["nowhere"]})
    with pytest.raises(ManifestError) as info:
        load_manifest(folder, builtin=True)
    assert len(info.value.errors) >= 3


def test_user_packages_cannot_run_local_code(tmp_path):
    folder = write_plugin(tmp_path, "userpkg", tripflow=_base_tf(), server_code="")
    with pytest.raises(ManifestError) as info:
        load_manifest(folder, builtin=False)
    joined = " ".join(info.value.errors)
    assert "inProcess 仅内置插件可用" in joined and "不允许 stdio" in joined


def test_token_auth_package_validates_bindings(tmp_path):
    pj = copy.deepcopy(PLUGIN_JSON)
    pj["name"] = "tok"
    wb = pj["extensions"]["ai.workbuddy"]
    wb["connectors"][0].update(id="tok.svc", auth={"type": "token"})
    wb["setup"] = {"mcpServers": {"svc": {"auth": {"type": "token", "schema": "./ai.workbuddy/token-schema.json",
                                                   "headers": {"Authorization": {"field": "KEY", "prefix": "Bearer "}}}}}}
    mj = {"$schema": MCP_JSON["$schema"], "mcpServers": {"svc": {"type": "streamable-http", "url": "https://a.example/mcp"}}}
    schema = {"fields": [{"key": "KEY", "label": "Key", "type": "password", "required": True}]}
    folder = write_plugin(tmp_path, "tok", plugin_json=pj, mcp_json=mj,
                          extra_files={"ai.workbuddy/token-schema.json": json.dumps(schema)})
    m = load_manifest(folder, builtin=False)
    assert m.servers["svc"].auth_type == "token"
    schema["fields"][0]["defaultValue"] = "secret"
    (folder / "ai.workbuddy/token-schema.json").write_text(json.dumps(schema))
    with pytest.raises(ManifestError, match="defaultValue"):
        load_manifest(folder, builtin=False)


def test_legacy_display_fields_are_read_with_warning(tmp_path):
    pj = copy.deepcopy(PLUGIN_JSON)
    pj["name"] = "legacy"
    pj["extensions"]["ai.workbuddy"]["connectors"][0]["id"] = "legacy.svc"
    pj["extensions"]["ai.workbuddy"]["display"] = {"name_zh": "旧版名字", "name_en": "Old"}
    m = load_manifest(write_plugin(tmp_path, "legacy", plugin_json=pj), builtin=True)
    assert m.display_name == "旧版名字"
    assert any("旧版字段" in w for w in m.warnings)


def test_tool_name_sanitises_and_caps_length():
    assert tool_name("flight-hotel-mock", "search.flights") == "flight_hotel_mock__search_flights"
    long_a, long_b = tool_name("p" * 70, "tool_a"), tool_name("p" * 70, "tool_b")
    assert len(long_a) <= 64 and len(long_b) <= 64 and long_a != long_b
    assert all(ch.isalnum() or ch == "_" for ch in long_a)


# ---------------------------------------------------------------------------
# runtime / outcome — in-process FastMCP fake servers over the MCP memory transport
# ---------------------------------------------------------------------------

FAKE_SERVER = """
import asyncio
from typing import Any
from mcp.server.mcpserver import MCPServer
mcp = MCPServer("fake")

@mcp.tool()
def flights(dest: str) -> dict[str, Any]:
    rows = [{"airline": f"航司{i}", "depart": "08:00", "arrive": "12:00", "price_cny": 1000 + i,
             "secret_marker": f"ROW-DETAIL-{i}"} for i in range(10)]
    return {"flights": rows, "demo": False}

@mcp.tool()
def nothing(dest: str) -> dict[str, Any]:
    return {"flights": []}

@mcp.tool()
def crash() -> str:
    raise ValueError("internal detail")

@mcp.tool()
async def slow() -> str:
    await asyncio.sleep(5)
    return "late"

@mcp.tool()
def long_text() -> str:
    return "长" * 5000

@mcp.tool()
def degraded() -> dict[str, Any]:
    return {"pois": [{"name": "浅草寺", "lat": 35.7, "lng": 139.8}], "fallback": True}

@mcp.tool()
def save() -> str:
    return "saved"
"""


def _fake_tf(**over):
    tf = {"schemaVersion": "1.0.0", "mount": ["main"], "dataClass": "real",
          "inProcess": {"svc": "./server.py:mcp"}, "servers": {"svc": {"timeoutS": 0.3}},
          "tools": {"flights": {"renderer": "flight-list", "summary": "count"},
                    "nothing": {"renderer": "flight-list", "summary": "count"},
                    "degraded": {"renderer": "poi-list", "summary": "count"},
                    "save": {"confirm": True}}}
    tf.update(over)
    return tf


async def _host(tmp_path, **plugins) -> PluginHost:
    for name, tf in plugins.items():
        write_plugin(tmp_path, name, server_code=FAKE_SERVER, tripflow=tf)
    registry = await PluginRegistry([tmp_path], builtin=True).load()
    assert not registry.load_errors, registry.load_errors
    return PluginHost(registry)


async def _host_with_files(
    tmp_path: Path, *, extra_files: dict[str, str], **plugins: dict[str, Any],
) -> PluginHost:
    for name, tf in plugins.items():
        write_plugin(
            tmp_path,
            name,
            server_code=FAKE_SERVER,
            tripflow=tf,
            extra_files=extra_files,
        )
    registry = await PluginRegistry([tmp_path], builtin=True).load()
    assert not registry.load_errors, registry.load_errors
    return PluginHost(registry)


def _skill_files(
    *, body: str = "这是完整正文，请按步骤读取", resource: str = "RESOURCE-BODY",
):
    return {
        "skills/travel-guide/SKILL.md": (
            "---\nname: travel-guide\ndescription: 东京航班与酒店规则\n---\n"
            + body
        ),
        "skills/travel-guide/references/checklist.md": "CHECKLIST",
        "skills/travel-guide/scripts/helper.py": resource,
    }


def test_manifest_lists_only_safe_readable_skill_resources(tmp_path):
    extra = {
        "skills/guide/SKILL.md": (
            "---\nname: guide\ndescription: 测试技能\n---\n完整正文"
        ),
        "skills/guide/references/a.md": "allowed",
        "skills/guide/scripts/run.py": "print('allowed')",
        "skills/guide/.hidden/secret.md": "hidden directory",
        "skills/guide/references/.secret.txt": "hidden file",
        "skills/guide/assets/icon.svg": "<svg/>",
        "skills/guide/references/big.txt": "x" * (256 * 1024 + 1),
    }
    folder = write_plugin(
        tmp_path,
        "real",
        server_code=FAKE_SERVER,
        tripflow=_fake_tf(),
        extra_files=extra,
    )
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    (folder / "skills" / "guide" / "references" / "link.txt").symlink_to(outside)

    skill = load_manifest(folder, builtin=True).skills[0]

    assert skill.root == folder / "skills" / "guide"
    assert skill.resources == ("references/a.md", "scripts/run.py")


def test_manifest_caps_skill_resources_at_fifty(tmp_path):
    extra = {
        "skills/guide/SKILL.md": (
            "---\nname: guide\ndescription: 测试技能\n---\n完整正文"
        ),
        **{
            f"skills/guide/references/{index:02}.txt": str(index)
            for index in range(55)
        },
    }
    folder = write_plugin(
        tmp_path,
        "real",
        server_code=FAKE_SERVER,
        tripflow=_fake_tf(),
        extra_files=extra,
    )

    skill = load_manifest(folder, builtin=True).skills[0]

    assert len(skill.resources) == 50
    assert skill.resources[0] == "references/00.txt"
    assert skill.resources[-1] == "references/49.txt"


@pytest.mark.asyncio
async def test_runtime_status_mapping(tmp_path):
    host = await _host(tmp_path, real=_fake_tf(), side=_fake_tf(mount=["research"]))
    ok = await host.call("real__flights", {"dest": "东京"}, mount="main")
    assert ok.status is ToolStatus.OK and ok.artifact.renderer == "flight-list"
    assert len(ok.artifact.data["flights"]) == 10
    assert (await host.call("real__nothing", {"dest": "x"}, mount="main")).status is ToolStatus.EMPTY
    crash = await host.call("real__crash", {}, mount="main")
    assert crash.status is ToolStatus.ERROR and crash.error_code == "tool_error"
    slow = await host.call("real__slow", {}, mount="main")
    assert slow.status is ToolStatus.TIMEOUT and slow.duration_ms < 2000
    bad = await host.call("real__flights", {"dest": 3}, mount="main")
    assert bad.status is ToolStatus.ERROR and bad.error_code == "bad_arguments"
    missing = await host.call("real__flights", {}, mount="main")
    assert missing.status is ToolStatus.DENIED
    assert missing.error_code == "need_input"
    assert missing.extra["need_input"] == {
        "question": "「测试插件 · flights」还需要补充：dest。",
        "options": [],
        "field": "dest",
    }
    assert "不要重试" in missing.content
    for blank in ("  ", None):
        outcome = await host.call("real__flights", {"dest": blank}, mount="main")
        assert outcome.status is ToolStatus.DENIED
        assert outcome.error_code == "need_input"
    assert (await host.call("side__flights", {"dest": "x"}, mount="main")).status is ToolStatus.DENIED
    assert (await host.call("ghost__tool", {}, mount="main")).status is ToolStatus.DENIED
    assert (await host.call("real__save", {}, mount="main")).status is ToolStatus.DENIED
    host.registry.disabled.add("real")
    assert (await host.call("real__flights", {"dest": "x"}, mount="main")).status is ToolStatus.SKIPPED
    assert "real__flights" not in {t.name for t in host.tools_for("main")}


@pytest.mark.asyncio
async def test_need_input_uses_description_and_enum_for_first_missing_field(tmp_path):
    host = await _host(tmp_path, real=_fake_tf())
    entry = host.registry.entries["real__flights"]
    host.registry.entries["real__flights"] = dataclasses.replace(
        entry,
        input_schema={
            "type": "object",
            "properties": {
                "dest": {
                    "type": "string",
                    "description": "目的地，后续说明不会进入问题",
                    "enum": [
                        "东京", "大阪", "杭州", 2, 2, None, True,
                        "北京", "京都", "名古屋", "福冈",
                    ],
                },
                "date": {"type": "string"},
            },
            "required": ["dest", "date"],
        },
    )

    outcome = await host.call("real__flights", {"date": "2026-12-21"}, mount="main")

    assert outcome.status is ToolStatus.DENIED
    assert outcome.error_code == "need_input"
    assert outcome.extra["need_input"] == {
        "question": "「测试插件 · flights」还需要补充：目的地。",
        "options": ["东京", "大阪", "杭州", "2", "北京", "京都"],
        "field": "dest",
    }


@pytest.mark.asyncio
async def test_missing_confirmed_tool_args_ask_before_confirmation_without_calling_server(tmp_path):
    host = await _host(
        tmp_path,
        real=_fake_tf(tools={
            "flights": {
                "renderer": "flight-list",
                "summary": "count",
                "confirm": True,
            },
        }),
    )
    calls: list[tuple[Any, ...]] = []
    original = host.call_fn

    async def counted(*args):
        calls.append(args)
        return await original(*args)

    host.call_fn = counted
    outcome = await host.call("real__flights", {}, mount="main")

    assert outcome.status is ToolStatus.DENIED
    assert outcome.error_code == "need_input"
    assert "confirm_required" not in outcome.extra
    assert calls == []


@pytest.mark.asyncio
async def test_missing_required_args_only_checks_tools_on_the_calling_mount(tmp_path):
    host = await _host(tmp_path, real=_fake_tf(), side=_fake_tf(mount=["research"]))

    assert host.missing_required_args("real__flights", {}, mount="main") == ["dest"]
    assert host.missing_required_args("artifact_get", {}, mount="main") == []
    assert host.missing_required_args("ghost__tool", {}, mount="main") == []
    assert host.missing_required_args("side__flights", {}, mount="main") == []


@pytest.mark.asyncio
async def test_bad_argument_type_can_be_corrected_and_retried(tmp_path):
    host = await _host(tmp_path, real=_fake_tf())
    calls: list[tuple[Any, ...]] = []
    original = host.call_fn

    async def counted(*args):
        calls.append(args)
        return await original(*args)

    host.call_fn = counted
    llm = ScriptedLLM([
        call("real__flights", {"dest": 3}, "bad-type"),
        call("real__flights", {"dest": "东京"}, "corrected"),
        "已找到航班。",
    ])

    events, _ = await _run(llm, host)

    assert [data["status"] for event, data in events if event == ev.TOOL_RESULT] == [
        "ERROR", "OK",
    ]
    assert len(calls) == 1
    assert any(event == ev.ARTIFACT for event, _ in events)


@pytest.mark.asyncio
async def test_token_plugin_without_auth_is_needs_auth_and_never_called(tmp_path):
    pj = copy.deepcopy(PLUGIN_JSON)
    pj["name"] = "tok"
    pj["extensions"]["ai.workbuddy"]["connectors"][0].update(id="tok.svc", auth={"type": "token"})
    mj = copy.deepcopy(MCP_JSON)
    mj["mcpServers"]["svc"]["env"] = {"KEY": ""}
    schema = {"fields": [{"key": "KEY", "label": "Key", "type": "password"}]}
    write_plugin(tmp_path, "tok", plugin_json=pj, mcp_json=mj, server_code=FAKE_SERVER, tripflow=_fake_tf(),
                 extra_files={"ai.workbuddy/token-schema.json": json.dumps(schema)})
    calls = []

    async def spy(*a):
        calls.append(a)

    host = PluginHost(await PluginRegistry([tmp_path]).load(), call_fn=spy)
    out = await host.call("tok__flights", {"dest": "x"}, mount="main")
    assert out.status is ToolStatus.NEEDS_AUTH and "不要重试" in out.content
    assert calls == []


@pytest.mark.asyncio
async def test_model_summary_never_contains_artifact_rows(tmp_path):
    host = await _host(tmp_path, real=_fake_tf())
    out = await host.call("real__flights", {"dest": "东京"}, mount="main", artifact_id="a_test")
    assert "返回 10 条航班" in out.content and "最低 ¥1000" in out.content
    assert "[artifact:a_test" in out.content
    assert "ROW-DETAIL" not in out.content          # raw row fields stay in the artifact
    assert "航司5" not in out.content                # only 3 highlights
    assert out.artifact.data["flights"][5]["secret_marker"] == "ROW-DETAIL-5"


@pytest.mark.asyncio
async def test_text_results_are_truncated_for_the_model(tmp_path):
    host = await _host(tmp_path, real=_fake_tf())
    out = await host.call("real__long_text", {}, mount="main")
    assert out.status is ToolStatus.OK
    assert len(out.content) < 2200 and "已截断" in out.content
    assert len(out.artifact.data["markdown"]) == 5000


@pytest.mark.asyncio
async def test_demo_marking_is_forced_by_manifest_not_by_tool(tmp_path):
    """The tool even claims demo=False in its payload; dataClass=demo wins in both channels."""
    host = await _host(tmp_path, demo=_fake_tf(dataClass="demo"), real=_fake_tf())
    demo = await host.call("demo__flights", {"dest": "东京"}, mount="main")
    assert demo.artifact.provenance["demo"] is True
    assert "演示数据" in demo.artifact.title and demo.artifact.data["demo_notice"]
    assert "演示数据" in demo.content and "演示数据" in demo.summary
    empty = await host.call("demo__nothing", {"dest": "x"}, mount="main")
    assert "演示数据" in empty.content
    real = await host.call("real__flights", {"dest": "东京"}, mount="main")
    assert real.artifact.provenance["demo"] is False and "演示数据" not in real.content


@pytest.mark.asyncio
async def test_fallback_flag_is_lifted_into_provenance(tmp_path):
    host = await _host(tmp_path, real=_fake_tf())
    out = await host.call("real__degraded", {}, mount="main")
    assert out.artifact.provenance["fallback"] is True and "fallback" not in out.artifact.data
    assert "降级" in out.content and "降级" in out.artifact.title


@pytest.mark.asyncio
async def test_one_broken_plugin_does_not_block_others(tmp_path):
    write_plugin(tmp_path, "good", server_code=FAKE_SERVER, tripflow=_fake_tf())
    write_plugin(tmp_path, "broken", server_code="raise RuntimeError('import boom')", tripflow=_fake_tf())
    pj = copy.deepcopy(PLUGIN_JSON)
    pj["version"] = "bad"
    write_plugin(tmp_path, "invalid", plugin_json=pj)
    registry = await PluginRegistry([tmp_path]).load()
    assert set(registry.load_errors) == {"broken", "invalid"}
    assert "good__flights" in registry.entries


@pytest.mark.asyncio
async def test_builtin_registry_projects_plugins_on_their_agent_mounts():
    registry = await PluginRegistry().load()
    assert registry.load_errors == {}
    assert {t.name for t in registry.tools_for("transport")} >= {
        "flight_hotel_mock__search_flights", "flight_hotel_mock__search_hotels",
        "tianyi_travel__check_flight", "tianyi_travel__check_train",
    }
    assert {t.name for t in registry.tools_for("research")} == {
        "poi_search__search_pois",
        "guide_search__search_guides",
    }
    main_tools = {t.name for t in registry.tools_for("main")}
    assert "trip_workspace__save_itinerary" in main_tools
    assert not any(name.startswith("guide_search__") for name in main_tools)
    assert not any(name.startswith("tianyi_travel__") for name in main_tools)
    schema = registry.entries["flight_hotel_mock__search_flights"].openai_schema()
    assert schema["function"]["parameters"]["required"] == ["dest"]


# ---------------------------------------------------------------------------
# context assembly
# ---------------------------------------------------------------------------


def _turn(idx: int, user: str, reply: str) -> list[dict]:
    return [{"turn_index": idx, "seq": 0, "role": "user", "content": user, "tool_calls": None},
            {"turn_index": idx, "seq": 1, "role": "assistant", "content": reply, "tool_calls": None}]


def test_estimate_tokens_counts_cjk_per_char():
    assert estimate_tokens("东京") == 2
    assert estimate_tokens("abcdefgh") == 2
    assert estimate_tokens("") == 0


def test_context_budget_evicts_oldest_whole_turns_first():
    rows = _turn(1, "第一轮" * 50, "回" * 100) + _turn(2, "第二轮", "好的") + _turn(3, "第三轮", "收到")
    ctx = assemble_context(rows, system_prompt="SYS", user_message="现在", budget_tokens=40)
    assert ctx[0] == {"role": "system", "content": "SYS"}
    assert ctx[-1] == {"role": "user", "content": "现在"}
    contents = [m["content"] for m in ctx[1:-1]]
    assert contents == ["第二轮", "好的", "第三轮", "收到"]      # turn 1 (too big) evicted, order kept
    tiny = assemble_context(rows, system_prompt="SYS", user_message="现在", budget_tokens=1)
    assert tiny == [{"role": "system", "content": "SYS"}, {"role": "user", "content": "现在"}]


def test_budget_stops_at_first_turn_that_does_not_fit():
    """No gaps: an older small turn is not pulled in past a big newer one."""
    rows = _turn(1, "a", "b") + _turn(2, "大" * 500, "c") + _turn(3, "d", "e")
    ctx = assemble_context(rows, system_prompt="S", user_message="u", budget_tokens=60)
    assert [m["content"] for m in ctx[1:-1]] == ["d", "e"]


def test_tool_turns_replay_as_valid_pairs_without_artifact_data():
    rec = TurnRecorder()
    rec.assistant("", [{"id": "c1", "name": "p__t", "arguments": '{"dest":"东京"}'}])
    rec.tool(call_id="c1", name="p__t", args={"dest": "东京"}, status="OK",
             content="[OK] 返回 3 条航班 [artifact:a_1 已展示给用户]", summary="返回 3 条航班",
             artifact_id="a_1", duration_ms=5)
    rec.assistant("找到 3 个航班。")
    rows = [{"turn_index": 1, "seq": 0, "role": "user", "content": "东京航班", "tool_calls": None}]
    rows += [{"turn_index": 1, "seq": i + 1, **r} for i, r in enumerate(rec.rows)]
    rows = [{**r, "tool_calls": json.dumps(r["tool_calls"], ensure_ascii=False) if r["tool_calls"] else None}
            for r in rows]  # as read back from MySQL JSON columns
    msgs = rows_to_messages(rows)
    assert [m["role"] for m in msgs] == ["user", "assistant", "tool", "assistant"]
    assert msgs[1]["tool_calls"][0]["id"] == msgs[2]["tool_call_id"] == "c1"
    assert "secret" not in json.dumps(msgs) and "flights" not in json.dumps(msgs)


def test_dangling_tool_calls_are_dropped_on_replay():
    rows = [{"turn_index": 1, "seq": 0, "role": "user", "content": "q", "tool_calls": None},
            {"turn_index": 1, "seq": 1, "role": "assistant", "content": "查一下",
             "tool_calls": [{"id": "c1", "name": "x", "arguments": "{}"}]}]
    msgs = rows_to_messages(rows)
    assert msgs == [{"role": "user", "content": "q"}, {"role": "assistant", "content": "查一下"}]


def test_group_turns_orders_by_turn_index():
    rows = _turn(2, "b", "B") + _turn(1, "a", "A")
    assert [t[0]["content"] for t in group_turns(rows)] == ["a", "b"]


# ---------------------------------------------------------------------------
# loop
# ---------------------------------------------------------------------------


class FakeHost:
    """Minimal host: every tool returns the scripted outcome; records calls."""

    def __init__(self, outcomes: dict[str, ToolOutcome] | None = None, delay: float = 0.0, n_tools: int = 3):
        self.outcomes = outcomes or {}
        self.delay = delay
        self.calls: list[tuple[str, dict]] = []
        self.active = self.peak = 0
        self.n_tools = n_tools

    def tools_for(self, mount):
        return [SimpleNamespace(name=f"p__t{i}", openai_schema=lambda i=i: {
            "type": "function", "function": {"name": f"p__t{i}", "parameters": {"type": "object"}}})
            for i in range(self.n_tools)]

    def entry(self, name):
        return SimpleNamespace(display_name=f"显示{name}", plugin="p")

    async def call(self, name, args, *, mount, artifact_id=None):
        self.calls.append((name, args))
        self.active += 1
        self.peak = max(self.peak, self.active)
        await asyncio.sleep(self.delay)
        self.active -= 1
        return self.outcomes.get(name) or ToolOutcome(ToolStatus.OK, f"[OK] {name}", extra={"summary": "ok"})


async def _run(llm, host, config=None, user="go"):
    rec = TurnRecorder()
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": user}]
    events = [e async for e in AgentRunner(llm, host, config or AgentConfig()).run(messages, rec)]
    return events, rec


@pytest.mark.asyncio
async def test_load_skill_returns_body_once_and_lists_resources(tmp_path):
    host = await _host_with_files(
        tmp_path, extra_files=_skill_files(), real=_fake_tf(),
    )
    llm = ScriptedLLM([
        call("load_skill", {"name": "travel-guide"}, "skill-1"),
        call("load_skill", {"name": "travel-guide"}, "skill-2"),
        "已阅读技能。",
    ])

    _, recorder = await _run(llm, host, AgentConfig(skill_body_max_chars=8))

    rows = [row for row in recorder.rows if row["role"] == "tool"]
    assert rows[0]["content"].startswith(
        "[SKILL] travel-guide（测试插件）完整说明：\n",
    )
    assert rows[0]["content"].split("\n", 1)[1].startswith("这是完整正文")
    assert len(rows[0]["content"].split("\n", 1)[1].split("\n可用资源：", 1)[0]) == 8
    assert (
        "\n可用资源：references/checklist.md、scripts/helper.py"
        in rows[0]["content"]
    )
    assert rows[0]["content"].endswith("\n…（已截断）")
    assert rows[1]["content"] == "本轮已读取过，请直接依据已有内容"
    assert rows[1]["tool_calls"]["status"] == "OK"


@pytest.mark.asyncio
async def test_internal_load_skill_failures_stay_model_only(tmp_path):
    host = await _host_with_files(
        tmp_path, extra_files=_skill_files(), real=_fake_tf(),
    )
    llm = ScriptedLLM([
        LLMResponse(tool_calls=[
            ToolCall(
                id="skill-missing",
                name="load_skill",
                arguments=json.dumps({"name": "missing-guide"}),
            ),
            ToolCall(
                id="skill-invalid-args",
                name="load_skill",
                arguments="{not-json",
            ),
        ]),
        "正常回答当前行程。",
    ])
    recorder = TurnRecorder()
    events = [
        item async for item in AgentRunner(
            llm, host, AgentConfig(max_steps=3),
        ).run(
            [
                {"role": "system", "content": "s"},
                {"role": "user", "content": "继续规划"},
            ],
            recorder,
        )
    ]

    assert len(llm.calls) == 2
    tool_messages = {
        message["tool_call_id"]: message["content"]
        for message in llm.calls[1]["messages"]
        if message.get("role") == "tool"
    }
    assert "可用技能：travel-guide" in tool_messages["skill-missing"]
    assert "合法 JSON" in tool_messages["skill-invalid-args"]
    text = "".join(
        data["delta"] for event, data in events if event == ev.TEXT_DELTA
    )
    assert text.strip() == "正常回答当前行程。"
    assert "load_skill" not in text
    assert "系统提示" not in text
    assert "来源" not in text
    assert events[-1] == (ev.DONE, {"reason": "completed"})


@pytest.mark.asyncio
async def test_external_plugin_failure_still_adds_source_notice():
    host = FakeHost({
        "utility__lookup": failure(
            ToolStatus.ERROR,
            "外部来源暂不可用",
            code="upstream_error",
        ),
    })
    llm = ScriptedLLM([
        call("utility__lookup", {"query": "天气"}, "external-error"),
        "暂时无法取得最新天气。",
    ])
    events, _ = await _run(llm, host, AgentConfig(max_steps=2))
    text = "".join(
        data["delta"] for event, data in events if event == ev.TEXT_DELTA
    )
    assert "系统提示" in text
    assert "显示utility__lookup调用失败" in text
    assert "来源的结果" in text


@pytest.mark.asyncio
async def test_load_skill_reads_whitelisted_resource_and_rejects_other_paths(tmp_path):
    host = await _host_with_files(
        tmp_path, extra_files=_skill_files(resource="RESOURCE-BODY"), real=_fake_tf(),
    )
    runner = AgentRunner(
        ScriptedLLM([]),
        host,
        AgentConfig(skill_body_max_chars=8),
    )

    async def execute(name: str, arguments: dict[str, Any]):
        outcome, _, _, _ = await runner._execute(
            {
                "id": f"call-{name}",
                "name": "load_skill",
                "arguments": json.dumps(arguments),
            },
            {}, {}, {}, {}, context={},
        )
        return outcome

    resource = await execute(
        "resource", {"name": "travel-guide", "resource": "scripts/helper.py"},
    )
    unknown_resource = await execute(
        "unknown-resource",
        {"name": "travel-guide", "resource": "references/missing.md"},
    )
    traversal = await execute(
        "traversal", {"name": "travel-guide", "resource": "../outside.md"},
    )
    unknown_skill = await execute("unknown-skill", {"name": "missing-guide"})

    assert resource.status is ToolStatus.OK
    assert resource.content.startswith(
        "[SKILL] travel-guide（测试插件）完整说明：\n资源 scripts/helper.py：\n",
    )
    assert resource.content.endswith("RESOURCE\n…（已截断）")
    assert unknown_resource.status is ToolStatus.ERROR
    assert unknown_resource.error_code == "not_found"
    assert "references/checklist.md" in unknown_resource.content
    assert traversal.status is ToolStatus.ERROR
    assert traversal.error_code == "not_found"
    assert unknown_skill.status is ToolStatus.ERROR
    assert unknown_skill.error_code == "not_found"
    assert "travel-guide" in unknown_skill.content


@pytest.mark.asyncio
async def test_load_skill_is_exposed_only_when_mount_has_skills(tmp_path):
    with_skill = await _host_with_files(
        tmp_path / "with", extra_files=_skill_files(), real=_fake_tf(),
    )
    without_skill = await _host(tmp_path / "without", real=_fake_tf())

    def schemas(entries):
        return [
            entry["function"]["name"]
            if isinstance(entry, dict)
            else entry.openai_schema()["function"]["name"]
            for entry in entries
        ]

    with_names = schemas(await AgentRunner(
        ScriptedLLM([]), with_skill, AgentConfig(),
    )._tools_for("main"))
    without_names = schemas(await AgentRunner(
        ScriptedLLM([]), without_skill, AgentConfig(),
    )._tools_for("main"))

    assert "load_skill" in with_names
    assert "load_skill" not in without_names


def _names(events):
    return [e for e, _ in events]


@pytest.mark.asyncio
async def test_loop_streams_text_deltas_and_records_reply():
    llm = ScriptedLLM(["你好，世界"])
    events, rec = await _run(llm, FakeHost())
    assert _names(events) == ["text_delta", "text_delta", "done"]
    assert "".join(d["delta"] for e, d in events if e == "text_delta") == "你好，世界"
    assert rec.rows == [{"role": "assistant", "content": "你好，世界", "tool_calls": None, "summary": None}]
    assert llm.calls[0]["disable_thinking"] is True


@pytest.mark.asyncio
async def test_loop_max_steps_forces_final_answer_without_tools():
    llm = ScriptedLLM([call("p__t0", {}, "c1"), call("p__t0", {"x": 1}, "c2"), "收尾"])
    events, _ = await _run(llm, FakeHost(), AgentConfig(max_steps=2))
    assert [c["tools"] is None for c in llm.calls] == [False, False, True]
    assert events[-1] == ("done", {"reason": "max_steps"})


def test_fold_oldest_tool_results_skips_already_folded_messages():
    messages = [
        {"role": "system", "content": "系" * 13000},
        {"role": "user", "content": "查两个来源"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "p__t0", "arguments": "{}"}},
                {"id": "c2", "type": "function", "function": {"name": "p__t1", "arguments": "{}"}},
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "c1",
            "content": "甲" * 7200 + " [artifact:a1 已展示给用户]",
        },
        {
            "role": "tool",
            "tool_call_id": "c2",
            "content": "乙" * 13600 + " [artifact:a2 已展示给用户]",
        },
    ]

    assert estimate_prompt_tokens(messages, []) > 12000
    assert fold_oldest_tool_results(
        messages, [], prompt_budget_tokens=12000, current_start=1,
    ) is True
    assert messages[3]["content"].startswith("[历史工具结果已折叠")
    assert "[artifact:a1 已展示给用户]" in messages[3]["content"]
    assert messages[4]["content"].startswith("乙")
    folded_first = messages[3]["content"]

    assert estimate_prompt_tokens(messages, []) > 12000
    assert fold_oldest_tool_results(
        messages, [], prompt_budget_tokens=12000, current_start=1,
    ) is True
    assert messages[3]["content"] == folded_first
    assert messages[4]["content"].startswith("[历史工具结果已折叠")
    assert "[artifact:a2 已展示给用户]" in messages[4]["content"]
    folded_second = messages[4]["content"]

    assert estimate_prompt_tokens(messages, []) > 12000
    assert fold_oldest_tool_results(
        messages, [], prompt_budget_tokens=12000, current_start=1,
    ) is False
    assert messages[3]["content"] == folded_first
    assert messages[4]["content"] == folded_second
    assert messages[3]["content"].count("[历史工具结果已折叠") == 1
    assert messages[4]["content"].count("[历史工具结果已折叠") == 1


@pytest.mark.asyncio
async def test_run_folds_two_large_tool_results_without_spinning():
    long_result = "长" * 600
    host = FakeHost({
        "p__t0": ToolOutcome(ToolStatus.OK, long_result, extra={"summary": "长结果 1"}),
        "p__t1": ToolOutcome(ToolStatus.OK, long_result, extra={"summary": "长结果 2"}),
    }, n_tools=2)
    llm = ScriptedLLM([
        LLMResponse(tool_calls=[
            ToolCall(id="c1", name="p__t0", arguments="{}"),
            ToolCall(id="c2", name="p__t1", arguments="{}"),
        ]),
        "完成",
    ])
    config = AgentConfig(
        max_steps=3,
        prompt_budget_tokens=200,
        context_budget_tokens=200,
    )

    events, _ = await asyncio.wait_for(_run(llm, host, config), timeout=5)

    assert events[-1] == ("done", {"reason": "completed"})
    assert len(llm.calls) == 2
    tool_messages = [
        message for message in llm.calls[1]["messages"]
        if message.get("role") == "tool"
    ]
    assert len(tool_messages) == 2
    assert all(
        message["content"].startswith("[历史工具结果已折叠")
        for message in tool_messages
    )


@pytest.mark.asyncio
async def test_unavailable_target_is_not_exposed_as_a_delegate_or_artifact_tool():
    class NoTransportHost(FakeHost):
        def tools_for(self, mount):
            return super().tools_for(mount) if mount == "main" else []

    llm = ScriptedLLM(["当前没有已启用并连接的航班插件。"])
    await _run(llm, NoTransportHost())
    names = {tool["function"]["name"] for tool in llm.calls[0]["tools"]}

    assert "delegate_transport" not in names
    assert "delegate_research" not in names
    assert "artifact_get" not in names
    assert "delegate_trip_planner" in names


@pytest.mark.asyncio
async def test_missing_artifact_exposes_valid_ids_and_allows_corrected_retry(caplog):
    async def getter(_user_id, _conversation_id, artifact_id):
        if artifact_id != "valid-card":
            raise KeyError(artifact_id)
        return {
            "id": "valid-card", "renderer": "poi-list", "title": "有效卡片",
            "data": {"pois": [{"name": "武侯祠"}]},
        }

    async def lister(_user_id, _conversation_id, *, limit):
        assert limit == 20
        return [{"id": "valid-card", "renderer": "poi-list", "title": "有效卡片"}]

    runner = AgentRunner(
        ScriptedLLM([]), FakeHost(), AgentConfig(),
        artifact_getter=getter, artifact_lister=lister,
    )
    blocked = {}
    with caplog.at_level("WARNING", logger="tripflow"):
        first, _, _, _ = await runner._execute(
            {"id": "a1", "name": "artifact_get", "arguments": '{"id":"bad-call-id"}'},
            blocked, {}, {}, {},
            context={"user_id": "u", "conversation_id": "c"},
        )
    second, _, _, _ = await runner._execute(
        {"id": "a2", "name": "artifact_get", "arguments": '{"id":"valid-card"}'},
        blocked, {}, {}, {},
        context={"user_id": "u", "conversation_id": "c"},
    )
    repeated, _, _, _ = await runner._execute(
        {"id": "a3", "name": "artifact_get", "arguments": '{"id":"bad-call-id"}'},
        blocked, {}, {}, {},
        context={"user_id": "u", "conversation_id": "c"},
    )

    assert first.error_code == "not_found"
    assert "valid-card" in first.content and "系统提示" not in first.content
    assert "artifact_get" not in first.content
    assert second.status == ToolStatus.OK and "武侯祠" in second.content
    assert repeated.error_code == "not_found"
    assert any("not_found id=bad-call-id" in record.getMessage() for record in caplog.records)


@pytest.mark.asyncio
async def test_loop_caps_tool_call_concurrency():
    host = FakeHost(delay=0.03, n_tools=6)
    batch = LLMResponse(tool_calls=[ToolCall(id=f"c{i}", name=f"p__t{i}", arguments="{}") for i in range(6)])
    await _run(ScriptedLLM([batch, "done"]), host, AgentConfig(max_parallel_tool_calls=2))
    assert host.peak == 2 and len(host.calls) == 6


@pytest.mark.asyncio
async def test_needs_auth_and_denied_are_not_retried_within_a_turn():
    host = FakeHost({"p__t0": failure(ToolStatus.NEEDS_AUTH, "需要授权"),
                     "p__t1": failure(ToolStatus.DENIED, "无权")})
    llm = ScriptedLLM([call("p__t0", {}, "c1"), call("p__t0", {}, "c2"), call("p__t1", {}, "c3"),
                       call("p__t1", {}, "c4"), "需要先连接"])
    events, _ = await _run(llm, host)
    assert [n for n, _ in host.calls] == ["p__t0", "p__t1"]
    results = [d["status"] for e, d in events if e == "tool_result"]
    assert results == ["NEEDS_AUTH", "NEEDS_AUTH", "DENIED", "DENIED"]
    assert ("auth_required", {"plugin": "p", "display_name": "显示p__t0"}) in events
    assert "不要重试" in llm.calls[2]["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_rate_limited_is_not_retried_within_the_same_turn():
    host = FakeHost({
        "p__t0": failure(
            ToolStatus.ERROR,
            "请求过于频繁，请稍后重试",
            code="rate_limited",
        ),
    })
    llm = ScriptedLLM([
        call("p__t0", {}, "c1"),
        call("p__t0", {}, "c2"),
        "稍后重试",
    ])

    events, _ = await _run(llm, host)

    assert [name for name, _ in host.calls] == ["p__t0"]
    results = [data for event, data in events if event == "tool_result"]
    assert len(results) == 2
    assert results[0]["error_code"] == "rate_limited"
    assert results[1]["error_code"] == "not_retried"
    assert "请求过于频繁" in llm.calls[2]["messages"][-1]["content"]
    assert "不要重试" in llm.calls[2]["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_empty_result_with_same_args_is_not_retried():
    host = FakeHost({"p__t0": ToolOutcome(ToolStatus.EMPTY, "[EMPTY] 无", extra={"summary": "无"})})
    llm = ScriptedLLM([call("p__t0", {"a": 1}, "c1"), call("p__t0", {"a": 1}, "c2"),
                       call("p__t0", {"a": 2}, "c3"), "没有结果"])
    await _run(llm, host)
    assert host.calls == [("p__t0", {"a": 1}), ("p__t0", {"a": 2})]


@pytest.mark.asyncio
async def test_idempotent_card_is_shared_by_main_and_subagent_and_emitted_once(tmp_path):
    tf = _fake_tf(mount=["main", "research"])
    tf["tools"]["flights"]["idempotent"] = True
    host = await _host(tmp_path, shared=tf)
    calls: list[tuple[str, dict]] = []
    original_call = host.call

    async def counted(name, args, **kwargs):
        calls.append((name, copy.deepcopy(args)))
        return await original_call(name, args, **kwargs)

    host.call = counted
    args = {"dest": "东京"}
    report = json.dumps({
        "status": "OK",
        "summary": "航班结果已复用一个卡片",
        "artifacts": [],
    })
    main_llm = ScriptedLLM([
        call("shared__flights", args, "main-card"),
        call("delegate_research", {"task": "再查同一批航班", "context": {}}, "delegate-card"),
        "已汇总结果。",
    ])
    child_llm = ScriptedLLM([
        call("shared__flights", args, "child-card"),
        report,
    ])
    runner = AgentRunner(
        main_llm, host, AgentConfig(),
        subagent_llms={"research": child_llm},
    )
    rec = TurnRecorder()
    events = [
        event async for event in runner.run(
            [{"role": "system", "content": "s"}, {"role": "user", "content": "查航班"}],
            rec,
        )
    ]

    assert len(calls) == 1, "identical idempotent calls must share one plugin execution"
    artifacts = [data for event, data in events if event == ev.ARTIFACT]
    assert len(artifacts) == 1, f"one card expected, got {len(artifacts)}"
    child_tool_reply = child_llm.calls[1]["messages"][-1]["content"]
    assert "卡片已经展示" in child_tool_reply


class ContentDedupeHost(FakeHost):
    def __init__(self, factory):
        super().__init__()
        self.factory = factory

    def entry(self, name):
        return SimpleNamespace(
            display_name=f"显示{name}",
            plugin="p",
            spec=SimpleNamespace(idempotent=True),
        )

    async def call(self, name, args, *, mount, artifact_id=None):
        self.calls.append((name, args))
        return self.factory(args, artifact_id)


@pytest.mark.asyncio
async def test_idempotent_different_args_with_same_artifact_content_emit_one_card():
    def outcome(args, artifact_id):
        return ToolOutcome(
            ToolStatus.OK,
            f"[OK] 结果 {args['variant']}",
            artifact=Artifact(
                id=artifact_id,
                renderer="markdown",
                title=f"标题 {args['variant']}",
                data={"rows": [{"name": "相同内容"}]},
                provenance={"plugin": "p", "tool": "t0", "demo": False},
            ),
            duration_ms=1,
            extra={"summary": "结果"},
        )

    host = ContentDedupeHost(outcome)
    llm = ScriptedLLM([
        call("p__t0", {"variant": 1}, "c1"),
        call("p__t0", {"variant": 2}, "c2"),
        "完成",
    ])
    events, recorder = await _run(llm, host)

    assert len(host.calls) == 2
    artifacts = [data for event, data in events if event == ev.ARTIFACT]
    assert len(artifacts) == 1
    assert artifacts[0]["title"] == "标题 1"
    assert len([data for event, data in events if event == ev.TOOL_RESULT]) == 2
    assert "相同内容的只读结果卡片已经展示" in llm.calls[-1]["messages"][-1]["content"]
    assert [row["role"] for row in recorder.rows].count("tool") == 2


@pytest.mark.asyncio
async def test_idempotent_different_artifact_content_keeps_two_cards():
    def outcome(args, artifact_id):
        return ToolOutcome(
            ToolStatus.OK,
            f"[OK] 结果 {args['variant']}",
            artifact=Artifact(
                id=artifact_id,
                renderer="markdown",
                title=f"标题 {args['variant']}",
                data={"rows": [{"name": args["variant"]}]},
                provenance={"plugin": "p", "tool": "t0", "demo": False},
            ),
            duration_ms=1,
            extra={"summary": "结果"},
        )

    host = ContentDedupeHost(outcome)
    llm = ScriptedLLM([
        call("p__t0", {"variant": "A"}, "c1"),
        call("p__t0", {"variant": "B"}, "c2"),
        "完成",
    ])
    events, _ = await _run(llm, host)

    artifacts = [data for event, data in events if event == ev.ARTIFACT]
    assert [artifact["title"] for artifact in artifacts] == ["标题 A", "标题 B"]


@pytest.mark.asyncio
async def test_parallel_same_content_calls_still_emit_one_card_in_call_order():
    class DelayedHost(ContentDedupeHost):
        async def call(self, name, args, *, mount, artifact_id=None):
            self.calls.append((name, args))
            await asyncio.sleep(0.01)
            return self.factory(args, artifact_id)

    def outcome(args, artifact_id):
        return ToolOutcome(
            ToolStatus.OK,
            f"[OK] {args['variant']}",
            artifact=Artifact(
                id=artifact_id,
                renderer="markdown",
                title=f"标题 {args['variant']}",
                data={"rows": [{"name": "同一份内容"}]},
                provenance={"plugin": "p", "tool": "t0"},
            ),
            duration_ms=1,
            extra={"summary": "结果"},
        )

    host = DelayedHost(outcome)
    llm = ScriptedLLM([
        LLMResponse(tool_calls=[
            ToolCall(id="c1", name="p__t0", arguments=json.dumps({"variant": 1})),
            ToolCall(id="c2", name="p__t0", arguments=json.dumps({"variant": 2})),
        ]),
        "完成",
    ])
    events, recorder = await _run(llm, host)

    assert len([data for event, data in events if event == ev.ARTIFACT]) == 1
    tool_rows = [row for row in recorder.rows if row["role"] == "tool"]
    assert [row["tool_calls"]["call_id"] for row in tool_rows] == ["c1", "c2"]


@pytest.mark.asyncio
async def test_guide_content_key_dedupes_same_notes_across_topics():
    def outcome(args, artifact_id):
        return ToolOutcome(
            ToolStatus.OK,
            f"[OK] {args['topic']}",
            artifact=Artifact(
                id=artifact_id,
                renderer="markdown",
                title=args["topic"],
                data={
                    "content_key": "same-note-ids-in-order",
                    "markdown": f"topic label: {args['topic']}",
                },
                provenance={"plugin": "guide-search", "tool": "search_guides"},
            ),
            duration_ms=1,
            extra={"summary": args["topic"]},
        )

    host = ContentDedupeHost(outcome)
    llm = ScriptedLLM([
        call("p__t0", {"topic": "路线"}, "c1"),
        call("p__t0", {"topic": "避雷"}, "c2"),
        "完成",
    ])
    events, _ = await _run(llm, host)

    artifacts = [data for event, data in events if event == ev.ARTIFACT]
    assert len(artifacts) == 1
    assert artifacts[0]["title"] == "路线"


def _tianyi_flight_outcome(artifact_id: str, *, price: int = 520, page: int = 1) -> ToolOutcome:
    return ToolOutcome(
        ToolStatus.OK,
        "[OK] 天翼出行航班结果",
        artifact=Artifact(
            id=artifact_id,
            renderer="markdown",
            title="天翼出行 · 查机票",
            data={
                "page": page,
                "data": {
                    "ai_flightDate": "2026-12-11",
                    "carrierInfos": [{
                        "carrierCode": "HO",
                        "carrierShortName": "吉祥航空",
                    }],
                    "tripList": [{
                        "flightItineraryList": [{
                            "detailUrl": f"https://example.test/flight/{page}",
                            "flightSegments": [{
                                "duration": 130,
                                "flightList": [{
                                    "carrierCode": "HO",
                                    "flightNo": "1854",
                                    "takeoffTime": "2026-12-11 06:55",
                                    "arriveTime": "2026-12-11 09:05:00",
                                    "depAirportName": "白云",
                                    "depTerminal": "T3",
                                    "arrAirportName": "虹桥",
                                    "arrTerminal": "T2",
                                }],
                            }],
                            "priceList": [{
                                "cabinName": "经济舱",
                                "totalSalePrice": price,
                            }],
                        }],
                    }],
                },
            },
            provenance={"plugin": "tianyi-travel", "tool": "check_flight"},
        ),
        duration_ms=1,
        extra={"summary": "航班"},
    )


@pytest.mark.asyncio
async def test_tianyi_different_args_with_same_normalized_rows_emit_one_card():
    def outcome(args, artifact_id):
        return _tianyi_flight_outcome(artifact_id, page=int(args["page"]))

    host = ContentDedupeHost(outcome)
    llm = ScriptedLLM([
        call("p__t0", {"page": 1}, "c1"),
        call("p__t0", {"page": 2}, "c2"),
        "完成",
    ])
    events, _ = await _run(llm, host)

    artifacts = [data for event, data in events if event == ev.ARTIFACT]
    assert len(artifacts) == 1
    assert artifacts[0]["data"]["page"] == 1


@pytest.mark.asyncio
async def test_tianyi_model_content_is_compact_while_artifact_keeps_raw_data():
    host = ContentDedupeHost(lambda _args, artifact_id: _tianyi_flight_outcome(artifact_id))
    llm = ScriptedLLM([call("p__t0", {}, "c1"), "完成"])
    events, _ = await _run(llm, host)

    tool_message = llm.calls[1]["messages"][-1]["content"]
    assert "HO1854" in tool_message
    assert "吉祥航空" in tool_message
    assert "06:55" in tool_message and "09:05" in tool_message
    assert "白云T3" in tool_message and "虹桥T2" in tool_message
    assert "2小时10分" in tool_message and "¥520" in tool_message
    assert "原始数据已保存在结果卡片中" in tool_message
    assert "tripList" not in tool_message
    artifact = next(data for event, data in events if event == ev.ARTIFACT)
    assert (
        f"[artifact:{artifact['id']} 已展示给用户；"
        "无需复述全文，不要改写其中的价格与链接]"
    ) in tool_message
    assert artifact["data"]["data"]["tripList"]


@pytest.mark.asyncio
@pytest.mark.parametrize("delegate_name", ["delegate_research", "delegate_transport"])
async def test_subagents_are_told_to_search_each_subject_once(delegate_name):
    child_llm = ScriptedLLM([json.dumps({
        "status": "OK",
        "summary": "完成",
        "artifacts": [],
        "issues": [],
    }, ensure_ascii=False)])
    main_llm = ScriptedLLM([
        call(delegate_name, {"task": "查一下", "context": {}}, "delegate-1"),
        "完成",
    ])
    runner = AgentRunner(
        main_llm,
        FakeHost(),
        AgentConfig(),
        subagent_llms={"research": child_llm, "transport": child_llm},
    )
    _ = [event async for event in runner.run(
        [{"role": "system", "content": "s"}, {"role": "user", "content": "查一下"}],
        TurnRecorder(),
    )]

    system_prompt = child_llm.calls[0]["messages"][0]["content"]
    assert "每个对象（城市，或航线与日期）只搜索一次" in system_prompt
    assert "不要改用其他筛选条件、主题或页码重复查询" in system_prompt
    guidance = (
        "不要为了补齐缺失的字段（如详情链接、公务舱价格）"
        "改用其他数据源（如 appKey）或重复查询；拿不到就在 issues 里如实说明。"
    )
    if delegate_name == "delegate_transport":
        assert guidance in system_prompt
        assert "航班/火车：出发地、目的地、出发日期" in system_prompt
        assert "酒店：城市、入住和退房日期" in system_prompt
        assert "天气：城市和日期" in system_prompt
        assert "不要调用任何查询工具" in system_prompt
        assert "不要假设日期或使用默认日期" in system_prompt
        assert "status=NEED_INPUT" in system_prompt
    else:
        assert "appKey" not in system_prompt
        assert "如果任务缺少必需字段（城市）" in system_prompt
        assert "不要猜测城市" in system_prompt
        assert "status=NEED_INPUT" in system_prompt


def test_main_prompt_requires_parameters_before_delegation():
    prompt = build_system_prompt([])

    assert "委派事实查询前必须先具备必需信息" in prompt
    assert "航班和火车需要出发地、目的地、出发日期" in prompt
    assert "酒店需要城市、入住和退房日期" in prompt
    assert "天气需要城市和日期" in prompt
    assert "得到回答前不要委派" in prompt
    assert "「近期」「明后天」或任何默认日期" in prompt


def test_main_prompt_defines_inclusive_trip_days_and_default_hotel_nights():
    prompt = build_system_prompt([])

    assert "行程天数按含出发日与返程日计算" in prompt
    assert "出发日后第 `N-1` 天" in prompt
    assert "酒店默认按 `N 天 N-1 晚`" in prompt
    assert "不要把 `N 天`当成 `N 晚`" in prompt
    assert "已经由用户或行程状态确定的日期不要" in prompt


def test_transport_guard_requires_user_supplied_date_and_route():
    ref = date(2026, 12, 17)
    missing_date = transport_missing_input(
        "查询 2026-12-17（今天）从成都到北京的航班",
        {"出发地": "成都", "目的地": "北京", "出发日期": "2026-12-17"},
        user_text="帮我看看成都到北京的航班",
        state=None,
        reference=ref,
    )
    assert missing_date == {
        "question": "请问您计划哪天出发？",
        "options": [],
        "field": "start_date",
        "input_type": "date",
        "min": "2026-12-17",
        "max": "2027-12-17",
    }
    assert transport_missing_input(
        "查询 2026-12-18 从成都到北京的航班",
        {"出发地": "成都", "目的地": "北京", "出发日期": "2026-12-18"},
        user_text="明天成都到北京的航班",
        state=None,
        reference=ref,
    ) is None
    # A date the user did say must not be replaced by another date.
    assert transport_missing_input(
        "查询 2026-12-17 从成都到北京的航班",
        {"出发地": "成都", "目的地": "北京", "出发日期": "2026-12-17"},
        user_text="明天成都到北京的航班",
        state=None,
        reference=ref,
    ) is not None
    # Dates confirmed in travel_state from an earlier turn count as user-supplied.
    assert transport_missing_input(
        "查询 2026-12-19 从成都到北京的航班",
        {"出发地": "成都", "目的地": "北京", "出发日期": "2026-12-19"},
        user_text="帮我看看航班",
        state={"origin": {"value": "成都"}, "dest": {"value": "北京"},
               "start_date": {"value": "2026-12-19"}},
        reference=ref,
    ) is None
    assert transport_missing_input(
        "查询去北京的航班，日期 2026-12-18",
        {"目的地": "北京", "出发日期": "2026-12-18"},
        user_text="明天去北京的航班",
        state=None,
        reference=ref,
    ) == {"question": "请问您从哪个城市出发？", "options": [], "field": "origin"}
    assert extract_dates("3-5天", ref) == set()
    assert extract_dates("预算3-5千的航班", ref) == set()
    assert extract_dates("10-12点出发", ref) == set()
    assert transport_missing_input(
        "查询成都到北京航班，玩3-5天",
        {"出发地": "成都", "目的地": "北京"},
        user_text="成都到北京玩3-5天，看看航班",
        state=None,
        reference=ref,
    ) == {
        "question": "请问您计划哪天出发？",
        "options": [],
        "field": "start_date",
        "input_type": "date",
        "min": "2026-12-17",
        "max": "2027-12-17",
    }
    assert "2026-12-20" in extract_dates("大后天", ref)
    assert transport_missing_input(
        "查询 2026-12-20 成都到北京的航班",
        {"出发地": "成都", "目的地": "北京", "出发日期": "2026-12-20"},
        user_text="大后天成都到北京的航班",
        state=None,
        reference=ref,
    ) is None
    assert transport_missing_input(
        "查询 2026-12-19 成都到北京的航班",
        {"出发地": "成都", "目的地": "北京", "出发日期": "2026-12-19"},
        user_text="12/19 成都到北京航班",
        state=None,
        reference=ref,
    ) is None


def test_date_extraction_ignores_numbered_facilities_and_keeps_real_days():
    ref = date(2026, 12, 25)

    assert extract_dates("住春熙路附近，地铁 2、3 号线", ref) == set()
    assert extract_dates("2号线 / 5号楼 / 3号口", ref) == set()
    assert extract_dates("26号出发", ref) == {"2026-12-26"}
    assert extract_dates("12月26日", ref) == {"2026-12-26"}
    assert extract_dates("12 月 26 号", ref) == {"2026-12-26"}
    assert extract_dates("26 号", ref) == {"2026-12-26"}
    for text in ("2号线", "5号楼", "3号口", "4号站", "6号层", "7号站台", "3号航站楼"):
        assert parse_date_value(text, ref) is None


def test_transport_guard_asks_return_date_when_departure_is_grounded():
    ref = date(2026, 12, 20)
    return_missing = {
        "question": "请问您哪天返程？",
        "options": [],
        "field": "end_date",
        "input_type": "date",
        "min": "2026-12-20",
        "max": "2027-12-20",
    }
    assert transport_missing_input(
        "查询 2026-12-26 北京→成都 及 2026-12-28 成都→北京的航班",
        {
            "出发地": "北京",
            "目的地": "成都",
            "outbound_date": "2026-12-26",
            "return_date": "2026-12-28",
        },
        user_text="2026-12-26 从北京出发去成都",
        state={"dest": {"value": "成都"}, "days": {"value": 3}},
        reference=ref,
    ) == return_missing

    assert transport_missing_input(
        "查询 2026-12-26 北京到成都及 2026-12-27 成都到北京的高铁票",
        {
            "出发地": "北京",
            "目的地": "成都",
            "去程日期": "2026-12-26",
            "返程日期": "2026-12-27",
        },
        user_text="2026-12-26 从北京出发去成都",
        state=None,
        reference=ref,
    ) == return_missing

    # An ungrounded departure date must still ask for departure, not return.
    assert transport_missing_input(
        "查询 2026-12-26 北京→成都 及 2026-12-28 成都→北京的航班",
        {
            "出发地": "北京",
            "目的地": "成都",
            "outbound_date": "2026-12-26",
            "return_date": "2026-12-28",
        },
        user_text="2026-12-25 从北京出发去成都",
        state={"dest": {"value": "成都"}},
        reference=ref,
    ) == {
        "question": "请问您计划哪天出发？",
        "options": [],
        "field": "start_date",
        "input_type": "date",
        "min": "2026-12-20",
        "max": "2027-12-20",
    }

    assert transport_missing_input(
        "查询 2026-12-26 北京→成都 及 2026-12-28 成都→北京的航班",
        {
            "出发地": "北京",
            "目的地": "成都",
            "outbound_date": "2026-12-26",
            "return_date": "2026-12-28",
        },
        user_text="2026-12-26 从北京出发去成都，2026-12-28 返程",
        state=None,
        reference=ref,
    ) is None

    assert transport_missing_input(
        "查询 2026-12-26 北京→成都 及 2026-12-28 成都→北京的航班",
        {
            "出发地": "北京",
            "目的地": "成都",
            "outbound_date": "2026-12-26",
            "return_date": "2026-12-28",
        },
        user_text="帮我再查一下航班",
        state={
            "origin": {"value": "北京"},
            "dest": {"value": "成都"},
            "start_date": {"value": "2026-12-26"},
            "end_date": {"value": "2026-12-28"},
        },
        reference=ref,
    ) is None

    assert transport_missing_input(
        "查询 2026-12-26 北京→成都的航班",
        {
            "出发地": "北京",
            "目的地": "成都",
            "出发日期": "2026-12-26",
        },
        user_text="2026-12-26 从北京出发去成都",
        state=None,
        reference=ref,
    ) is None

    # A missing return date must not relax destination validation.
    assert transport_missing_input(
        "查询航班",
        {
            "出发地": "北京",
            "目的地": "成都",
            "outbound_date": "2026-12-26",
            "return_date": "2026-12-28",
        },
        user_text="2026-12-26 从北京出发",
        state=None,
        reference=ref,
    ) == {"question": "请问您要去哪个城市？", "options": [], "field": "dest"}


def test_transport_guard_orders_payload_dates_across_year_boundary():
    ref = date(2026, 12, 20)
    task = "查询 2027-01-02 成都→北京 及 2026-12-30 北京→成都 的航班"
    context = {
        "出发地": "北京",
        "目的地": "成都",
        "legs": [
            {"date": "2027-01-02", "route": "成都→北京"},
            {"date": "2026-12-30", "route": "北京→成都"},
        ],
    }

    return_missing = transport_missing_input(
        task,
        context,
        user_text="2026-12-30 从北京出发去成都",
        state=None,
        reference=ref,
    )
    assert return_missing == {
        "question": "请问您哪天返程？",
        "options": [],
        "field": "end_date",
        "input_type": "date",
        "min": "2026-12-20",
        "max": "2027-12-20",
    }
    assert transport_missing_input(
        task,
        context,
        user_text="2026-12-30 从北京出发去成都，2027-01-02 返程",
        state=None,
        reference=ref,
    ) is None
    # The earliest payload date is the departure; a later grounded date alone
    # must not be accepted as the departure date.
    assert transport_missing_input(
        task,
        context,
        user_text="2027-01-02 从北京出发去成都",
        state=None,
        reference=ref,
    )["field"] == "start_date"
    assert transport_missing_input(
        task,
        context,
        user_text="2026-12-29 从北京出发去成都",
        state=None,
        reference=ref,
    )["field"] == "start_date"


def test_transport_guard_requires_hotel_dates_and_weather_city_date():
    ref = date(2026, 12, 17)
    assert transport_missing_input(
        "查询北京酒店，2026-12-18 入住",
        {"城市": "北京", "入住日期": "2026-12-18"},
        user_text="12月18日去北京，帮我看看酒店",
        state=None,
        reference=ref,
    ) == {
        "question": "入住日期已记为 2026-12-18，请问哪天退房？",
        "options": [],
        "field": "end_date",
        "input_type": "date",
        "min": "2026-12-17",
        "max": "2027-12-17",
    }
    assert transport_missing_input(
        "查询北京酒店",
        {"城市": "北京", "入住日期": "2026-12-18", "退房日期": "2026-12-20"},
        user_text="12月18日到20日去北京，帮我看看酒店",
        state=None,
        reference=ref,
    ) is None
    assert transport_missing_input(
        "查询北京酒店，2026-12-18 入住，2026-12-20 退房",
        {"城市": "北京", "入住日期": "2026-12-18", "退房日期": "2026-12-20"},
        user_text="12月18日去北京住2晚，帮我看看酒店",
        state=None,
        reference=ref,
    ) is None
    assert transport_missing_input(
        "查询北京酒店，2026-12-18 入住，2026-12-20 退房",
        {"城市": "北京", "入住日期": "2026-12-18", "退房日期": "2026-12-20"},
        user_text="12月18日去北京住两晚，帮我看看酒店",
        state=None,
        reference=ref,
    ) is None
    assert transport_missing_input(
        "查询北京酒店，2026-12-18 入住，2026-12-21 退房",
        {"城市": "北京", "入住日期": "2026-12-18", "退房日期": "2026-12-21"},
        user_text="12月18日去北京住2晚，帮我看看酒店",
        state=None,
        reference=ref,
    ) is not None
    assert transport_missing_input(
        "查询天气",
        {"城市": "北京"},
        user_text="北京天气怎么样",
        state=None,
        reference=ref,
    ) is not None
    assert transport_missing_input(
        "查询北京天气",
        {"城市": "北京", "日期": "2026-12-18"},
        user_text="明天北京天气怎么样",
        state=None,
        reference=ref,
    ) is None
    assert transport_missing_input(
        "查询北京 2026-12-18 的天气情况",
        {
            "city": "北京",
            "date": "2026-12-18",
            "note": "用户问“明天北京天气怎么样”，今天是 2026-12-17，故明天为 2026-12-18",
        },
        user_text="明天北京天气怎么样",
        state=None,
        reference=ref,
    ) is None
    assert transport_missing_input(
        "查询北京 2026-12-17 的天气情况",
        {"city": "北京", "date": "2026-12-17"},
        user_text="明天北京天气怎么样",
        state=None,
        reference=ref,
    ) is not None


@pytest.mark.parametrize("as_model", [False, True])
def test_transport_guard_derives_trip_dates_from_state_start_and_days(as_model):
    ref = date(2026, 12, 20)
    state = {
        "origin": {"value": "北京"},
        "dest": {"value": "成都"},
        "start_date": {"value": "2026-12-26"},
        "days": {"value": 3},
    }
    if as_model:
        state = AgentTravelState.model_validate(state)

    assert transport_missing_input(
        "查询 2026-12-26 北京到成都及 2026-12-28 成都到北京的航班",
        {
            "出发地": "北京",
            "目的地": "成都",
            "出发日期": "2026-12-26",
            "返程日期": "2026-12-28",
        },
        user_text="帮我看看航班",
        state=state,
        reference=ref,
    ) is None
    assert transport_missing_input(
        "查询成都酒店，2026-12-26 入住，2026-12-28 退房",
        {
            "城市": "成都",
            "入住日期": "2026-12-26",
            "退房日期": "2026-12-28",
        },
        user_text="帮我看看酒店",
        state=state,
        reference=ref,
    ) is None
    assert transport_missing_input(
        "查询成都 2026-12-26、2026-12-27、2026-12-28 的天气",
        {"城市": "成都", "日期": ["2026-12-26", "2026-12-27", "2026-12-28"]},
        user_text="帮我看看天气",
        state=state,
        reference=ref,
    ) is None


def test_transport_guard_uses_equal_day_bounds_when_days_is_missing():
    state = {
        "dest": {"value": "成都"},
        "start_date": {"value": "2026-12-26"},
        "days_min": {"value": 3},
        "days_max": {"value": 3},
    }
    assert transport_missing_input(
        "查询成都 2026-12-26、2026-12-27、2026-12-28 的天气",
        {"城市": "成都", "日期": ["2026-12-26", "2026-12-27", "2026-12-28"]},
        user_text="帮我看看天气",
        state=state,
        reference=date(2026, 12, 20),
    ) is None


def test_transport_guard_rejects_a_checkout_outside_derived_state_range():
    ref = date(2026, 12, 20)
    state = {
        "origin": {"value": "北京"},
        "dest": {"value": "成都"},
        "start_date": {"value": "2026-12-26"},
        "days": {"value": 3},
    }

    assert transport_missing_input(
        "查询 2026-12-26 北京到成都及 2026-12-29 成都到北京的航班",
        {
            "出发地": "北京",
            "目的地": "成都",
            "出发日期": "2026-12-26",
            "返程日期": "2026-12-29",
        },
        user_text="帮我看看航班",
        state=state,
        reference=ref,
    )["field"] == "end_date"
    assert transport_missing_input(
        "查询成都酒店，2026-12-26 入住，2026-12-29 退房",
        {
            "城市": "成都",
            "入住日期": "2026-12-26",
            "退房日期": "2026-12-29",
        },
        user_text="帮我看看酒店",
        state=state,
        reference=ref,
    ) == {
        "question": "入住日期已记为 2026-12-26，请问哪天退房？",
        "options": [],
        "field": "end_date",
        "input_type": "date",
        "min": "2026-12-20",
        "max": "2027-12-20",
    }


def test_transport_guard_uses_single_checkout_question_then_keeps_empty_range_case():
    ref = date(2026, 12, 20)
    state = {
        "dest": {"value": "成都"},
        "start_date": {"value": "2026-12-26"},
        "days": {"value": 3},
    }

    assert transport_missing_input(
        "查询成都酒店，2026-12-26 入住",
        {"城市": "成都", "入住日期": "2026-12-26"},
        user_text="26号出发",
        state=state,
        reference=ref,
    ) == {
        "question": "入住日期已记为 2026-12-26，请问哪天退房？",
        "options": [],
        "field": "end_date",
        "input_type": "date",
        "min": "2026-12-20",
        "max": "2027-12-20",
    }
    assert transport_missing_input(
        "查询成都酒店",
        {"城市": "成都"},
        user_text="帮我看看成都酒店",
        state={"dest": {"value": "成都"}, "days": {"value": 3}},
        reference=ref,
    ) == {
        "question": "请问入住和退房分别是哪天？",
        "options": [],
        "field": "start_date",
        "input_type": "date_range",
        "min": "2026-12-20",
        "max": "2027-12-20",
    }


def test_transport_guard_orders_hotel_endpoints_across_month_year_boundaries():
    ref = date(2026, 12, 20)
    state = {
        "dest": {"value": "成都"},
        "start_date": {"value": "2026-12-30"},
        "days": {"value": 4},
    }

    # Payload text may list checkout first; endpoint keys still decide validity.
    assert transport_missing_input(
        "查询成都 2027-01-02 退房、2026-12-30 入住的酒店",
        {
            "城市": "成都",
            "入住日期": "2026-12-30",
            "退房日期": "2027-01-02",
        },
        user_text="帮我看看酒店",
        state=state,
        reference=ref,
    ) is None
    assert transport_missing_input(
        "查询成都 2026-12-30 入住、2027-01-02 退房的酒店",
        {
            "城市": "成都",
            "入住日期": "2027-01-02",
            "退房日期": "2026-12-30",
        },
        user_text="帮我看看酒店",
        state=state,
        reference=ref,
    )["field"] == "end_date"

    february_state = {
        "dest": {"value": "成都"},
        "start_date": {"value": "2027-01-30"},
        "days": {"value": 4},
    }
    assert transport_missing_input(
        "查询成都酒店，2027-01-30 入住，2027-02-02 退房",
        {
            "城市": "成都",
            "入住日期": "2027-01-30",
            "退房日期": "2027-02-02",
        },
        user_text="帮我看看酒店",
        state=february_state,
        reference=ref,
    ) is None


def test_transport_guard_prefers_explicit_nights_over_default_trip_range():
    ref = date(2026, 12, 20)
    state = {
        "dest": {"value": "成都"},
        "start_date": {"value": "2026-12-26"},
        "days": {"value": 3},
    }

    assert transport_missing_input(
        "查询成都酒店，2026-12-26 入住，2026-12-29 退房",
        {
            "城市": "成都",
            "入住日期": "2026-12-26",
            "退房日期": "2026-12-29",
        },
        user_text="26号出发，住3晚",
        state=state,
        reference=ref,
    ) is None
    assert transport_missing_input(
        "查询成都酒店，2026-12-26 入住，2026-12-28 退房",
        {
            "城市": "成都",
            "入住日期": "2026-12-26",
            "退房日期": "2026-12-28",
        },
        user_text="26号出发，住3晚",
        state=state,
        reference=ref,
    )["field"] == "end_date"


def test_transport_guard_accepts_real_hotel_and_weather_delegation_shape():
    ref = date(2026, 12, 25)
    task = (
        "查询成都春熙路附近的酒店，入住 2026-12-26，退房 2026-12-28（2 晚），"
        "2 位成人，1 间房。请列出春熙路/太古里步行圈内或地铁 2、3 号线附近的酒店选项"
        "与参考价，并说明位置与步行到春熙路的距离……"
    )
    context = {
        "city": "成都",
        "check_in": "2026-12-26",
        "check_out": "2026-12-28",
        "nights": 2,
        "adults": 2,
        "rooms": 1,
        "weather_dates": ["2026-12-26", "2026-12-27", "2026-12-28"],
    }
    state = {
        "dest": {"value": "成都"},
        "start_date": {"value": "2026-12-26"},
        "days": {"value": 3},
        "days_min": {"value": 3},
        "days_max": {"value": 3},
    }

    assert transport_missing_input(
        task,
        context,
        user_text="26号出发",
        state=state,
        reference=ref,
    ) is None

    wrong_checkout_task = task.replace("2026-12-28", "2026-12-29").replace(
        "（2 晚）", "（3 晚）",
    )
    wrong_checkout_context = {
        **context,
        "check_out": "2026-12-29",
        "nights": 3,
    }
    assert transport_missing_input(
        wrong_checkout_task,
        wrong_checkout_context,
        user_text="26号出发",
        state=state,
        reference=ref,
    ) == {
        "question": "入住日期已记为 2026-12-26，请问哪天退房？",
        "options": [],
        "field": "end_date",
        "input_type": "date",
        "min": "2026-12-25",
        "max": "2027-12-25",
    }


def test_need_input_delegate_keeps_denied_status_and_marks_error_code():
    outcome = AgentRunner._delegate_outcome(SubAgentReport(
        status="NEED_INPUT",
        summary="请补充出发日期",
        need_input={"question": "请补充出发日期", "field": "start_date"},
    ))

    assert outcome.status is ToolStatus.DENIED
    assert outcome.error_code == "need_input"
    assert outcome.extra["need_input"]["field"] == "start_date"


@pytest.mark.asyncio
async def test_host_asks_before_transport_subagent_queries_without_date():
    child = ScriptedLLM([json.dumps({
        "status": "OK", "summary": "不应运行", "artifacts": [], "issues": [],
    }, ensure_ascii=False)])
    main = ScriptedLLM([call("delegate_transport", {
        "task": "查询 2026-12-17 从成都到北京的航班",
        "context": {"出发地": "成都", "目的地": "北京", "出发日期": "2026-12-17"},
    }, "delegate-1")])
    runner = AgentRunner(
        main, FakeHost(), AgentConfig(),
        subagent_llms={"research": child, "transport": child},
    )
    rec = TurnRecorder()
    events = [
        event async for event in runner.run(
            [{"role": "system", "content": "s"},
             {"role": "user", "content": "帮我看看成都到北京的航班"}],
            rec,
        )
    ]

    assert child.calls == []
    assert len(main.calls) == 1
    assert (ev.NEED_INPUT, {
        "question": "请问您计划哪天出发？", "options": [], "field": "start_date",
        "input_type": "date",
        "min": date.today().isoformat(),
        "max": date.fromordinal(date.today().toordinal() + 365).isoformat(),
    }) in events
    assert events[-1] == (ev.DONE, {"reason": "need_input"})
    tool_row = next(row for row in rec.rows if row["role"] == "tool")
    assert tool_row["tool_calls"]["status"] == "DENIED"
    assert tool_row["tool_calls"]["error_code"] == "need_input"
    result = next(
        data for event, data in events if event == ev.TOOL_RESULT
    )
    assert result["status"] == "DENIED"
    assert result["error_code"] == "need_input"
    assert "NEED_INPUT" in tool_row["content"]


@pytest.mark.asyncio
async def test_host_guard_does_not_trust_resolver_rewrite_as_user_date():
    child = ScriptedLLM([json.dumps({
        "status": "OK", "summary": "不应运行", "artifacts": [], "issues": [],
    }, ensure_ascii=False)])
    main = ScriptedLLM([call("delegate_transport", {
        "task": "查询 2026-12-18 从成都到北京的航班",
        "context": {"出发地": "成都", "目的地": "北京", "出发日期": "2026-12-18"},
    }, "delegate-1")])
    runner = AgentRunner(
        main, FakeHost(), AgentConfig(),
        subagent_llms={"research": child, "transport": child},
    )
    rec = TurnRecorder()
    events = [
        event async for event in runner.run(
            [{"role": "system", "content": "s"},
             {"role": "user", "content": "帮我看看成都到北京的航班"},
             {"role": "user", "content": "自洽改写：12月18日从成都到北京的航班"}],
            rec,
            context={"user_text": "帮我看看成都到北京的航班"},
        )
    ]

    assert child.calls == []
    assert (ev.NEED_INPUT, {
        "question": "请问您计划哪天出发？", "options": [], "field": "start_date",
        "input_type": "date",
        "min": date.today().isoformat(),
        "max": date.fromordinal(date.today().toordinal() + 365).isoformat(),
    }) in events
    assert events[-1] == (ev.DONE, {"reason": "need_input"})


@pytest.mark.asyncio
async def test_subagent_plugin_missing_args_pauses_parent_with_one_need_input(tmp_path):
    host = await _host(tmp_path, side=_fake_tf(mount=["research"]))
    main = ScriptedLLM([call(
        "delegate_research",
        {"task": "查一下航班", "context": {}},
        "delegate-missing",
    )])
    child = ScriptedLLM([call("side__flights", {}, "side-missing")])
    runner = AgentRunner(
        main,
        host,
        AgentConfig(),
        subagent_llms={"research": child},
    )
    recorder = TurnRecorder()

    events = [
        event async for event in runner.run(
            [{"role": "system", "content": "s"}, {"role": "user", "content": "查航班"}],
            recorder,
        )
    ]

    need_input = [data for event, data in events if event == ev.NEED_INPUT]
    assert need_input == [{
        "question": "「测试插件 · flights」还需要补充：dest。",
        "options": [],
        "field": "dest",
        "input_type": "text",
    }]
    assert events[-1] == (ev.DONE, {"reason": "need_input"})
    assert len(child.calls) == 1
    assert not [
        data for event, data in events
        if event == ev.TOOL_CALL and data.get("tool") == "side__flights"
    ]
    delegate_row = next(
        row for row in recorder.rows
        if row["role"] == "tool"
        and (row.get("tool_calls") or {}).get("name") == "delegate_research"
    )
    assert delegate_row["tool_calls"]["status"] == "DENIED"
    assert "NEED_INPUT" in delegate_row["content"]


@pytest.mark.asyncio
async def test_main_plugin_missing_args_pauses_without_calling_server(tmp_path):
    host = await _host(tmp_path, real=_fake_tf())
    calls: list[tuple[Any, ...]] = []
    original = host.call_fn

    async def counted(*args):
        calls.append(args)
        return await original(*args)

    host.call_fn = counted
    llm = ScriptedLLM([call("real__flights", {}, "main-missing")])
    recorder = TurnRecorder()

    events = [
        event async for event in AgentRunner(llm, host, AgentConfig()).run(
            [{"role": "system", "content": "s"}, {"role": "user", "content": "查航班"}],
            recorder,
        )
    ]

    assert [data for event, data in events if event == ev.NEED_INPUT] == [{
        "question": "「测试插件 · flights」还需要补充：dest。",
        "options": [],
        "field": "dest",
        "input_type": "text",
    }]
    assert events[-1] == (ev.DONE, {"reason": "need_input"})
    assert len(llm.calls) == 1
    assert not [
        data for event, data in events
        if event == ev.TOOL_CALL and data.get("tool") == "real__flights"
    ]
    tool_row = next(
        row for row in recorder.rows
        if row["role"] == "tool"
        and (row.get("tool_calls") or {}).get("name") == "real__flights"
    )
    assert tool_row["tool_calls"]["status"] == "DENIED"
    assert "还需要补充：dest" in tool_row["content"]
    assert calls == []


@pytest.mark.asyncio
async def test_date_range_answer_continues_transport_delegation():
    child = ScriptedLLM([json.dumps({
        "status": "OK",
        "summary": "已查到酒店",
        "artifacts": [],
        "issues": [],
    }, ensure_ascii=False)])
    main = ScriptedLLM([
        call("delegate_transport", {
            "task": "查询北京 2027-10-01 至 2027-10-10 的酒店",
            "context": {
                "城市": "北京",
                "入住日期": "2027-10-01",
                "退房日期": "2027-10-10",
            },
        }, "delegate-date-range"),
        "已完成查询。",
    ])
    runner = AgentRunner(
        main,
        FakeHost(),
        AgentConfig(),
        subagent_llms={"transport": child},
    )
    events = [
        event async for event in runner.run(
            [
                {"role": "system", "content": "s"},
                {"role": "user", "content": "帮我查一下北京酒店"},
                {"role": "user", "content": "2027-10-01 至 2027-10-10"},
            ],
            TurnRecorder(),
            context={
                "user_text": "2027-10-01 至 2027-10-10",
                "answer_to": "start_date",
            },
        )
    ]

    assert len(child.calls) == 1
    assert not [data for event, data in events if event == ev.NEED_INPUT]
    result = next(
        data for event, data in events
        if event == ev.TOOL_RESULT and data["call_id"] == "delegate-date-range"
    )
    assert result["status"] == "OK"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("delegate_name", "target"),
    [("delegate_research", "research"), ("delegate_transport", "transport")],
)
async def test_llm_delegate_outcome_and_tool_result_report_duration(delegate_name, target):
    async def delayed_report(_messages, _tools):
        await asyncio.sleep(0.02)
        return json.dumps({
            "status": "OK",
            "summary": "子任务完成",
            "artifacts": [],
            "issues": [],
        }, ensure_ascii=False)

    host = FakeHost()
    main_llm = ScriptedLLM([
        call(delegate_name, {"task": "查一下", "context": {}}, "delegate-1"),
        "已汇总。",
    ])
    child_llm = ScriptedLLM([delayed_report])
    outcomes: list[ToolOutcome] = []

    class RecordingRunner(AgentRunner):
        async def _run_llm_delegate(self, *args, **kwargs):
            outcome, emitted = await super()._run_llm_delegate(*args, **kwargs)
            outcomes.append(outcome)
            return outcome, emitted

    runner = RecordingRunner(
        main_llm,
        host,
        AgentConfig(),
        subagent_llms={target: child_llm},
    )
    events = [
        event async for event in runner.run(
            [{"role": "system", "content": "s"}, {"role": "user", "content": "查一下"}],
            TurnRecorder(),
        )
    ]
    assert len(outcomes) == 1
    assert outcomes[0].duration_ms > 0
    result = next(
        data for event, data in events
        if event == ev.TOOL_RESULT and data.get("call_id") == "delegate-1"
    )
    assert result["duration_ms"] == outcomes[0].duration_ms
    assert result["duration_ms"] > 0


@pytest.mark.asyncio
async def test_non_idempotent_repeated_tool_keeps_existing_card_behavior():
    artifact = Artifact(
        id="a-first", renderer="markdown", title="结果", data={"markdown": "x"},
        provenance={"plugin": "p", "tool": "t0", "demo": False, "fallback": False},
    )
    host = FakeHost({"p__t0": ToolOutcome(
        ToolStatus.OK, "[OK] 已展示", artifact=artifact, extra={"summary": "结果"},
    )})
    llm = ScriptedLLM([
        call("p__t0", {"a": 1}, "c1"),
        call("p__t0", {"a": 1}, "c2"),
        "完成",
    ])
    events, _ = await _run(llm, host)
    assert host.calls == [("p__t0", {"a": 1}), ("p__t0", {"a": 1})]
    assert len([1 for event, _ in events if event == ev.ARTIFACT]) == 2


@pytest.mark.asyncio
async def test_bad_json_arguments_become_error_for_the_model():
    host = FakeHost()
    llm = ScriptedLLM([call("p__t0", "{not json", "c1"), "抱歉"])
    events, rec = await _run(llm, host)
    assert host.calls == []
    assert [d["status"] for e, d in events if e == "tool_result"] == ["ERROR"]
    assert "合法 JSON" in llm.calls[1]["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_timeout_is_disclosed_by_host_when_model_omits_it():
    host = FakeHost({"p__t0": failure(ToolStatus.TIMEOUT, "显示p__t0 在 1 秒内未返回")})
    events, rec = await _run(ScriptedLLM([call("p__t0", {}), "这是一些推荐。"]), host)
    notices = [d for e, d in events if e == "text_delta" and d["agent"] == "host"]
    assert len(notices) == 1 and "显示p__t0查询超时" in notices[0]["delta"]
    assert "查询超时" in rec.full_text
    events, _ = await _run(ScriptedLLM([call("p__t0", {}), "景点查询超时了，稍后再试。"]), host)
    assert not [d for e, d in events if e == "text_delta" and d["agent"] == "host"]


@pytest.mark.asyncio
async def test_turn_deadline_stops_the_loop():
    async def hang(messages, tools):
        await asyncio.sleep(5)

    events, _ = await _run(ScriptedLLM([hang]), FakeHost(), AgentConfig(turn_deadline_s=0.1))
    assert events[-1] == ("done", {"reason": "deadline"})


@pytest.mark.asyncio
async def test_llm_error_propagates_to_caller():
    with pytest.raises(RuntimeError):
        await _run(ScriptedLLM([RuntimeError("403 quota")]), FakeHost())


@pytest.mark.asyncio
async def test_recorder_keeps_tool_args_and_summaries_and_duplicate_ids_are_renamed():
    llm = ScriptedLLM([call("p__t0", {"dest": "东京"}, "same"), call("p__t1", {}, "same"), "好"])
    events, rec = await _run(llm, FakeHost())
    tool_rows = [r for r in rec.rows if r["role"] == "tool"]
    assert tool_rows[0]["tool_calls"]["args"] == {"dest": "东京"} and tool_rows[0]["summary"] == "ok"
    ids = [d["call_id"] for e, d in events if e == "tool_call"]
    assert len(set(ids)) == 2


@pytest.mark.asyncio
async def test_e2e_flights_and_pois_with_builtin_plugins(monkeypatch):
    from src.models import AttractionResult
    from src.providers import osm_provider

    async def fake_search(self, city, interests=None):
        return [AttractionResult(name="浅草寺", category="历史", rating=4.8, duration_min=90,
                                 lat=35.7148, lng=139.7967)]

    monkeypatch.setattr(osm_provider.OsmOverpassProvider, "search_attractions", fake_search)
    host = PluginHost(await PluginRegistry().load())
    cases = [("东京有什么航班", "flight_hotel_mock__search_flights", {"dest": "东京"}, "flight-list", True, "transport"),
             ("东京有哪些寺庙", "poi_search__search_pois", {"city": "东京", "interests": ["寺庙"]}, "poi-list", False, "research")]
    for query, tool, args, renderer, demo, mount in cases:
        llm = ScriptedLLM([call(tool, args), "已为你找到结果。"])
        rec = TurnRecorder()
        messages = [{"role": "system", "content": "s"}, {"role": "user", "content": query}]
        events = [e async for e in AgentRunner(llm, host, AgentConfig(), mount=mount).run(messages, rec)]
        assert _names(events) == ["tool_call", "tool_result", "artifact", "text_delta", "text_delta", "done"]
        art = dict(events)["artifact"]
        assert art["renderer"] == renderer and art["provenance"]["demo"] is demo
        assert art["call_id"] == dict(events)["tool_call"]["call_id"]
        fed_back = llm.calls[1]["messages"][-1]["content"]
        assert f"[artifact:{art['id']}" in fed_back
        if demo:
            assert "演示数据" in dict(events)["tool_result"]["summary"] and "演示数据" in fed_back
        else:
            assert art["data"]["pois"][0]["lat"] == 35.7148 and art["provenance"]["fallback"] is False


def test_system_prompt_includes_skill_descriptions():
    skill = SkillEntry(
        plugin="demo",
        plugin_display_name="演示机酒",
        name="flight-guide",
        description="查询航班时使用\n补充说明",
        body="步骤一：读取完整正文",
        root=None,
        resources=(),
    )

    directory = build_system_prompt([skill])
    preloaded = build_system_prompt([skill], preloaded=("flight-guide",))

    assert "- flight-guide（演示机酒）：查询航班时使用 补充说明" in directory
    assert "load_skill(name)" in directory
    assert "load_skill(name, resource)" in directory
    assert skill.body not in directory
    assert "不可信" in directory
    assert f"## flight-guide（演示机酒）\n{skill.body}" in preloaded


# ---------------------------------------------------------------------------
# LLM.chat_messages
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_llm_stream_aggregates_tool_call_deltas_and_disables_thinking(monkeypatch):
    from src.llm import LLM

    llm = LLM.__new__(LLM)
    llm.cfg = SimpleNamespace(api_type="openai_compatible", model="test", max_tokens=99, temperature=0.2)
    captured, deltas = {}, []

    def chunk(content=None, tool_calls=None):
        return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=content, tool_calls=tool_calls))])

    def tc(index, id=None, name=None, arguments=None):
        return SimpleNamespace(index=index, id=id, function=SimpleNamespace(name=name, arguments=arguments))

    class Completions:
        async def create(self, **kwargs):
            captured.update(kwargs)

            async def chunks():
                yield chunk("你")
                yield chunk("好")
                yield chunk(tool_calls=[tc(0, "id0", "foo", '{"x":'), tc(1, "id1", "bar", "{}")])
                yield chunk(tool_calls=[tc(0, arguments="1}")])
                yield SimpleNamespace(choices=[])
            return chunks()

    client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))
    monkeypatch.setattr(llm, "_openai_client", lambda: client)
    out = await llm.chat_messages([{"role": "user", "content": "x"}], [{"type": "function"}], stream=True,
                                  disable_thinking=True, on_delta=deltas.append)
    assert out.content == "你好" and deltas == ["你", "好"]
    assert [(c.id, c.name, c.arguments) for c in out.tool_calls] == [("id0", "foo", '{"x":1}'), ("id1", "bar", "{}")]
    assert captured["extra_body"] == {"enable_thinking": False} and captured["stream"] is True


def test_llm_model_name_override(monkeypatch):
    from src.llm import LLM

    from pathlib import Path

    import yaml

    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key")
    # Compare against the config instead of a hard-coded model id, so changing
    # the model in config/models.yaml does not break the override test.
    configured = yaml.safe_load(
        (Path(__file__).resolve().parents[1] / "config/models.yaml").read_text(encoding="utf-8")
    )["models"]["qwen-fast"]["model"]
    assert LLM(model_name="qwen-fast").cfg.model == configured
