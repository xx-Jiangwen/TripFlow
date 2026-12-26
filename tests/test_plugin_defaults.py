"""The real travel plugin defaults and per-user overrides."""

from __future__ import annotations

import httpx
import pytest

from src.api import app
from src.plugin_host import settings as plugin_settings_module
from src.plugin_host.auth import AuthStore
from src.plugin_host.registry import PluginRegistry
from src.plugin_host.runtime import PluginHost
from src.plugin_host.settings import PluginSettings
from src.trips.router import get_principal

HEADERS = {"X-Requested-With": "XMLHttpRequest"}


def test_disabled_by_default_reads_yaml_and_environment(monkeypatch, tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "plugins:\n  disabled_by_default:\n    - from-config\n    - duplicate\n    - duplicate\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(plugin_settings_module, "CONFIG_PATH", config)
    monkeypatch.delenv("TRIPFLOW_PLUGINS_DISABLED_BY_DEFAULT", raising=False)

    assert plugin_settings_module.plugin_settings().disabled_by_default == (
        "from-config",
        "duplicate",
    )

    monkeypatch.setenv(
        "TRIPFLOW_PLUGINS_DISABLED_BY_DEFAULT",
        " env-one, env-two ,,env-one ",
    )
    assert plugin_settings_module.plugin_settings().disabled_by_default == (
        "env-one",
        "env-two",
    )

    monkeypatch.setenv("TRIPFLOW_PLUGINS_DISABLED_BY_DEFAULT", "")
    assert plugin_settings_module.plugin_settings().disabled_by_default == ()


@pytest.mark.asyncio
async def test_disabled_defaults_unit_and_without_a_store():
    settings = plugin_settings_module.plugin_settings()
    assert "ctrip-wendao" in settings.disabled_by_default
    assert await AuthStore(None).is_enabled(None, "tianyi-travel") is True
    assert await AuthStore(None).is_enabled(None, "ctrip-wendao") is False


@pytest.mark.asyncio
async def test_fresh_user_switch_defaults_and_explicit_override(trip_pool, monkeypatch):
    registry = await PluginRegistry().load()
    auth = AuthStore(trip_pool)
    host = PluginHost(registry, auth_store=auth)
    user = "fresh-plugin-user"

    async def fake_registry(_user_id):
        return registry

    import src.plugin_host.router as plugin_router

    monkeypatch.setattr(plugin_router, "get_registry_for_user", fake_registry)
    previous_pool = getattr(app.state, "trip_pool", None)
    app.state.trip_pool = trip_pool
    app.dependency_overrides[get_principal] = lambda: user
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            listing = await client.get("/api/plugins", headers=HEADERS)

        assert listing.status_code == 200
        by_id = {item["id"]: item for item in listing.json()["plugins"]}
        assert by_id["tianyi-travel"]["enabled"] is True
        assert by_id["tianyi-travel"]["installed"] is False
        assert by_id["ctrip-wendao"]["enabled"] is False
        assert by_id["ctrip-wendao"]["installed"] is False

        main_tools = {tool.name for tool in await host.tools_for_async("main", user)}
        transport_tools = {
            tool.name for tool in await host.tools_for_async("transport", user)
        }
        main_skills = {
            skill.name for skill in await host.skills_for_async("main", user)
        }
        transport_skills = {
            skill.name for skill in await host.skills_for_async("transport", user)
        }
        assert "tianyi_travel__check_flight" not in main_tools
        assert "tianyi_travel__check_hotel" not in main_tools
        assert "tianyi_travel__check_flight" in transport_tools
        assert "ctrip_wendao__search_info" not in transport_tools
        assert "tianyi-travel" not in main_skills and "tianyi-travel" in transport_skills
        assert "ctrip-wendao" not in main_skills
        assert "ctrip-wendao" not in transport_skills

        await auth.set_enabled(user, "ctrip-wendao", True)
        enabled_tools = {
            tool.name for tool in await host.tools_for_async("transport", user)
        }
        enabled_skills = {
            skill.name for skill in await host.skills_for_async("transport", user)
        }
        assert "ctrip_wendao__search_info" in enabled_tools
        assert "ctrip-wendao" in enabled_skills
        assert (await host.call(
            "ctrip_wendao__search_info",
            {"query": "上海到东京航班"},
            mount="transport",
            user_id=user,
        )).error_code == "needs_auth"

        await auth.set_enabled(user, "tianyi-travel", False)
        assert "tianyi_travel__check_flight" not in {
            tool.name for tool in await host.tools_for_async("transport", user)
        }
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            after = await client.get("/api/plugins", headers=HEADERS)
        after_by_id = {item["id"]: item for item in after.json()["plugins"]}
        assert after_by_id["tianyi-travel"]["enabled"] is False
        assert after_by_id["tianyi-travel"]["installed"] is True
        assert after_by_id["ctrip-wendao"]["enabled"] is True
        assert after_by_id["ctrip-wendao"]["installed"] is True
    finally:
        app.dependency_overrides.clear()
        app.state.trip_pool = previous_pool


@pytest.mark.asyncio
async def test_installed_tracks_explicit_state_or_stored_credentials(
    trip_pool, monkeypatch,
):
    registry = await PluginRegistry().load()
    auth = AuthStore(trip_pool)
    user = "plugin-installation-user"
    monkeypatch.setenv("TRIPFLOW_SECRET_KEY", "plugin-installation-secret")

    async def fake_registry(_user_id):
        return registry

    import src.plugin_host.router as plugin_router

    monkeypatch.setattr(plugin_router, "get_registry_for_user", fake_registry)
    previous_pool = getattr(app.state, "trip_pool", None)
    app.state.trip_pool = trip_pool
    app.dependency_overrides[get_principal] = lambda: user
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            before = await client.get("/api/plugins", headers=HEADERS)
            assert next(
                item for item in before.json()["plugins"]
                if item["id"] == "tianyi-travel"
            )["installed"] is False

            await auth.save_credentials(
                user, "tianyi-travel", {"API_KEY": "credential-value"},
            )
            with_credentials = await client.get("/api/plugins", headers=HEADERS)
            tianyi = next(
                item for item in with_credentials.json()["plugins"]
                if item["id"] == "tianyi-travel"
            )
            assert tianyi["installed"] is True
            assert tianyi["enabled"] is True

            await auth.set_enabled(user, "ctrip-wendao", True)
            await auth.set_enabled(user, "ctrip-wendao", False)
            explicit = await client.get("/api/plugins", headers=HEADERS)
            ctrip = next(
                item for item in explicit.json()["plugins"]
                if item["id"] == "ctrip-wendao"
            )
            assert ctrip["enabled"] is False
            assert ctrip["installed"] is True
    finally:
        app.dependency_overrides.clear()
        app.state.trip_pool = previous_pool


@pytest.mark.asyncio
async def test_trip_workspace_is_always_enabled_despite_defaults_and_stale_rows(
    trip_pool,
    monkeypatch,
):
    import src.plugin_host.auth as auth_module

    settings = PluginSettings(
        disabled_by_default=("trip-workspace", "ctrip-wendao"),
    )
    monkeypatch.setattr(auth_module, "plugin_settings", lambda: settings)
    assert await AuthStore(None).is_enabled(None, "trip-workspace") is True
    assert await AuthStore(None).is_enabled(None, "ctrip-wendao") is False

    auth = AuthStore(trip_pool)
    user = "core-plugin-stale-row"
    await auth._execute(
        "INSERT INTO plugin_user_state (user_id, plugin_id, enabled) "
        "VALUES (%s,%s,%s) ON DUPLICATE KEY UPDATE enabled=VALUES(enabled)",
        (user, "trip-workspace", 0),
    )
    assert await auth.is_enabled(user, "trip-workspace") is True

    registry = await PluginRegistry().load()
    registry.disabled.add("trip-workspace")
    assert "trip_workspace__save_itinerary" in {
        entry.name for entry in registry.tools_for("main")
    }
    host = PluginHost(registry, auth_store=auth)
    assert "trip_workspace__save_itinerary" in {
        entry.name for entry in await host.tools_for_async("main", user)
    }
    gate = await host.call(
        "trip_workspace__save_itinerary",
        {"artifact_id": "itinerary-save-gate"},
        mount="main",
        user_id=user,
        confirmed=False,
    )
    assert gate.error_code == "confirm_required"


@pytest.mark.asyncio
async def test_plugin_api_rejects_disabling_required_plugin_without_changing_others(
    trip_pool,
    monkeypatch,
):
    registry = await PluginRegistry().load()
    auth = AuthStore(trip_pool)
    user = "core-plugin-api"

    async def fake_registry(_user_id):
        return registry

    import src.plugin_host.router as plugin_router

    monkeypatch.setattr(plugin_router, "get_registry_for_user", fake_registry)
    previous_pool = getattr(app.state, "trip_pool", None)
    app.state.trip_pool = trip_pool
    app.dependency_overrides[get_principal] = lambda: user
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            listing = await client.get("/api/plugins", headers=HEADERS)
            workspace = next(
                item for item in listing.json()["plugins"]
                if item["id"] == "trip-workspace"
            )
            assert workspace["required"] is True
            assert workspace["enabled"] is True
            assert workspace["installed"] is True

            await auth._execute(
                "INSERT INTO plugin_user_state (user_id, plugin_id, enabled) "
                "VALUES (%s,%s,%s) ON DUPLICATE KEY UPDATE enabled=VALUES(enabled)",
                (user, "trip-workspace", 0),
            )
            stale_listing = await client.get("/api/plugins", headers=HEADERS)
            stale_workspace = next(
                item for item in stale_listing.json()["plugins"]
                if item["id"] == "trip-workspace"
            )
            assert stale_workspace["enabled"] is True
            assert stale_workspace["installed"] is True

            rejected = await client.put(
                "/api/plugins/trip-workspace/enabled",
                headers=HEADERS,
                json={"enabled": False},
            )
            assert rejected.status_code == 409
            assert rejected.json()["error"]["code"] == "required_plugin"
            assert "旅行工作区" in rejected.json()["error"]["message"]
            assert await auth.is_enabled(user, "trip-workspace") is True

            other = await client.put(
                "/api/plugins/tianyi-travel/enabled",
                headers=HEADERS,
                json={"enabled": False},
            )
            assert other.status_code == 200
            assert other.json()["enabled"] is False
            assert await auth.is_enabled(user, "tianyi-travel") is False
    finally:
        app.dependency_overrides.clear()
        app.state.trip_pool = previous_pool
