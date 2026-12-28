"""Stage 2B model-assisted parsing, relation classification, gates and traces."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import pytest_asyncio

from src.agent.loop import AgentConfig, AgentRunner
from src.agent.intent import Ambiguity, TurnIntent
from src.agent.resolver import TurnResolution
from src.agent.router import get_agent_runner
from src.observability.trace import TurnTraceStore, get_current_model_purpose, get_current_trace
from src.api import app
from src.llm import LLMResponse
from src.memory.rules import (
    parse_prefilter,
    parse_trigger_clauses,
    split_clauses,
)
from src.memory.semantic_llm import (
    parse_memories_with_llm,
    temperature_zero_client,
    validate_parse_response,
    validate_relation_response,
)
from src.memory.store import MemoryStore
from src.plugin_host.registry import PluginRegistry
from src.plugin_host.runtime import PluginHost
from tests.agent_fakes import ScriptedLLM, parse_sse
from evals.run_memory_llm_evals import (
    DEFAULT_PARSE,
    DEFAULT_RELATIONS,
    evaluate_parse,
    evaluate_relations,
    main as llm_eval_main,
)
from src.memory.rules import MULTI_VALUED_CATEGORIES

HEADERS = {"X-Requested-With": "XMLHttpRequest"}


class FakeSearch:
    def __init__(self, by_user: dict[str, list[tuple[str, float]]]):
        self.by_user = by_user
        self.embedding_provider = None
        self.calls: list[dict[str, Any]] = []

    async def find_similar_memory(
        self, user_id: str, text: str, *, category: str, scope: str,
        trip_id: str | None, k: int = 3,
    ) -> list[tuple[str, float]]:
        self.calls.append({
            "user_id": user_id, "text": text, "category": category,
            "scope": scope, "trip_id": trip_id, "k": k,
        })
        return list(self.by_user.get(user_id, []))[:k]


class MemoryPurposeLLM:
    """Returns one parse/relation JSON response and records a trace span."""

    def __init__(self, responses: list[Any]):
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.model = "fake-memory-llm"

    async def chat_messages(self, messages, **kwargs):
        payload = json.loads(messages[1]["content"])
        self.calls.append({
            "messages": messages,
            "payload": payload,
            "kwargs": kwargs,
            "purpose": get_current_model_purpose(),
        })
        response = self.responses.pop(0) if self.responses else {"memories": []}
        if isinstance(response, Exception):
            raise response
        content = response if isinstance(response, str) else json.dumps(
            response, ensure_ascii=False,
        )
        trace = get_current_trace()
        if trace is not None:
            trace.record_llm(
                self.model, 5,
                SimpleNamespace(prompt_tokens=4, completion_tokens=2, total_tokens=6),
                purpose=get_current_model_purpose(),
            )
        return LLMResponse(content=content)


def _parse_response(*entries: Any) -> dict[str, Any]:
    return {"memories": list(entries)}


def _entry(category: str, value: Any, polarity: str, evidence: str) -> dict[str, Any]:
    return {
        "category": category,
        "value": value,
        "polarity": polarity,
        "evidence": evidence,
    }


def _relation_response(memory_id: str, relation: str) -> dict[str, Any]:
    return {"relations": [{
        "id": memory_id, "relation": relation, "reason": "按语义和极性判断。",
    }]}


def _candidate(
    category: str,
    value: Any,
    quote: str,
    *,
    explicit: bool = True,
    confidence: float = 0.95,
    correction: bool = False,
) -> dict[str, Any]:
    return {
        "category": category,
        "value": value,
        "evidence": {"quote": quote, "source": "user"},
        "explicit": explicit,
        "confidence": confidence,
        "correction": correction,
    }


# ---------------------------------------------------------------------------
# 2B.1 prefilter and parse validation
# ---------------------------------------------------------------------------


def test_prefilter_passes_all_b_paraphrases_and_reports_c_d_rates():
    statements = json.loads(
        __import__("evals.run_memory_statement_evals", fromlist=["DEFAULT_STATEMENTS"])
        .DEFAULT_STATEMENTS.read_text(encoding="utf-8")
    )
    groups = {
        group: [row for row in statements if row["group"] == group]
        for group in ("paraphrase", "non_personal", "d")
    }
    b_pass = sum(parse_prefilter(row["text"]) for row in groups["paraphrase"])
    c_pass = sum(parse_prefilter(row["text"]) for row in groups["non_personal"])
    d_pass = sum(parse_prefilter(row["text"]) for row in groups["d"])
    assert b_pass == 20
    assert c_pass == 1
    assert d_pass == 20

    # Pre-filter only covers clauses the rules did not already recognise.
    assert parse_trigger_clauses("我不吃海鲜") == []
    assert parse_trigger_clauses("海鲜我一概不碰") == ["海鲜我一概不碰"]
    assert parse_prefilter("我朋友不吃辣") is False
    assert parse_prefilter("这个团不想太累") is False
    assert parse_prefilter("我提重物没问题") is False
    assert parse_prefilter("我对海鲜不过敏") is False


def test_prefilter_does_not_trigger_on_retained_live_eval_fixture_turns():
    from pathlib import Path

    messages: list[str] = []
    for rel in (
        "evals/fixtures_step3b/intent_memory.json",
        "evals/fixtures_step3b/routing.json",
    ):
        data = json.loads(
            (Path(__file__).resolve().parents[1] / rel).read_text(encoding="utf-8"),
        )
        for script in data.get("scripts") or []:
            messages.extend(turn["message"] for turn in script.get("turns") or [])
        messages.extend(case["message"] for case in data.get("cases") or [])

    # Old planning/multi-agent fixtures were retired with the LangGraph chain;
    # the retained memory/step3b corpus remains a regression guard for the rule.
    assert len(messages) == 28
    triggered = [
        message for message in messages if parse_trigger_clauses(message)
    ]
    assert triggered == []
    # The rule-miss benchmark rows are unaffected by the tighter cue list.
    assert parse_trigger_clauses("海鲜我一概不碰") == ["海鲜我一概不碰"]
    assert parse_trigger_clauses("这次别太赶") == []
    assert parse_trigger_clauses("这次想去日本没去过的地方") == []


@pytest.mark.parametrize(
    ("text", "category", "scalar", "polarity", "stored"),
    [
        ("我对海鲜过敏", "diet", "海鲜", "negative", {"restriction": "海鲜"}),
        (
            "我走一小段路就喘", "mobility", "走太久", "negative",
            {"limitation": "走太久"},
        ),
        ("我老家在西安", "home", "西安", "positive", {"description": "西安"}),
        (
            "这次要和爸妈同行", "companion", "爸妈", "positive",
            {"description": "老人"},
        ),
        ("行程别排太满", "pace", "慢", "positive", {"preference": "慢"}),
        (
            "我对逛街毫无兴趣", "interest", "逛街", "negative",
            {"description": "逛街", "polarity": "negative"},
        ),
        (
            "我吃素", "diet", "吃素", "negative",
            {"religious": "素食", "restriction": "宗教饮食"},
        ),
        (
            "我行动不便", "mobility", "行动不便", "negative",
            {"limitation": "行动不便"},
        ),
        (
            "我走路比较慢", "mobility", "走路比较慢", "negative",
            {"limitation": "走路比较慢"},
        ),
    ],
)
def test_parse_validation_accepts_each_canonical_schema(
    text, category, scalar, polarity, stored,
):
    clauses = split_clauses(text)
    parsed = validate_parse_response(
        _parse_response(_entry(category, scalar, polarity, text)),
        text, clauses,
    )
    assert len(parsed) == 1
    assert parsed[0].category == category
    assert parsed[0].value == stored
    assert parsed[0].evidence == text


@pytest.mark.parametrize(
    ("text", "entry"),
    [
        ("我对海鲜过敏", _entry("travel", "海鲜", "negative", "我对海鲜过敏")),
        ("我对海鲜过敏", _entry("diet", "海鲜", "negative", "改写后的证据")),
        ("我行动不便", _entry("mobility", "行动不便", "negative", "")),
        (
            "我吃素",
            _entry("diet", "素食", "negative", ""),
        ),
        ("行程别排太满", _entry("pace", "很快", "positive", "行程别排太满")),
        (
            "这次带宠物", "companion",
        ),
    ],
)
def test_parse_validation_drops_bad_category_quote_or_schema(text, entry):
    if isinstance(entry, str):
        entry = _entry("companion", "宠物", "positive", "这次带宠物")
    parsed = validate_parse_response(
        _parse_response(entry), text, split_clauses(text),
    )
    assert parsed == []


@pytest.mark.parametrize(
    ("text", "entry"),
    [
        (
            "我喜欢这家酒店",
            _entry("interest", "酒店", "positive", "我喜欢这家酒店"),
        ),
        (
            "我喜欢这个安排",
            _entry("interest", "安排", "positive", "我喜欢这个安排"),
        ),
        (
            "我对海鲜不过敏",
            _entry("diet", "海鲜", "negative", "我对海鲜不过敏"),
        ),
        (
            "我提重物没问题",
            _entry("mobility", "提重物", "negative", "我提重物没问题"),
        ),
        (
            "我朋友不吃辣",
            _entry("diet", "辣", "negative", "我朋友不吃辣"),
        ),
        (
            "我不是不吃辣",
            _entry("diet", "辣", "negative", "我不是不吃辣"),
        ),
        (
            "这个团不想太累",
            _entry("pace", "慢", "positive", "这个团不想太累"),
        ),
        (
            "我和朋友聊天",
            _entry("companion", "朋友", "positive", "我和朋友聊天"),
        ),
        (
            "帮我查一下明天去上海的航班",
            _entry("home", "上海", "positive", "明天去上海"),
        ),
        (
            "我走路比较慢",
            _entry("mobility", "走路比较慢", "positive", "我走路比较慢"),
        ),
    ],
)
def test_parse_host_guards_drop_adversarial_false_positives(text, entry):
    parsed = validate_parse_response(
        _parse_response(entry), text, split_clauses(text),
    )
    assert parsed == []


def test_parse_validation_requires_exact_array_length_and_dedupes():
    text = "我对海鲜过敏"
    clauses = split_clauses(text)
    assert validate_parse_response({"memories": []}, text, clauses) == []
    assert validate_parse_response(
        {"memories": [None, _entry("diet", "海鲜", "negative", text)]},
        text, clauses,
    ) == []
    parsed = validate_parse_response(
        {"memories": [
            _entry("diet", "海鲜", "negative", text),
            _entry("diet", "海鲜", "negative", text),
        ]},
        text, ["我对海鲜过敏", "我对海鲜过敏"],
    )
    assert len(parsed) == 1


@pytest.mark.asyncio
async def test_temperature_zero_client_clones_config_without_mutating_shared_llm():
    shared = SimpleNamespace(cfg=SimpleNamespace(temperature=None))
    clone = temperature_zero_client(shared)
    assert clone is not shared
    assert clone.cfg.temperature == 0.0
    assert shared.cfg.temperature is None
    fake = object()
    assert temperature_zero_client(fake) is fake


@pytest.mark.asyncio
async def test_parse_memories_with_llm_only_calls_for_prefiltered_unparsed_clauses():
    fake = MemoryPurposeLLM([
        _parse_response(_entry("diet", "海鲜", "negative", "海鲜我一概不碰")),
    ])
    parsed = await parse_memories_with_llm(fake, "海鲜我一概不碰")
    assert len(fake.calls) == 1
    assert fake.calls[0]["purpose"] == "memory_parse"
    assert fake.calls[0]["kwargs"]["response_format"] == {"type": "json_object"}
    assert fake.calls[0]["kwargs"]["stream"] is False
    assert len(parsed) == 1 and parsed[0].category == "diet"

    # Rules already produced a memory: no parse fallback call.
    assert await parse_memories_with_llm(fake, "我不吃海鲜") == []
    assert len(fake.calls) == 1

    # Failure becomes an empty result, never an exception.
    failing = MemoryPurposeLLM([RuntimeError("down")])
    assert await parse_memories_with_llm(failing, "海鲜我一概不碰") == []


# ---------------------------------------------------------------------------
# 2B.2 relation classification
# ---------------------------------------------------------------------------


def _semantic_relation(**overrides: Any) -> dict[str, Any]:
    semantic: dict[str, Any] = {
        "near": 0.40, "same": 0.86,
        "llm_parse": False, "llm_relation": True,
    }
    semantic.update(overrides)
    return semantic


@pytest.mark.asyncio
@pytest.mark.parametrize("llm_relation", [True, False])
async def test_semantic_write_chain_never_calls_relation_classifier(
    trip_pool, llm_relation,
):
    user = f"relation-write-off-{llm_relation}"
    base = MemoryStore(trip_pool)
    old = (await base.apply_semantic_preferences(
        user,
        [_candidate("interest", {"description": "参观博物馆"}, "我喜欢参观博物馆")],
        user_text="我喜欢参观博物馆",
    )).applied[0]
    # Even a scripted "conflict" response must never be requested at write time.
    fake = MemoryPurposeLLM([_relation_response(old.id, "conflict")])
    store = MemoryStore(
        trip_pool, search=FakeSearch({user: [(old.id, 0.70)]}),
        semantic=_semantic_relation(llm_relation=llm_relation),
    )
    outcome = await store.apply_semantic_preferences(
        user,
        [_candidate("interest", {"description": "逛博物馆"}, "我喜欢逛博物馆")],
        user_text="我喜欢逛博物馆",
        llm=fake,
    )
    assert fake.calls == []
    assert all(call["purpose"] != "memory_relation" for call in fake.calls)

    # Near-but-different canonical value: deterministic row-7 compatible keeps
    # the new candidate and leaves the confirmed active row untouched.
    assert len(outcome.applied) == 1
    new_id = outcome.applied[0].id
    assert new_id != old.id
    assert outcome.archived == []
    assert outcome.questions == []
    assert outcome.trace[0]["relation"] == "compatible"
    assert outcome.trace[0]["reason"] == "row7_multi_valued_compatible"
    assert outcome.trace[0]["classifier"] == "semantic_typed"
    active = await store.list_items(user, status="active")
    assert {item.id for item in active} == {old.id, new_id}
    old_after = await store.get(user, old.id)
    assert old_after.status == "active"
    assert old_after.value == {"description": "参观博物馆"}
    assert old_after.evidence["quotes"] == ["我喜欢参观博物馆"]
    new_after = await store.get(user, new_id)
    assert new_after.value == {"description": "逛博物馆"}


@pytest.mark.asyncio
async def test_semantic_write_chain_high_similarity_asks_same_without_model(
    trip_pool,
):
    user = "relation-write-high-sim"
    base = MemoryStore(trip_pool)
    old = (await base.apply_semantic_preferences(
        user,
        [_candidate("interest", {"description": "参观博物馆"}, "我喜欢参观博物馆")],
        user_text="我喜欢参观博物馆",
    )).applied[0]
    fake = MemoryPurposeLLM([_relation_response(old.id, "conflict")])
    store = MemoryStore(
        trip_pool, search=FakeSearch({user: [(old.id, 0.95)]}),
        semantic=_semantic_relation(),
    )
    outcome = await store.apply_semantic_preferences(
        user,
        [_candidate("interest", {"description": "逛博物馆"}, "我喜欢逛博物馆")],
        user_text="我喜欢逛博物馆",
        llm=fake,
    )
    assert fake.calls == []
    assert len(outcome.applied) == 1
    new_id = outcome.applied[0].id
    assert new_id != old.id
    assert outcome.archived == []
    assert len(outcome.questions) == 1
    assert outcome.questions[0].kind == "same"
    assert outcome.questions[0].existing_id == old.id
    assert outcome.questions[0].new_id == new_id
    assert outcome.trace[0]["relation"] == "same?"
    assert outcome.trace[0]["reason"] == "row6_multi_valued_high_similarity"
    assert outcome.trace[0]["classifier"] == "semantic_typed"
    active = await store.list_items(user, status="active")
    assert {item.id for item in active} == {old.id, new_id}
    old_after = await store.get(user, old.id)
    assert old_after.status == "active"
    assert old_after.value == {"description": "参观博物馆"}
    assert old_after.evidence["quotes"] == ["我喜欢参观博物馆"]


@pytest.mark.asyncio
async def test_semantic_write_chain_correction_archives_target_without_model(
    trip_pool,
):
    user = "relation-write-correction"
    base = MemoryStore(trip_pool)
    old = (await base.apply_semantic_preferences(
        user,
        [_candidate("diet", {"restriction": "海鲜"}, "我不吃海鲜")],
        user_text="我不吃海鲜",
    )).applied[0]
    fake = MemoryPurposeLLM([_relation_response(old.id, "same")])
    store = MemoryStore(
        trip_pool, search=FakeSearch({user: [(old.id, 0.95)]}),
        semantic=_semantic_relation(),
    )
    outcome = await store.apply_semantic_preferences(
        user,
        [_candidate(
            "diet", {"accepts": "海鲜"}, "我其实能吃海鲜了", correction=True,
        )],
        user_text="我其实能吃海鲜了",
        llm=fake,
    )
    assert fake.calls == []
    assert outcome.archived == [old.id]
    assert outcome.questions == []
    assert outcome.trace[0]["relation"] == "correction"
    assert outcome.trace[0]["reason"] == "row4_correction_target"
    assert outcome.trace[0]["classifier"] == "semantic_typed"
    assert (await store.get(user, old.id)).status == "archived"
    new_id = outcome.applied[0].id
    new_after = await store.get(user, new_id)
    assert new_after.status == "active"
    assert new_after.value == {"accepts": "海鲜"}


@pytest.mark.asyncio
async def test_relation_band_accepts_opposite_polarity_only_when_keys_differ(trip_pool):
    user = "relation-polarity"
    base = MemoryStore(trip_pool)
    old = (await base.apply_explicit(user, "我讨厌人多的地方"))[0]
    fake = MemoryPurposeLLM([_relation_response(old.id, "conflict")])
    store = MemoryStore(
        trip_pool, search=FakeSearch({user: [(old.id, 0.70)]}),
        semantic=_semantic_relation(),
    )
    outcome = await store.apply_explicit_detailed(
        user, "我喜欢热闹的地方", llm=fake,
    )
    assert len(fake.calls) == 1
    assert fake.calls[0]["payload"]["existing"][0]["polarity"] == "negative"
    assert fake.calls[0]["payload"]["new_statement"]["polarity"] == "positive"
    assert outcome.questions[0].kind == "conflict"
    assert outcome.archived == []


@pytest.mark.asyncio
async def test_relation_not_called_for_2a_rows_and_flags_off_equals_2a(trip_pool):
    # Same canonical key -> row 2 append, no call.
    base = MemoryStore(trip_pool)
    old = (await base.apply_explicit("relation-skip-key", "我喜欢参观博物馆"))[0]
    fake = MemoryPurposeLLM([])
    store = MemoryStore(
        trip_pool, search=FakeSearch({"relation-skip-key": [(old.id, 0.95)]}),
        semantic=_semantic_relation(),
    )
    outcome = await store.apply_explicit_detailed(
        "relation-skip-key", "我喜欢参观博物馆", llm=fake,
    )
    assert fake.calls == [] and outcome.questions == []
    assert outcome.applied[0].id == old.id

    # Below the near band -> 2A compatible, no call.
    old = (await base.apply_explicit("relation-below-near", "我喜欢参观博物馆"))[0]
    fake = MemoryPurposeLLM([])
    store = MemoryStore(
        trip_pool, search=FakeSearch({"relation-below-near": [(old.id, 0.39)]}),
        semantic=_semantic_relation(),
    )
    outcome = await store.apply_explicit_detailed(
        "relation-below-near", "我喜欢逛博物馆", llm=fake,
    )
    assert fake.calls == [] and outcome.questions == []
    assert outcome.trace[0]["relation"] == "compatible"

    # Single-valued category -> row 5 conflict, no call.
    old_home = (await base.apply_explicit("relation-single", "我住在上海"))[0]
    fake = MemoryPurposeLLM([])
    store = MemoryStore(
        trip_pool, search=FakeSearch({"relation-single": [(old_home.id, 0.95)]}),
        semantic=_semantic_relation(),
    )
    outcome = await store.apply_explicit_detailed(
        "relation-single", "我住在杭州", llm=fake,
    )
    assert fake.calls == [] and outcome.questions[0].kind == "conflict"

    # Same canonical value opposite polarity -> row 3 conflict, no call.
    old_diet = (await base.apply_explicit("relation-row3", "我不吃海鲜"))[0]
    fake = MemoryPurposeLLM([])
    store = MemoryStore(
        trip_pool, search=FakeSearch({"relation-row3": [(old_diet.id, 0.95)]}),
        semantic=_semantic_relation(),
    )
    outcome = await store.apply_explicit_detailed(
        "relation-row3", "我能吃海鲜", llm=fake,
    )
    assert fake.calls == [] and outcome.questions[0].kind == "conflict"

    # Correction cue -> row 4 archive/create, no call.
    old_beef = (await base.apply_explicit("relation-row4", "我不吃牛肉"))[0]
    fake = MemoryPurposeLLM([])
    store = MemoryStore(
        trip_pool, search=FakeSearch({"relation-row4": [(old_beef.id, 0.95)]}),
        semantic=_semantic_relation(),
    )
    outcome = await store.apply_explicit_detailed(
        "relation-row4", "我其实能吃牛肉了", llm=fake,
    )
    assert fake.calls == [] and outcome.archived == [old_beef.id]

    # llm_relation off restores the 2A row-6 same? question and makes no call.
    old = (await base.apply_explicit("relation-off", "我喜欢参观博物馆"))[0]
    fake = MemoryPurposeLLM([])
    store = MemoryStore(
        trip_pool, search=FakeSearch({"relation-off": [(old.id, 0.95)]}),
        semantic=_semantic_relation(llm_relation=False),
    )
    outcome = await store.apply_explicit_detailed(
        "relation-off", "我喜欢逛博物馆", llm=fake,
    )
    assert fake.calls == []
    assert outcome.questions[0].kind == "same"
    assert outcome.trace[0]["reason"] == "row6_multi_valued_high_similarity"


@pytest.mark.asyncio
async def test_relation_lists_at_most_three_nearest_candidates(trip_pool):
    user = "relation-three"
    base = MemoryStore(trip_pool)
    items = [
        (await base.apply_explicit(user, statement))[0]
        for statement in (
            "我喜欢参观博物馆", "我喜欢登山", "我喜欢摄影", "我喜欢潜水",
        )
    ]
    fake = MemoryPurposeLLM([{
        "relations": [
            {"id": item.id, "relation": "compatible", "reason": "不同兴趣。"}
            for item in items[:3]
        ],
    }])
    store = MemoryStore(
        trip_pool,
        search=FakeSearch({user: [
            (items[0].id, 0.80), (items[1].id, 0.70),
            (items[2].id, 0.60), (items[3].id, 0.50),
        ]}),
        semantic=_semantic_relation(),
    )
    outcome = await store.apply_explicit_detailed(
        user, "我喜欢逛博物馆", llm=fake,
    )
    assert len(fake.calls) == 1
    existing = fake.calls[0]["payload"]["existing"]
    assert len(existing) == 3
    assert [entry["id"] for entry in existing] == [
        items[0].id, items[1].id, items[2].id,
    ]
    assert outcome.questions == []
    assert outcome.trace[0]["relation"] == "compatible"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_response",
    [
        RuntimeError("provider down"),
        "not json at all",
        {"relations": []},
        {"relations": [{"id": "wrong-id", "relation": "same", "reason": "同义"}]},
        {"relations": [{"id": "existing", "relation": "maybe", "reason": "不确定"}]},
        {"relations": [{"id": "existing", "relation": "same", "reason": ""}]},
    ],
)
async def test_relation_failure_or_invalid_output_falls_back_to_row7(
    trip_pool, bad_response,
):
    user = "relation-bad-" + str(abs(hash(str(bad_response))) % 100000)
    base = MemoryStore(trip_pool)
    old = (await base.apply_explicit(user, "我喜欢参观博物馆"))[0]
    if isinstance(bad_response, dict):
        # Use the real id so only the intended field is invalid.
        response = json.loads(json.dumps(bad_response).replace('"existing"', json.dumps(old.id)))
    else:
        response = bad_response
    fake = MemoryPurposeLLM([response])
    store = MemoryStore(
        trip_pool, search=FakeSearch({user: [(old.id, 0.95)]}),
        semantic=_semantic_relation(),
    )
    outcome = await store.apply_explicit_detailed(
        user, "我喜欢逛博物馆", llm=fake,
    )
    assert outcome.questions == []
    assert outcome.trace[0]["relation"] == "compatible"
    assert outcome.trace[0]["reason"] == "row7_llm_relation_fallback"
    assert outcome.archived == []
    active = await store.list_items(user, status="active")
    assert len(active) == 2


def test_relation_response_validation_requires_all_ids_and_reasons():
    assert validate_relation_response(
        {"relations": [{"id": "a", "relation": "same", "reason": "ok"}]},
        ["a"],
    ) == {"a": "same"}
    assert validate_relation_response(
        {"relations": [
            {"id": "a", "relation": "same", "reason": "ok"},
            {"id": "a", "relation": "conflict", "reason": "dup"},
        ]},
        ["a", "b"],
    ) is None
    assert validate_relation_response(
        {"relations": [{"id": "b", "relation": "same", "reason": "ok"}]},
        ["a"],
    ) is None
    assert validate_relation_response(
        {"relations": [{"id": "a", "relation": "same", "reason": "ok"}]},
        ["a", "b"],
    ) is None


# ---------------------------------------------------------------------------
# API integration: parse concurrency, flags off and trace purposes
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def api_pool(trip_pool):
    previous = getattr(app.state, "trip_pool", None)
    previous_index = getattr(app.state, "search_index", None)
    app.state.trip_pool = trip_pool
    app.state.search_index = None
    app.dependency_overrides.clear()
    try:
        yield trip_pool
    finally:
        app.dependency_overrides.clear()
        app.state.trip_pool = previous
        app.state.search_index = previous_index


async def _install_runner(*, main_script, resolver_script, memory_llm):
    registry = await PluginRegistry().load()
    resolver = ScriptedLLM(list(resolver_script))
    main = ScriptedLLM(list(main_script))
    runner = AgentRunner(
        main, PluginHost(registry), AgentConfig(),
        resolver_llm=resolver, memory_llm=memory_llm,
    )
    app.dependency_overrides[get_agent_runner] = lambda: runner
    return runner, resolver, main


def _intent(
    message: str, preference_candidates: list[dict[str, Any]] | None = None,
) -> str:
    return json.dumps({
        "intent": "continue", "topic_target": "current", "topic_id": None,
        "rewritten": message, "patches": [], "clarification": None,
        "confidence": 0.95, "evidence": [], "guide_queries": [], "related": [],
        "needs_history": False,
        "preference_candidates": preference_candidates or [],
    }, ensure_ascii=False)


async def _post(message: str, user: str, session_id: str | None = None):
    payload: dict[str, Any] = {"message": message}
    if session_id:
        payload["session_id"] = session_id
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/agent/chat", headers={**HEADERS, "X-User-Id": user},
            json=payload,
        )
    assert response.status_code == 200, response.text
    return parse_sse(response.text)


def _event(events, name):
    return [data for name_, data in events if name_ == name]


@pytest.mark.asyncio
async def test_runtime_semantic_candidates_write_validated_memory_and_trace_resolver_purpose(
    api_pool, monkeypatch,
):
    # The retired background parse flag never triggers a memory model call:
    # semantic candidates arrive in the resolver plan instead.
    monkeypatch.setenv("TRIPFLOW_SEMANTIC_LLM_PARSE", "true")
    monkeypatch.setenv("TRIPFLOW_SEMANTIC_LLM_RELATION", "false")
    message = "海鲜我一概不碰，可能喜欢摄影"
    memory_llm = MemoryPurposeLLM([])
    registry = await PluginRegistry().load()
    resolver = MemoryPurposeLLM([
        _intent(message, [
            _candidate("diet", {"restriction": "海鲜"}, "海鲜我一概不碰"),
            _candidate(
                "interest", {"description": "摄影"}, "可能喜欢摄影",
                explicit=False, confidence=0.6,
            ),
        ]),
    ])
    runner = AgentRunner(
        ScriptedLLM(["好的。"]), PluginHost(registry), AgentConfig(),
        resolver_llm=resolver, memory_llm=memory_llm,
    )
    app.dependency_overrides[get_agent_runner] = lambda: runner
    events = await _post(message, "semantic-api-owner")
    assert _event(events, "done") == [{"reason": "completed"}]
    assert len(resolver.calls) == 1
    assert resolver.calls[0]["purpose"] == "resolver"
    assert resolver.calls[0]["kwargs"]["response_format"] == {"type": "json_object"}
    assert memory_llm.calls == []
    store = MemoryStore(api_pool)
    active = await store.list_items("semantic-api-owner", status="active")
    assert [(row.category, row.value, row.source, row.scope) for row in active] == [
        ("diet", {"restriction": "海鲜"}, "user_explicit", "global"),
    ]
    assert active[0].evidence["quote"] == "海鲜我一概不碰"
    proposed = await store.list_items("semantic-api-owner", status="proposed")
    assert [(row.category, row.value, row.source) for row in proposed] == [
        ("interest", {"description": "摄影"}, "inferred"),
    ]
    traces = await TurnTraceStore(api_pool).rows(user_id="semantic-api-owner", days=1)
    spans = [span for row in traces for span in row["spans"]]
    assert any(
        span.get("purpose") == "resolver"
        and span.get("name") == "fake-memory-llm"
        and span.get("status") == "OK"
        and span.get("total_tokens") == 6
        and isinstance(span.get("duration_ms"), int)
        for span in spans
    )
    assert all(span.get("purpose") != "memory_parse" for span in spans)


@pytest.mark.asyncio
async def test_resolver_paused_cancels_parse_task_before_any_model_call(
    api_pool, monkeypatch,
):
    monkeypatch.setenv("TRIPFLOW_SEMANTIC_LLM_PARSE", "true")
    monkeypatch.setenv("TRIPFLOW_SEMANTIC_LLM_RELATION", "false")
    memory_llm = MemoryPurposeLLM([])
    runner, resolver, main = await _install_runner(
        main_script=["不该被调用"],
        resolver_script=[_intent("海鲜我一概不碰")],
        memory_llm=memory_llm,
    )

    async def paused_resolve(self, user_id, conversation_id, **kwargs):
        # No await: the parse task is cancelled before it gets a loop turn.
        return TurnResolution(
            intent=TurnIntent(
                kind="new_topic",
                rewritten=kwargs.get("message", ""),
                ambiguity=Ambiguity(
                    question="换成杭州，还是另开一趟？", options=["替换", "另开"],
                ),
            ),
            topic=None,
            topics=[],
            paused=True,
        )

    monkeypatch.setattr("src.agent.turn_service.TurnResolver.resolve", paused_resolve)
    events = await _post("海鲜我一概不碰", "paused-parse-owner")
    assert _event(events, "done") == [{"reason": "need_input"}]
    assert memory_llm.calls == []
    assert await MemoryStore(api_pool).list_items(
        "paused-parse-owner", status="active",
    ) == []


@pytest.mark.asyncio
async def test_resolver_error_leaves_no_memory_and_never_calls_retired_parse(
    api_pool, monkeypatch,
):
    monkeypatch.setenv("TRIPFLOW_SEMANTIC_LLM_PARSE", "true")
    monkeypatch.setenv("TRIPFLOW_SEMANTIC_LLM_RELATION", "false")
    memory_llm = MemoryPurposeLLM([])
    runner, resolver, main = await _install_runner(
        main_script=["不该被调用"],
        resolver_script=[],
        memory_llm=memory_llm,
    )

    async def raising_resolve(self, user_id, conversation_id, **kwargs):
        await asyncio.sleep(0)
        raise RuntimeError("resolver boom")

    monkeypatch.setattr("src.agent.turn_service.TurnResolver.resolve", raising_resolve)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/agent/chat", headers={**HEADERS, "X-User-Id": "raise-parse-owner"},
            json={"message": "海鲜我一概不碰"},
        )
    assert response.status_code == 500
    assert memory_llm.calls == []
    store = MemoryStore(api_pool)
    assert await store.list_items("raise-parse-owner", status="active") == []
    assert await store.list_items("raise-parse-owner", status="proposed") == []


@pytest.mark.asyncio
async def test_parse_flag_off_equals_2a_behaviour_and_makes_no_model_call(
    api_pool, monkeypatch,
):
    monkeypatch.setenv("TRIPFLOW_SEMANTIC_LLM_PARSE", "false")
    monkeypatch.setenv("TRIPFLOW_SEMANTIC_LLM_RELATION", "false")
    memory_llm = MemoryPurposeLLM([])
    runner, resolver, main = await _install_runner(
        main_script=["好的。", "好的。"],
        resolver_script=[_intent("海鲜我一概不碰"), _intent("牛肉我可以吃")],
        memory_llm=memory_llm,
    )
    events = await _post("海鲜我一概不碰", "parse-off-owner")
    assert _event(events, "done") == [{"reason": "completed"}]
    assert [
        call for call in memory_llm.calls if call["purpose"] == "memory_parse"
    ] == []
    store = MemoryStore(api_pool)
    assert await store.list_items("parse-off-owner", status="active") == []


@pytest.mark.asyncio
async def test_retired_parse_fallback_never_writes_or_calls_model(api_pool, monkeypatch):
    monkeypatch.setenv("TRIPFLOW_SEMANTIC_LLM_PARSE", "true")
    monkeypatch.setenv("TRIPFLOW_SEMANTIC_LLM_RELATION", "false")
    memory_llm = MemoryPurposeLLM([])
    runner, resolver, main = await _install_runner(
        main_script=["好的。"],
        resolver_script=[_intent("海鲜我一概不碰")],
        memory_llm=memory_llm,
    )
    events = await _post("海鲜我一概不碰", "parse-race-owner")
    assert _event(events, "done") == [{"reason": "completed"}]
    assert len(resolver.calls) == 1
    assert memory_llm.calls == []
    store = MemoryStore(api_pool)
    assert await store.list_items("parse-race-owner", status="active") == []
    assert await store.list_items("parse-race-owner", status="proposed") == []


@pytest.mark.asyncio
async def test_runtime_write_chain_makes_no_relation_call_and_keeps_both(
    api_pool, monkeypatch,
):
    monkeypatch.setenv("TRIPFLOW_SEMANTIC_LLM_PARSE", "false")
    monkeypatch.setenv("TRIPFLOW_SEMANTIC_LLM_RELATION", "true")
    base = MemoryStore(api_pool)
    old = (await base.apply_semantic_preferences(
        "relation-api-owner",
        [_candidate("interest", {"description": "参观博物馆"}, "我喜欢参观博物馆")],
        user_text="我喜欢参观博物馆",
    )).applied[0]
    app.state.search_index = FakeSearch({"relation-api-owner": [(old.id, 0.70)]})
    memory_llm = MemoryPurposeLLM([_relation_response(old.id, "conflict")])
    runner, resolver, main = await _install_runner(
        main_script=["好的，收到你的新说法。"],
        resolver_script=[_intent("我喜欢逛博物馆", [
            _candidate("interest", {"description": "逛博物馆"}, "我喜欢逛博物馆"),
        ])],
        memory_llm=memory_llm,
    )
    events = await _post("我喜欢逛博物馆", "relation-api-owner")
    assert _event(events, "done") == [{"reason": "completed"}]
    assert _event(events, "need_input") == []
    assert len(resolver.calls) == 1
    assert memory_llm.calls == []
    assert all(
        call["purpose"] != "memory_relation" for call in memory_llm.calls
    )
    traces = await TurnTraceStore(api_pool).rows(user_id="relation-api-owner", days=1)
    spans = [span for row in traces for span in row["spans"]]
    assert all(span.get("purpose") != "memory_relation" for span in spans)
    active = await base.list_items("relation-api-owner", status="active")
    assert len(active) == 2
    new_items = [item for item in active if item.id != old.id]
    assert len(new_items) == 1
    assert new_items[0].value == {"description": "逛博物馆"}
    old_after = await base.get("relation-api-owner", old.id)
    assert old_after.status == "active"
    assert old_after.evidence["quotes"] == ["我喜欢参观博物馆"]


# ---------------------------------------------------------------------------
# 2B.3 recorded eval gates and disagreement report
# ---------------------------------------------------------------------------


def test_recorded_offline_eval_prints_both_gates_and_disagreement_report(capsys):
    code = llm_eval_main([])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    output = captured.out
    assert "accuracy=97.2% (35/36)" in output
    assert "same=100.0%, compatible=100.0%, conflict=94.1%" in output
    assert "conflict -> compatible errors: 1" in output
    assert "accuracy=94.4% (17/18)" in output
    assert "same=100.0%, compatible=100.0%, conflict=83.3%" in output
    assert "Relation gate: PASS" in output
    assert "b paraphrase exact-match: 19/20 = 95.0%" in output
    assert "c non-personal false positives: 0 / 12" in output
    assert "d adversarial false positives: 0 / 14" in output
    assert "pre-filter pass rate: b=20/20, c=1/12, d=20/28" in output
    assert "Parse gate: PASS" in output
    assert "All-statement disagreement report" in output
    assert "Disagreements: 24" in output
    assert "Suggested default llm_relation=true" in output
    assert "Suggested default llm_parse=true" in output


def test_relation_eval_scores_overall_and_multivalued_confusion_matrix():
    pairs = __import__("evals.run_memory_semantic_evals", fromlist=["load_pairs"]).load_pairs(
        __import__("evals.run_memory_semantic_evals", fromlist=["DEFAULT_PAIRS"]).DEFAULT_PAIRS
    )
    records = json.loads(DEFAULT_RELATIONS.read_text(encoding="utf-8"))["results"]
    report = evaluate_relations(pairs, records)
    overall = report["overall"]
    assert overall["total"] == 36
    assert overall["correct"] == 35
    assert overall["accuracy"] == pytest.approx(35 / 36)
    assert overall["per_class"]["same"] == 1.0
    assert overall["per_class"]["compatible"] == 1.0
    assert overall["per_class"]["conflict"] == pytest.approx(16 / 17)
    assert overall["confusion"]["conflict"]["compatible"] == 1
    assert overall["conflict_to_compatible"] == 1
    multi = report["multi_valued"]
    assert multi["total"] == 18
    assert multi["correct"] == 17
    assert multi["per_class"]["conflict"] == pytest.approx(5 / 6)
    assert multi["conflict_to_compatible"] == 1
    assert report["gate_passed"] is True
    assert sum(row["category"] in MULTI_VALUED_CATEGORIES for row in report["rows"]) == 18

    # A failed call is reported as invalid, not silently counted as a class.
    broken = json.loads(json.dumps(records))
    first = sorted(broken)[0]
    broken[first] = {"raw": None, "error": "RuntimeError"}
    broken_report = evaluate_relations(pairs, broken)
    assert broken_report["overall"]["correct"] == 34
    assert broken_report["overall"]["confusion"][
        next(row["label"] for row in broken_report["rows"] if row["id"] == first)
    ]["invalid"] == 1


def test_parse_eval_scores_b_c_d_prefilter_and_disagreements():
    statements = json.loads(
        __import__("evals.run_memory_statement_evals", fromlist=["DEFAULT_STATEMENTS"])
        .DEFAULT_STATEMENTS.read_text(encoding="utf-8")
    )
    records = json.loads(DEFAULT_PARSE.read_text(encoding="utf-8"))["results"]
    report = evaluate_parse(statements, records)
    assert report["b_correct"] == 19
    assert report["b_total"] == 20
    assert report["b_accuracy"] == 0.95
    assert report["c_false_positives"] == 0
    assert report["c_total"] == 12
    assert report["d_false_positives"] == 0
    assert report["d_total"] == 28
    assert report["d_negative_total"] == 14
    assert report["d_positive_correct"] == 12
    assert report["prefilter"] == {
        "b": (20, 20), "c": (1, 12), "d": (20, 28),
    }
    assert report["trigger"] == {
        "b": (20, 20), "c": (1, 12), "d": (6, 28),
    }
    assert report["gate_passed"] is True
    assert len(report["rows"]) == 76
    disagreements = report["disagreements"]
    assert len(disagreements) == 24
    verdicts = {row["id"]: row["verdict"] for row in disagreements}
    assert verdicts["b01"] == "rule_gap (model_correct)"
    assert verdicts["b11"] == "rule_gap (model_error)"
    assert verdicts["a05"] == "model_error"
    assert verdicts["a08"] == "model_error"
    assert verdicts["d17"] == "model_error"
    assert verdicts["d21"] == "model_error"
    assert sum(1 for row in disagreements if row["verdict"].startswith("rule_gap")) == 20


def test_offline_eval_missing_recorded_outputs_exits_with_clear_message(
    tmp_path, capsys,
):
    code = llm_eval_main([
        "--relations", str(tmp_path / "missing-relations.json"),
        "--parse-file", str(tmp_path / "missing-parse.json"),
    ])
    captured = capsys.readouterr()
    assert code == 2
    assert "is missing" in captured.err
    assert "--live --record" in captured.err
