"""Built-in guide-search plugin integration through the real plugin host."""

from __future__ import annotations

import pytest

from src.knowledge.paths import xhs_available
from src.plugin_host.outcome import ToolStatus
from src.plugin_host.registry import PluginRegistry
from src.plugin_host.runtime import PluginHost

TOOL = "guide_search__search_guides"
requires_snapshot = pytest.mark.skipif(
    not xhs_available(),
    reason="XHS snapshot unavailable (set TRIPFLOW_XHS_DIR)",
)


@pytest.mark.asyncio
async def test_registry_mounts_guide_search_for_main_and_research_only():
    registry = await PluginRegistry().load()

    assert registry.load_errors == {}
    assert TOOL in {tool.name for tool in registry.tools_for("main")}
    assert TOOL in {tool.name for tool in registry.tools_for("research")}
    assert TOOL not in {tool.name for tool in registry.tools_for("transport")}


@pytest.mark.asyncio
@requires_snapshot
async def test_host_returns_markdown_artifact_for_chengdu():
    host = PluginHost(await PluginRegistry().load())

    outcome = await host.call(TOOL, {"city": "成都"}, mount="main")

    assert outcome.status is ToolStatus.OK
    assert outcome.artifact is not None
    assert outcome.artifact.renderer == "markdown"
    assert outcome.artifact.data["markdown"]
    assert len(outcome.artifact.data["guides"]) == 5
    assert outcome.artifact.provenance["demo"] is False


@pytest.mark.asyncio
@requires_snapshot
@pytest.mark.parametrize("city", ["东京", "火星"])
async def test_host_reports_empty_for_no_notes_or_unknown_city(city):
    host = PluginHost(await PluginRegistry().load())

    outcome = await host.call(TOOL, {"city": city}, mount="research")

    assert outcome.status is ToolStatus.EMPTY
    assert outcome.artifact is None


@pytest.mark.asyncio
async def test_missing_snapshot_is_error_not_empty(monkeypatch, tmp_path):
    host = PluginHost(await PluginRegistry().load())
    monkeypatch.setenv("TRIPFLOW_XHS_DIR", str(tmp_path / "missing"))

    outcome = await host.call(TOOL, {"city": "成都"}, mount="main")

    assert outcome.status is ToolStatus.ERROR
    assert outcome.status is not ToolStatus.EMPTY


@pytest.mark.asyncio
@requires_snapshot
async def test_host_denies_guide_search_from_transport_mount():
    host = PluginHost(await PluginRegistry().load())

    outcome = await host.call(TOOL, {"city": "成都"}, mount="transport")

    assert outcome.status is ToolStatus.DENIED
