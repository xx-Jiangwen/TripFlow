"""Intent routing, vector catalog synchronization, and routing-driven skill preload."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
from types import SimpleNamespace
from typing import Any

import pytest

from src.agent.loop import AgentConfig, AgentRunner, fit_prompt_to_budget
from src.observability.trace import TurnTrace, use_trace
from src.agent.transcript import TurnRecorder, estimate_prompt_tokens
from src.plugin_host.outcome import ToolOutcome, ToolStatus
from src.plugin_host.registry import PluginRegistry, SkillEntry
from src.plugin_host.runtime import PluginHost
from src.plugin_host.tool_router import (
    CatalogDocument,
    CatalogUnavailable,
    ElasticToolCatalog,
    RoutingConfig,
    ToolRouter,
    bm25_rank,
    rrf_fuse,
    tokenize,
)
from tests.agent_fakes import ScriptedLLM, call


def _entry(
    name: str,
    *,
    plugin: str = "demo",
    description: str = "",
    mounts: tuple[str, ...] = ("transport",),
) -> Any:
    schema = {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索条件"},
                },
            },
        },
    }
    return SimpleNamespace(
        name=name,
        plugin=plugin,
        description=description,
        display_name=name,
        input_schema=schema["function"]["parameters"],
        mounts=mounts,
        builtin=True,
        openai_schema=lambda: schema,
    )


def _config(**overrides: Any) -> RoutingConfig:
    values = {
        "enabled": True,
        "top_k": 2,
        "skill_top_k": 2,
        "vector": False,
        "index": "tool_catalog",
        "timeout_s": 2.0,
        "cooldown_s": 60.0,
        "query_max_chars": 600,
    }
    values.update(overrides)
    return RoutingConfig(**values)


def test_tokenize_bm25_and_rrf_have_deterministic_bilingual_behavior():
    assert tokenize("东京机票 Flight-123") == [
        "flight", "123", "东京", "京机", "机票",
    ]
    ranked = bm25_rank(
        "航班",
        {
            "flight": "查询东京航班",
            "hotel": "查询东京酒店",
            "weather": "查询东京天气",
        },
    )
    assert ranked[0][0] == "flight" and ranked[0][1] > 0
    assert [name for name, _ in ranked[1:]] == ["hotel", "weather"]
    assert ranked[1][1] == ranked[2][1] == 0

    # This is the lexical gap that makes the optional vector channel useful.
    assert bm25_rank("飞机", {"ticket": "机票"}) == [("ticket", 0.0)]
    assert bm25_rank(
        "完全无关",
        {"zeta": "天气", "alpha": "酒店"},
    ) == [("zeta", 0.0), ("alpha", 0.0)]
    assert rrf_fuse([
        ["flight", "hotel", "weather"],
        ["flight", "weather"],
    ])[0] == "flight"


def test_router_trace_span_does_not_increment_tool_or_failure_counts():
    trace = TurnTrace("trace-router", "message")

    trace.record_router("transport", "ERROR", 7)

    summary = trace.summarize()
    assert summary["tool_calls"] == 0
    assert summary["tool_failures"] == 0
    assert summary["spans"] == [{
        "kind": "router",
        "name": "tool_router",
        "status": "ERROR",
        "duration_ms": 7,
        "agent": "transport",
    }]


class _ForgivingCatalog:
    def __init__(self, *, error: Exception | None = None):
        self.error = error
        self.sync_calls: list[str] = []
        self.search_calls: list[tuple[list[str], str, str, int]] = []

    async def sync(self, scope: str, _docs: Any) -> None:
        self.sync_calls.append(scope)

    async def search(
        self, scopes: list[str], mount: str, query: str, k: int,
    ) -> list[str]:
        self.search_calls.append((list(scopes), mount, query, k))
        if self.error is not None:
            raise self.error
        return ["flight"]


@pytest.mark.asyncio
async def test_small_catalog_and_empty_query_return_all_without_touching_catalog():
    entries = [
        _entry("flight", description="航班"),
        _entry("hotel", description="酒店"),
        _entry("weather", description="天气"),
    ]
    catalog = _ForgivingCatalog()
    router = ToolRouter(
        _config(top_k=3, vector=True), catalog=catalog,
    )

    small = await router.select(
        entries, mount="transport", user_id="u", query="航班",
    )
    empty = await ToolRouter(
        _config(top_k=1, vector=True), catalog=catalog,
    ).select(entries, mount="transport", user_id="u", query="   ")

    assert small.entries == entries
    assert small.ranked == ["flight", "hotel", "weather"]
    assert small.selected == ["flight", "hotel", "weather"]
    assert empty.entries == entries
    assert empty.ranked == ["flight", "hotel", "weather"]
    assert catalog.sync_calls == []
    assert catalog.search_calls == []


@pytest.mark.asyncio
async def test_flight_query_keeps_flight_tool_and_pinned_tool_survives_zero_score():
    entries = [
        _entry("flight", description="查询航班"),
        _entry("hotel", description="查询酒店"),
        _entry("weather", description="查询天气"),
    ]
    router = ToolRouter(_config(top_k=1), catalog=None)

    selected = await router.select(
        entries, mount="transport", user_id="u", query="东京有什么航班",
    )
    pinned = await router.select(
        entries,
        mount="transport",
        user_id="u",
        query="完全无关",
        pinned=("weather",),
    )

    assert selected.selected == ["flight"]
    assert "hotel" not in selected.selected
    assert "weather" not in selected.selected
    assert "weather" in pinned.selected
    assert len(pinned.selected) == 2


@pytest.mark.asyncio
async def test_unavailable_catalog_uses_lexical_and_cools_down_with_one_warning(caplog):
    entries = [
        _entry("flight", description="查询航班"),
        _entry("hotel", description="查询酒店"),
    ]
    catalog = _ForgivingCatalog(error=CatalogUnavailable("offline"))
    now = [10.0]
    router = ToolRouter(
        _config(top_k=1, vector=True, cooldown_s=60),
        catalog=catalog,
        clock=lambda: now[0],
    )

    with caplog.at_level(logging.WARNING, logger="tripflow"):
        first = await router.select(
            entries, mount="transport", user_id="u", query="航班",
        )
        second = await router.select(
            entries, mount="transport", user_id="u", query="航班",
        )
        now[0] += 61
        await router.select(
            entries, mount="transport", user_id="u", query="航班",
        )

    assert first.selected == ["flight"]
    assert second.selected == ["flight"]
    assert len(catalog.search_calls) == 2
    warnings = [
        record for record in caplog.records
        if "vector catalog unavailable" in record.getMessage()
    ]
    assert len(warnings) == 1


@pytest.mark.asyncio
async def test_unexpected_catalog_error_uses_bounded_fallback():
    entries = [
        _entry("flight", description="查询航班"),
        _entry("hotel", description="查询酒店"),
        _entry("weather", description="查询天气"),
    ]
    router = ToolRouter(
        _config(top_k=1, vector=True),
        catalog=_ForgivingCatalog(error=RuntimeError("bug")),
    )

    selected = await router.select(
        entries, mount="transport", user_id="u", query="航班",
    )

    assert selected.selected == ["flight"]
    assert selected.degraded is True
    assert selected.reason == "RuntimeError"
    assert selected.mode == "bounded_fallback"


@pytest.mark.asyncio
async def test_catalog_sync_and_search_use_builtin_and_current_user_scopes():
    builtin = _entry(
        "builtin_flight", plugin="builtin-plugin", description="查询航班",
    )
    user = _entry(
        "user_hotel", plugin="user-plugin", description="查询酒店",
    )
    user.builtin = False
    registry = SimpleNamespace(
        entries={entry.name: entry for entry in (builtin, user)},
        manifests={
            "builtin-plugin": SimpleNamespace(builtin=True),
            "user-plugin": SimpleNamespace(builtin=False),
        },
    )
    catalog = _ForgivingCatalog()
    router = ToolRouter(_config(top_k=1, vector=True), catalog=catalog)

    await router.select(
        [builtin, user],
        mount="transport",
        user_id="alice",
        query="查询航班",
        registry=registry,
    )

    assert set(catalog.sync_calls) == {"global", "user:alice"}
    assert catalog.search_calls[0][0] == ["global", "user:alice"]


@pytest.mark.asyncio
async def test_user_sync_never_deletes_another_users_indexed_tools():
    es = _FakeToolES()
    catalog = ElasticToolCatalog(
        es,
        index="tool_catalog",
        embedding_provider=_FakeProvider(),
        embedding_dimensions=3,
    )
    router = ToolRouter(_config(top_k=1, vector=True), catalog=catalog)
    await catalog.sync("global", [CatalogDocument(
        scope="global",
        kind="tool",
        name="global_tool",
        plugin="builtin",
        mount="transport",
        display_name="全局工具",
        text="全局说明",
    )])
    alice = [
        _entry("alice_flight", plugin="alice-plugin", description="查询航班"),
        _entry("alice_hotel", plugin="alice-plugin", description="查询酒店"),
    ]
    bob = [
        _entry("bob_flight", plugin="bob-plugin", description="查询航班"),
        _entry("bob_hotel", plugin="bob-plugin", description="查询酒店"),
    ]
    for entry in [*alice, *bob]:
        entry.builtin = False

    await router.select(
        alice, mount="transport", user_id="alice", query="航班",
    )
    assert {
        "user:alice|tool|alice_flight",
        "user:alice|tool|alice_hotel",
    } <= set(es.docs)

    await router.select(
        bob, mount="transport", user_id="bob", query="航班",
    )

    assert {
        "user:alice|tool|alice_flight",
        "user:alice|tool|alice_hotel",
        "global|tool|global_tool",
    } <= set(es.docs)


@pytest.mark.asyncio
async def test_sync_can_exceed_search_timeout_and_multi_mount_tools_are_searchable():
    es = _FakeToolES()
    catalog = ElasticToolCatalog(
        es,
        index="tool_catalog",
        embedding_provider=_FakeProvider(),
        embedding_dimensions=3,
    )
    slow_calls: list[str] = []
    original_sync = catalog.sync

    async def slow_sync(scope: str, docs: Any) -> None:
        slow_calls.append(scope)
        await asyncio.sleep(0.12)
        await original_sync(scope, docs)

    catalog.sync = slow_sync
    router = ToolRouter(
        _config(top_k=1, timeout_s=0.05, vector=True),
        catalog=catalog,
    )
    multi_mount = _entry(
        "flight_lookup",
        plugin="flight-plugin",
        description="查询航班",
        mounts=("transport", "research"),
    )
    hotel = _entry(
        "hotel_lookup",
        plugin="hotel-plugin",
        description="查询酒店",
        mounts=("transport",),
    )
    flight_other_mount = _entry(
        "research_lookup",
        plugin="research-plugin",
        description="查询攻略",
        mounts=("transport", "research"),
    )
    for entry in (multi_mount, hotel, flight_other_mount):
        entry.builtin = False

    selected = await router.select(
        [hotel, multi_mount, flight_other_mount],
        mount="transport",
        user_id="alice",
        query="飞机",
    )

    assert slow_calls == ["user:alice"]
    assert selected.selected == ["flight_lookup"]
    assert es.docs["user:alice|tool|flight_lookup"]["mount"] == [
        "transport", "research",
    ]
    research_names = await catalog.search(
        ["user:alice"], "research", "飞机", 1,
    )
    assert "flight_lookup" in research_names


class _FakeToolIndices:
    def __init__(self, es: "_FakeToolES"):
        self.es = es

    async def exists(self, *, index: str) -> bool:
        return index in self.es.mappings

    async def create(self, *, index: str, **kwargs: Any) -> None:
        self.es.create_calls.append((index, copy.deepcopy(kwargs)))
        if self.es.fail_first_create:
            self.es.fail_first_create = False
            raise RuntimeError("analyzer unavailable")
        self.es.mappings[index] = copy.deepcopy(kwargs.get("mappings") or {})

    async def refresh(self, *, index: str) -> None:
        self.es.refresh_calls.append(index)


class _FakeToolES:
    def __init__(self):
        self.mappings: dict[str, Any] = {}
        self.docs: dict[str, dict[str, Any]] = {}
        self.create_calls: list[tuple[str, dict[str, Any]]] = []
        self.index_calls: list[tuple[str, str, dict[str, Any]]] = []
        self.mget_calls: list[list[str]] = []
        self.delete_calls: list[dict[str, Any]] = []
        self.search_calls: list[dict[str, Any]] = []
        self.refresh_calls: list[str] = []
        self.indices = _FakeToolIndices(self)
        self.fail_first_create = False

    async def mget(self, *, index: str, ids: list[str]) -> dict[str, Any]:
        self.mget_calls.append(list(ids))
        return {
            "docs": [
                {
                    "_id": item_id,
                    "found": item_id in self.docs,
                    "_source": copy.deepcopy(self.docs.get(item_id)),
                }
                for item_id in ids
            ],
        }

    async def index(
        self, *, index: str, id: str, document: dict[str, Any],
    ) -> None:
        self.index_calls.append((index, id, copy.deepcopy(document)))
        self.docs[id] = copy.deepcopy(document)

    async def delete_by_query(
        self, *, index: str, query: dict[str, Any],
    ) -> None:
        self.delete_calls.append(copy.deepcopy(query))
        filters = query["bool"]["filter"]
        scope = next(
            item["term"]["scope"] for item in filters if "scope" in item.get("term", {})
        )
        ids = set(query["bool"]["must_not"][0]["ids"]["values"])
        for document_id in list(self.docs):
            if (
                self.docs[document_id].get("scope") == scope
                and document_id not in ids
            ):
                self.docs.pop(document_id)

    async def search(self, **kwargs: Any) -> dict[str, Any]:
        self.search_calls.append(copy.deepcopy(kwargs))
        knn_filter = kwargs["knn"]["filter"]["bool"]["filter"]
        mount = next(
            item["term"]["mount"] for item in knn_filter if "mount" in item.get("term", {})
        )
        scopes = next(
            item["terms"]["scope"]
            for item in knn_filter if "scope" in item.get("terms", {})
        )
        hits = [
            {
                "_id": document_id,
                "_source": {"name": document["name"]},
                "_score": 0.9,
            }
            for document_id, document in self.docs.items()
            if (
                mount in (
                    document.get("mount")
                    if isinstance(document.get("mount"), list)
                    else [document.get("mount")]
                )
                and document.get("scope") in scopes
            )
        ]
        return {"hits": {"hits": hits[:kwargs["size"]]}}


class _FakeProvider:
    model = "fake-embedding"

    def __init__(self, dimensions: int = 3, *, down: bool = False):
        self.dimensions = dimensions
        self.down = down
        self.calls: list[list[str]] = []

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        if self.down:
            raise RuntimeError("embedding down")
        return [[float(index + 1), 0.0, 0.0] for index, _ in enumerate(texts)]


@pytest.mark.asyncio
async def test_elastic_catalog_sync_mapping_vectors_hash_changes_and_deletes():
    es = _FakeToolES()
    provider = _FakeProvider()
    catalog = ElasticToolCatalog(
        es,
        index="tool_catalog",
        embedding_provider=provider,
        embedding_dimensions=3,
    )
    initial = [
        CatalogDocument(
            scope="global",
            kind="tool",
            name="flight",
            plugin="demo",
            mount="transport",
            display_name="航班查询",
            text="查询东京航班",
        ),
    ]

    await catalog.sync("global", initial)

    created = es.create_calls[0][1]
    assert created["mappings"]["dynamic"] == "strict"
    properties = created["mappings"]["properties"]
    assert properties["embedding"]["type"] == "dense_vector"
    assert properties["embedding"]["dims"] == 3
    assert properties["embedding"]["similarity"] == "cosine"
    assert created["settings"]["analysis"]["analyzer"]["zh_analyzer"]["tokenizer"] == "ik_max_word"
    stored = es.docs["global|tool|flight"]
    assert stored["display_name"] == "航班查询"
    assert stored["embedding"] == [1.0, 0.0, 0.0]
    assert stored["hash"]

    index_count = len(es.index_calls)
    mget_count = len(es.mget_calls)
    await catalog.sync("global", initial)
    assert len(es.index_calls) == index_count
    assert len(es.mget_calls) == mget_count

    changed = [CatalogDocument(
        scope="global",
        kind="tool",
        name="flight",
        plugin="demo",
        mount="transport",
        display_name="航班查询",
        text="查询国际航班",
    )]
    await catalog.sync("global", changed)
    assert len(es.index_calls) == index_count + 1
    assert es.docs["global|tool|flight"]["text"] == "查询国际航班"
    assert es.docs["global|tool|flight"]["hash"] != stored["hash"]

    other = CatalogDocument(
        scope="global",
        kind="tool",
        name="hotel",
        plugin="demo",
        mount="transport",
        display_name="酒店查询",
        text="查询酒店",
    )
    await catalog.sync("global", [other])
    assert "global|tool|flight" not in es.docs
    assert "global|tool|hotel" in es.docs
    assert es.delete_calls[-1]["bool"]["filter"] == [{"term": {"scope": "global"}}]


@pytest.mark.asyncio
async def test_elastic_catalog_falls_back_to_cjk_and_batches_embeddings_by_ten():
    es = _FakeToolES()
    es.fail_first_create = True
    provider = _FakeProvider()
    catalog = ElasticToolCatalog(
        es,
        index="tool_catalog",
        embedding_provider=provider,
        embedding_dimensions=3,
    )
    docs = [
        CatalogDocument(
            scope="global",
            kind="tool",
            name=f"tool_{index}",
            plugin="demo",
            mount="transport",
            display_name=f"工具 {index}",
            text=f"description {index}",
        )
        for index in range(23)
    ]

    await catalog.sync("global", docs)

    assert len(es.create_calls) == 2
    fallback = es.create_calls[1][1]
    assert fallback["settings"]["analysis"]["analyzer"]["zh_analyzer"]["tokenizer"] == "cjk"
    assert [len(batch) for batch in provider.calls] == [10, 10, 3]
    assert len(es.index_calls) == 23
    assert all("embedding" in es.docs[item.document_id] for item in docs)


@pytest.mark.asyncio
async def test_embedding_failure_still_indexes_text_without_vector():
    es = _FakeToolES()
    catalog = ElasticToolCatalog(
        es,
        index="tool_catalog",
        embedding_provider=_FakeProvider(down=True),
        embedding_dimensions=3,
    )
    document = CatalogDocument(
        scope="global",
        kind="tool",
        name="flight",
        plugin="demo",
        mount="transport",
        display_name="航班",
        text="查询航班",
    )

    await catalog.sync("global", [document])

    stored = es.docs["global|tool|flight"]
    assert stored["text"] == "查询航班"
    assert "embedding" not in stored


@pytest.mark.asyncio
async def test_elastic_catalog_search_filters_mount_and_scope_and_isolates_users():
    es = _FakeToolES()
    catalog = ElasticToolCatalog(
        es,
        index="tool_catalog",
        embedding_provider=_FakeProvider(),
        embedding_dimensions=3,
    )
    for scope, name in (
        ("global", "builtin_flight"),
        ("user:alice", "alice_flight"),
        ("user:bob", "bob_flight"),
    ):
        await catalog.sync(scope, [CatalogDocument(
            scope=scope,
            kind="tool",
            name=name,
            plugin="demo",
            mount="transport",
            display_name=name,
            text="查询航班",
        )])

    names = await catalog.search(
        ["global", "user:alice"], "transport", "东京航班", 2,
    )

    assert names == ["builtin_flight", "alice_flight"]
    request = es.search_calls[-1]
    assert request["index"] == "tool_catalog"
    assert request["size"] == 2
    assert request["knn"]["field"] == "embedding"
    assert request["knn"]["k"] == 2
    assert request["knn"]["num_candidates"] == 50
    assert request["knn"]["filter"] == {
        "bool": {
            "filter": [
                {"term": {"mount": "transport"}},
                {"terms": {"scope": ["global", "user:alice"]}},
            ],
        },
    }


def test_routing_config_reads_yaml_and_environment_overrides(monkeypatch):
    monkeypatch.setenv("TRIPFLOW_TOOL_ROUTING", "off")
    monkeypatch.setenv("TRIPFLOW_TOOL_TOP_K", "3")
    monkeypatch.setenv("TRIPFLOW_TOOL_ROUTING_VECTOR", "0")
    monkeypatch.setenv("TRIPFLOW_ES_INDEX_PREFIX", "test_")

    config = RoutingConfig.load()

    assert config.enabled is False
    assert config.top_k == 3
    assert config.vector is False
    assert config.skill_top_k == 2
    assert config.sync_timeout_s == 10.0
    assert config.index == "tool_catalog"
    assert config.index_name == "test_tool_catalog"


@pytest.mark.asyncio
async def test_api_shutdown_closes_default_router_catalog(monkeypatch):
    from src import api
    from src.plugin_host import tool_router

    class ClosingCatalog:
        closed = 0

        async def close(self) -> None:
            self.closed += 1

    catalog = ClosingCatalog()
    router = ToolRouter(_config(vector=False), catalog=catalog)
    monkeypatch.setattr(tool_router, "_default_router", router)
    monkeypatch.setattr(api.app.state, "outbox_worker", None, raising=False)
    monkeypatch.setattr(api.app.state, "search_index", None, raising=False)

    await api._shutdown_search()

    assert catalog.closed == 1
    assert tool_router._default_router is None


@pytest.mark.asyncio
async def test_agent_runner_exposes_only_top_k_builtin_transport_tools_and_traces_router():
    registry = await PluginRegistry().load()
    llm = ScriptedLLM(["查询完成"])
    router = ToolRouter(_config(top_k=8, vector=False), catalog=None)
    runner = AgentRunner(
        llm,
        PluginHost(registry),
        AgentConfig(),
        mount="transport",
        tool_router=router,
    )
    trace = TurnTrace("router-user", "message")

    with use_trace(trace):
        async for _ in runner.run(
            [
                {"role": "system", "content": "s"},
                {"role": "user", "content": "东京有什么航班"},
            ],
            TurnRecorder(),
        ):
            pass

    schemas = llm.calls[0]["tools"]
    exposed = {
        schema["function"]["name"] for schema in schemas
    }
    plugin_names = {entry.name for entry in registry.tools_for("transport")}
    exposed_plugin_names = exposed & plugin_names
    assert "flight_hotel_mock__search_flights" in exposed_plugin_names
    assert len(exposed_plugin_names) == 8
    router_spans = [
        span for span in trace.summarize()["spans"]
        if span.get("kind") == "router"
    ]
    assert len(router_spans) == 1
    assert router_spans[0]["status"] == "OK"


class _SkillToolHost:
    def __init__(self, entries: list[Any], skills: list[SkillEntry]):
        self.entries = {entry.name: entry for entry in entries}
        self.skills = skills

    async def tools_for_async(self, mount: str, user_id: str | None = None) -> list[Any]:
        return [
            entry for entry in self.entries.values()
            if mount in entry.mounts
        ]

    async def skills_for_async(
        self, mount: str, user_id: str | None = None,
    ) -> list[SkillEntry]:
        return list(self.skills) if mount == "research" or mount == "transport" else []

    def entry(self, name: str) -> Any:
        return self.entries.get(name)

    async def call(self, name: str, _args: Any, **_kwargs: Any) -> Any:
        raise AssertionError(f"unexpected plugin call: {name}")


def _preload_fixture() -> tuple[_SkillToolHost, ToolRouter]:
    flight = _entry(
        "flight_lookup", plugin="flight-plugin", description="查询航班", mounts=("transport", "research"),
    )
    hotel = _entry(
        "hotel_lookup", plugin="hotel-plugin", description="查询酒店", mounts=("transport", "research"),
    )
    skills = [
        SkillEntry(
            plugin="flight-plugin",
            plugin_display_name="航班插件",
            name="flight-guide",
            description="航班说明",
            body="FLIGHT_BODY_ONLY",
            root=None,
            resources=(),
        ),
        SkillEntry(
            plugin="hotel-plugin",
            plugin_display_name="酒店插件",
            name="hotel-guide",
            description="酒店说明",
            body="HOTEL_BODY_ONLY",
            root=None,
            resources=(),
        ),
    ]
    host = _SkillToolHost([flight, hotel], skills)
    return host, ToolRouter(_config(top_k=1, vector=False), catalog=None)


@pytest.mark.asyncio
async def test_runner_preloads_only_selected_plugin_skill_and_directory_keeps_both():
    host, router = _preload_fixture()
    llm = ScriptedLLM(["完成"])
    stream = AgentRunner(
        llm,
        host,
        AgentConfig(),
        mount="transport",
        tool_router=router,
    ).run(
        [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "查航班"},
        ],
        TurnRecorder(),
    )

    async for _ in stream:
        pass

    system = llm.calls[0]["messages"][0]["content"]
    assert "- flight-guide（航班插件）：航班说明" in system
    assert "- hotel-guide（酒店插件）：酒店说明" in system
    assert "FLIGHT_BODY_ONLY" in system
    assert "HOTEL_BODY_ONLY" not in system


@pytest.mark.asyncio
async def test_delegated_runner_routes_from_task_and_preloads_matching_skill():
    host, router = _preload_fixture()
    child = ScriptedLLM([json.dumps({
        "status": "OK",
        "summary": "完成",
        "artifacts": [],
        "issues": [],
    }, ensure_ascii=False)])
    main = ScriptedLLM([
        call(
            "delegate_research",
            {"task": "帮我查航班", "context": {}},
            "delegate-1",
        ),
        "完成",
    ])

    runner = AgentRunner(
        main,
        host,
        AgentConfig(),
        tool_router=router,
        subagent_llms={"research": child},
    )
    events = [
        event async for event in runner.run(
            [
                {"role": "system", "content": "s"},
                {"role": "user", "content": "查酒店"},
            ],
            TurnRecorder(),
        )
    ]

    system = child.calls[0]["messages"][0]["content"]
    assert "FLIGHT_BODY_ONLY" in system
    assert "HOTEL_BODY_ONLY" not in system
    assert "- hotel-guide（酒店插件）：酒店说明" in system
    assert events[-1] == ("done", {"reason": "completed"})


@pytest.mark.asyncio
async def test_disabled_routing_keeps_all_tools_but_never_preloads_skill_bodies():
    host, _ = _preload_fixture()
    llm = ScriptedLLM(["完成"])
    router = ToolRouter(
        _config(enabled=False, top_k=1, vector=False), catalog=None,
    )
    stream = AgentRunner(
        llm,
        host,
        AgentConfig(),
        mount="transport",
        tool_router=router,
    ).run(
        [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "查航班"},
        ],
        TurnRecorder(),
    )

    async for _ in stream:
        pass

    system = llm.calls[0]["messages"][0]["content"]
    assert "FLIGHT_BODY_ONLY" not in system
    assert "HOTEL_BODY_ONLY" not in system
    assert "- flight-guide（航班插件）：航班说明" in system
    assert "- hotel-guide（酒店插件）：酒店说明" in system


@pytest.mark.asyncio
async def test_tool_less_plugin_skill_is_preloaded_by_lexical_match():
    skills = [
        SkillEntry(
            plugin="visa-plugin",
            plugin_display_name="签证助手",
            name="visa-guide",
            description="签证材料和办理说明",
            body="VISA_BODY_ONLY",
            root=None,
            resources=(),
        ),
        SkillEntry(
            plugin="packing-plugin",
            plugin_display_name="行李助手",
            name="packing-guide",
            description="行李打包清单",
            body="PACKING_BODY_ONLY",
            root=None,
            resources=(),
        ),
    ]
    host = _SkillToolHost([], skills)
    llm = ScriptedLLM(["完成"])
    stream = AgentRunner(
        llm,
        host,
        AgentConfig(),
        mount="transport",
        tool_router=ToolRouter(_config(top_k=1, vector=False), catalog=None),
    ).run(
        [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "需要哪些签证材料"},
        ],
        TurnRecorder(),
    )

    async for _ in stream:
        pass

    system = llm.calls[0]["messages"][0]["content"]
    assert "VISA_BODY_ONLY" in system
    assert "PACKING_BODY_ONLY" not in system
    assert "- visa-guide（签证助手）：签证材料和办理说明" in system
    assert "- packing-guide（行李助手）：行李打包清单" in system


class _MultiToolHost:
    def __init__(
        self,
        entries: list[Any],
        *,
        auth_store: Any = None,
        disabled: set[str] | None = None,
    ):
        self._entries = list(entries)
        self.by_name = {entry.name: entry for entry in entries}
        self.auth_store = auth_store
        plugins = {entry.plugin for entry in entries}
        self.registry = SimpleNamespace(
            entries=self.by_name,
            disabled=set(disabled or ()),
            manifests={plugin: SimpleNamespace(builtin=True) for plugin in plugins},
        )
        self.calls: list[tuple[str, Any]] = []

    async def tools_for_async(self, mount: str, user_id: str | None = None):
        return list(self._entries)

    async def skills_for_async(self, mount: str, user_id: str | None = None):
        return []

    def entry(self, name: str):
        return self.by_name.get(name)

    async def call(self, name: str, args: Any, **_kwargs: Any):
        self.calls.append((name, args))
        return ToolOutcome(ToolStatus.OK, "ok", extra={"summary": "ok"})


class _FailingToolRouter:
    def __init__(self, config: RoutingConfig):
        self.config = config

    async def select(self, *_args: Any, **_kwargs: Any):
        raise RuntimeError("router exploded")


@pytest.mark.asyncio
async def test_router_hard_filters_mount_disabled_and_unauthorized_before_top_k():
    good = [
        _entry(f"tool_{index:02d}", plugin="good-plugin", description="航班查询")
        for index in range(40)
    ]
    wrong_mount = [
        _entry(
            f"main_{index}", plugin="good-plugin", description="航班查询",
            mounts=("main",),
        )
        for index in range(4)
    ]
    disabled = [
        _entry(
            f"disabled_{index}", plugin="disabled-plugin", description="航班查询",
        )
        for index in range(4)
    ]
    unauthorized = [
        _entry(
            f"unauthorized_{index}", plugin="unauth-plugin",
            description="航班查询",
        )
        for index in range(4)
    ]
    core = _entry(
        "trip_workspace__save_itinerary", plugin="trip-workspace",
        description="保存行程",
    )
    entries = [*good, *wrong_mount, *disabled, *unauthorized, core]
    registry = SimpleNamespace(
        entries={entry.name: entry for entry in entries},
        disabled={"disabled-plugin"},
        manifests={
            plugin: SimpleNamespace(builtin=True)
            for plugin in (
                "good-plugin", "disabled-plugin", "unauth-plugin",
                "trip-workspace",
            )
        },
    )

    class Auth:
        async def is_enabled(self, _user_id: str, plugin: str) -> bool:
            return plugin in {"good-plugin", "trip-workspace"}

    selected = await ToolRouter(_config(top_k=3), catalog=None).select(
        entries,
        mount="transport",
        user_id="user",
        query="航班查询",
        pinned=("tool_00", "unauthorized_0", "disabled_0", "main_0"),
        registry=registry,
        auth_store=Auth(),
    )

    names = set(selected.selected)
    assert "tool_00" in names
    assert names <= {entry.name for entry in good}
    assert not names & {
        entry.name for entry in [*wrong_mount, *disabled, *unauthorized]
    }
    assert len(names) <= 3 + 1


@pytest.mark.asyncio
async def test_router_exception_falls_back_to_core_pinned_and_lexical_top_k(
    monkeypatch,
):
    from src.plugin_host import tool_router as router_module

    matching = [
        _entry(f"flight_{index}", plugin="good-plugin", description="航班查询")
        for index in range(3)
    ]
    others = [
        _entry(f"hotel_{index}", plugin="good-plugin", description="酒店住宿")
        for index in range(50)
    ]
    core = _entry(
        "trip_workspace__save_itinerary", plugin="trip-workspace",
        description="保存行程",
    )
    entries = [*matching, *others, core]

    def explode(*_args: Any, **_kwargs: Any):
        raise RuntimeError("rrf exploded")

    monkeypatch.setattr(router_module, "rrf_fuse", explode)
    selected = await ToolRouter(_config(top_k=2), catalog=None).select(
        entries,
        mount="transport",
        user_id="u",
        query="航班查询",
        pinned=("hotel_49",),
    )

    assert selected.degraded is True
    assert selected.reason == "RuntimeError"
    assert selected.mode == "bounded_fallback"
    names = set(selected.selected)
    assert "trip_workspace__save_itinerary" in names
    assert "hotel_49" in names
    assert {"flight_0", "flight_1"} <= names
    assert len(names) <= 2 + 1 + 1
    assert len(names) < len(entries)


@pytest.mark.asyncio
async def test_runner_router_exception_exposes_bounded_set_and_records_trace():
    entries = [
        _entry(f"flight_{index}", plugin="good-plugin", description="航班查询")
        for index in range(3)
    ]
    entries += [
        _entry(f"hotel_{index}", plugin="good-plugin", description="酒店住宿")
        for index in range(50)
    ]
    entries.append(_entry(
        "trip_workspace__save_itinerary", plugin="trip-workspace",
        description="保存行程",
    ))
    host = _MultiToolHost(entries)
    router = _FailingToolRouter(_config(top_k=2, vector=False))
    llm = ScriptedLLM(["完成"])
    trace = TurnTrace("router-fallback-user", "message")
    messages = [
        {"role": "system", "content": "s"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "prev-1",
                "type": "function",
                "function": {"name": "hotel_49", "arguments": "{}"},
            }],
        },
        {"role": "user", "content": "航班查询"},
    ]
    with use_trace(trace):
        events = [
            event async for event in AgentRunner(
                llm,
                host,
                AgentConfig(),
                mount="transport",
                tool_router=router,
            ).run(messages, TurnRecorder(), context={"user_id": "u"})
        ]

    assert events[-1] == ("done", {"reason": "completed"})
    exposed = {
        schema["function"]["name"] for schema in llm.calls[0]["tools"]
    }
    assert "trip_workspace__save_itinerary" in exposed
    assert "hotel_49" in exposed
    assert {"flight_0", "flight_1"} <= exposed
    assert len(exposed) <= 4
    assert len(exposed) < len(entries)
    router_spans = [
        span for span in trace.summarize()["spans"]
        if span.get("kind") == "router"
    ]
    assert len(router_spans) == 1
    assert router_spans[0]["status"] == "DEGRADED"
    assert router_spans[0]["mode"] == "bounded_fallback"
    assert router_spans[0]["reason"] == "RuntimeError"
    assert router_spans[0]["candidates"] == len(entries)
    assert router_spans[0]["selected"] <= 4
    assert router_spans[0]["pinned"] == 1


@pytest.mark.asyncio
async def test_runner_rejects_tool_outside_active_top_k_set_even_when_mounted():
    entries = [
        _entry(f"tool_{index:02d}", plugin="good-plugin", description="酒店查询")
        for index in range(55)
    ]
    host = _MultiToolHost(entries)
    llm = ScriptedLLM([
        call("tool_40", {"query": "酒店"}, "call-1"),
        "完成",
    ])
    runner = AgentRunner(
        llm,
        host,
        AgentConfig(max_steps=3),
        mount="transport",
        tool_router=ToolRouter(_config(top_k=2, vector=False), catalog=None),
    )

    events = [
        event async for event in runner.run(
            [
                {"role": "system", "content": "s"},
                {"role": "user", "content": "酒店查询"},
            ],
            TurnRecorder(),
            context={"user_id": "u"},
        )
    ]

    assert events[-1] == ("done", {"reason": "completed"})
    exposed = {
        schema["function"]["name"] for schema in llm.calls[0]["tools"]
    }
    assert exposed == {"tool_00", "tool_01"}
    tool_result = next(
        data for event, data in events if event == "tool_result"
    )
    assert tool_result["status"] == "DENIED"
    assert tool_result["error_code"] == "tool_not_active"
    assert host.calls == []
    tool_messages = [
        message for message in llm.calls[1]["messages"]
        if message.get("role") == "tool"
    ]
    assert tool_messages and "不在本轮可用工具集合中" in tool_messages[-1]["content"]


def test_fit_prompt_to_budget_drops_optional_schemas_for_many_tools():
    entries = [
        _entry(
            f"tool_{index:02d}",
            plugin="good-plugin",
            description="很长的工具说明文字" * 20,
        )
        for index in range(60)
    ]
    messages = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "查询"},
    ]
    full = fit_prompt_to_budget(
        messages,
        entries,
        prompt_budget_tokens=100_000,
        context_budget_tokens=4_000,
        history_message_count=1,
    )
    full_tokens = estimate_prompt_tokens(messages, full.schemas)
    budget = max(600, full_tokens // 2)
    fit = fit_prompt_to_budget(
        messages,
        entries,
        prompt_budget_tokens=budget,
        context_budget_tokens=400,
        history_message_count=1,
    )

    assert len(full.schemas) == 60
    assert fit.dropped_tools
    assert 0 < len(fit.schemas) < 60
    kept = {
        schema["function"]["name"] for schema in fit.schemas
    }
    assert kept.isdisjoint(fit.dropped_tools)
    assert estimate_prompt_tokens(fit.messages, fit.schemas) <= budget


@pytest.mark.asyncio
async def test_runner_schema_budget_bounds_exposed_tools_for_many_tools():
    entries = [
        _entry(
            f"tool_{index:02d}",
            plugin="good-plugin",
            description="很长的工具说明文字" * 30,
        )
        for index in range(60)
    ]
    host = _MultiToolHost(entries)
    llm = ScriptedLLM(["完成"])
    runner = AgentRunner(
        llm,
        host,
        AgentConfig(prompt_budget_tokens=4_000, context_budget_tokens=400),
        mount="transport",
        tool_router=ToolRouter(_config(top_k=60, vector=False), catalog=None),
    )

    events = [
        event async for event in runner.run(
            [
                {"role": "system", "content": "s"},
                {"role": "user", "content": "查询"},
            ],
            TurnRecorder(),
            context={"user_id": "u"},
        )
    ]

    assert events[-1] == ("done", {"reason": "completed"})
    exposed = llm.calls[0].get("tools") or []
    assert 0 < len(exposed) < 60
    assert len(exposed) < len(entries)
