from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.plugin_host.manifest import ToolSpec, load_manifest
from src.plugin_host.outcome import ToolStatus, normalize
from src.plugin_host.registry import PluginRegistry
from src.plugin_host.runtime import PluginHost


PLUGIN_ROOT = Path(__file__).resolve().parents[1] / "plugins" / "builtin" / "tianyi-travel"


def test_tianyi_travel_manifest_and_offline_tool_contracts():
    manifest = load_manifest(PLUGIN_ROOT, builtin=True)

    assert manifest.name == "tianyi-travel"
    assert manifest.display_name == "天翼出行"
    assert manifest.data_class == "real"
    assert manifest.mounts == ("main", "transport")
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
        mount="main",
        user_id="live-test",
        refresh=True,
    )

    assert outcome.status is ToolStatus.OK, outcome.content
    assert outcome.artifact is not None
    assert outcome.artifact.provenance["plugin"] == "tianyi-travel"
    assert "上海" in str(outcome.artifact.data)
    assert os.environ["TIANYI_API_KEY"] not in outcome.content
