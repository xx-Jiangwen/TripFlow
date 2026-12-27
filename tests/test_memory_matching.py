"""Stage 2A deterministic write-time matching: rules, decisions, correction,
ask flow and undo (fakes and test database only, no network)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import pytest_asyncio

from src.agent import events as ev
from src.agent.intent import Ambiguity, TurnIntent
from src.agent.loop import AgentConfig, AgentRunner
from src.agent.resolver import TurnResolution
from src.agent.router import get_agent_runner
from src.agent.store import MySQLConversationStore
from src.observability.trace import TurnTraceStore
from src.api import app
from src.memory.matching import ExistingMemory, decide_write, match_answer
from src.memory.rules import (
    canonical_key,
    canonical_phrase,
    explicit_memories,
    human_value,
    polarity,
)
from src.memory.semantic import semantic_config
from src.memory.search import ElasticSearchIndex, document_for
from src.memory.store import MemoryStore
from src.plugin_host.registry import PluginRegistry
from src.plugin_host.runtime import PluginHost
from tests.agent_fakes import ScriptedLLM, parse_sse

HEADERS = {"X-Requested-With": "XMLHttpRequest"}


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


async def _write_candidate(
    store: MemoryStore,
    user: str,
    text: str,
    category: str,
    value: Any,
    *,
    quote: str | None = None,
    trip_id: str | None = None,
    conversation_id: str | None = None,
    turn_index: int | None = None,
    explicit: bool = True,
    confidence: float = 0.95,
    correction: bool = False,
):
    return await store.apply_semantic_preferences(
        user,
        [_candidate(
            category, value, quote or text, explicit=explicit,
            confidence=confidence, correction=correction,
        )],
        user_text=text,
        conversation_id=conversation_id,
        turn_index=turn_index,
        trip_id=trip_id,
    )


class FakeSimilaritySearch:
    """Injects write-time similarities without any embedding call or ES."""

    def __init__(self, by_category: dict[str, list[tuple[str, float]]]):
        self.by_category = by_category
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
        return list(self.by_category.get(category, []))[:k]


# ---------------------------------------------------------------------------
# 2A.2 rules: patterns, priority, clause splitting, canonical keys
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("我对虾过敏", ("diet", "不吃 虾", "negative")),
        ("我吃花生会过敏", ("diet", "不吃 花生", "negative")),
        ("我的家在上海", ("home", "上海", "positive")),
        ("我更喜欢山水风景", ("interest", "喜欢 山水风景", "positive")),
        ("我不喜欢早起", ("interest", "不喜欢 早起", "negative")),
        ("我讨厌人多的地方", ("interest", "不喜欢 人多的地方", "negative")),
        ("我腿脚不太好", ("mobility", "不能 腿脚不好", "negative")),
        ("腿脚不好", ("mobility", "不能 腿脚不好", "negative")),
        ("腿脚不便", ("mobility", "不能 腿脚不好", "negative")),
        ("我不能走太久", ("mobility", "不能 走太久", "negative")),
        ("我走不了很长的路", ("mobility", "不能 走太久", "negative")),
    ],
)
def test_new_patterns_positive(text, expected):
    found = explicit_memories(text)
    assert len(found) == 1
    item = found[0]
    assert (
        item.category,
        canonical_key(item.category, item.value),
        polarity(item.category, item.value),
    ) == expected


@pytest.mark.parametrize(
    "text",
    [
        "我朋友对虾过敏",
        "我朋友吃花生会过敏",
        "他住在上海",
        "我朋友更喜欢山水风景",
        "我朋友不喜欢早起",
    ],
)
def test_new_patterns_do_not_fire_for_other_people(text):
    assert explicit_memories(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "我朋友不吃辣",
        "我爸妈不能吃辣",
        "我老公不吃海鲜",
        "我不是不吃辣",
        "我并非不能吃牛肉",
        "我朋友腿脚不太好",
        "我腿脚很好",
        "我朋友不喜欢早起",
        "我不讨厌旅行",
    ],
)
def test_adjacency_third_person_and_double_negation_produce_nothing(text):
    assert explicit_memories(text) == []


def test_priority_keeps_one_category_per_clause():
    found = explicit_memories("我喜欢慢节奏旅行")
    assert [(item.category, item.value) for item in found] == [
        ("pace", {"preference": "慢"}),
    ]


def test_clause_splitting_yields_one_memory_per_clause_with_clause_evidence():
    found = explicit_memories("我不吃海鲜，这次带老人一起出行。我住在上海")
    assert [(item.category, item.value, item.evidence) for item in found] == [
        ("diet", {"restriction": "海鲜"}, "我不吃海鲜"),
        ("companion", {"description": "老人"}, "这次带老人一起出行"),
        ("home", {"description": "上海"}, "我住在上海"),
    ]


def test_priority_diet_over_mobility_in_one_clause():
    found = explicit_memories("我腿脚不便我不吃海鲜")
    assert len(found) == 1 and found[0].category == "diet"


def test_correction_cue_is_detected_only_for_explicit_cues():
    assert explicit_memories("我其实能吃牛肉了")[0].correction is True
    assert explicit_memories("我不再吃海鲜了")[0].correction is True
    assert explicit_memories("记错了，我能吃牛肉")[0].correction is True
    assert explicit_memories("纠正一下，我能吃牛肉")[0].correction is True
    assert explicit_memories("我能吃牛肉")[0].correction is False
    assert explicit_memories("我其实吃海鲜")[0].correction is False


def test_interest_correction_strips_trailing_le():
    found = explicit_memories("我其实喜欢早起了")
    assert len(found) == 1
    item = found[0]
    assert item.category == "interest" and item.correction is True
    assert item.value == {"description": "早起"}


@pytest.mark.parametrize(
    "text",
    ["我提重物没问题", "我爬楼梯没问题", "我站太久没问题", "我走太久没问题"],
)
def test_mobility_requires_negation_for_activity_limits(text):
    assert explicit_memories(text) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("我不能提重物", ("mobility", "提重物", "negative")),
        ("我走不了很长的路", ("mobility", "走太久", "negative")),
        ("我走路比较慢", ("mobility", "走路比较慢", "negative")),
        ("我行动不便", ("mobility", "行动不便", "negative")),
        ("我腿脚不太好", ("mobility", "腿脚不好", "negative")),
        ("我需要使用轮椅", ("mobility", "轮椅", "negative")),
    ],
)
def test_mobility_keeps_supported_limitations(text, expected):
    found = explicit_memories(text)
    assert len(found) == 1
    item = found[0]
    assert (
        item.category,
        canonical_key(item.category, item.value).split("不能 ", 1)[1],
        polarity(item.category, item.value),
    ) == expected


@pytest.mark.parametrize(
    "text",
    ["我和朋友聊天", "我和家人商量一下", "我跟朋友吃饭"],
)
def test_companion_with_person_requires_trip_context(text):
    assert explicit_memories(text) == []


def test_companion_with_person_matches_when_trip_context_is_present():
    found = explicit_memories("我和朋友一起去成都")
    assert [(item.category, item.value) for item in found] == [
        ("companion", {"description": "朋友"}),
    ]
    assert explicit_memories("这次带老人一起出行")[0].value == {"description": "老人"}
    assert explicit_memories("这次带孩子一起出行")[0].value == {"description": "孩子"}
    assert explicit_memories("我们带着孩子旅行")[0].value == {"description": "孩子"}
    assert explicit_memories("同行的人里有小孩")[0].value == {"description": "孩子"}


@pytest.mark.parametrize("text", ["我对海鲜不过敏", "我对花生不过敏"])
def test_negated_allergy_produces_nothing(text):
    assert explicit_memories(text) == []


@pytest.mark.parametrize("text", ["我吃素", "我坚持吃素", "我吃斋"])
def test_vegetarian_statements_are_religious_diet_restrictions(text):
    found = explicit_memories(text)
    assert len(found) == 1
    item = found[0]
    assert item.category == "diet"
    assert polarity(item.category, item.value) == "negative"
    assert canonical_key(item.category, item.value) == "不吃 素食"
    assert item.value == {"religious": "素食", "restriction": "宗教饮食"}


def test_religious_diet_keys_distinguish_halal_and_vegetarian():
    halal = {"religious": "清真", "restriction": "宗教饮食"}
    veg = {"religious": "素食", "restriction": "宗教饮食"}
    assert canonical_key("diet", halal) == "不吃 清真"
    assert canonical_key("diet", veg) == "不吃 素食"
    assert canonical_key("diet", halal) != canonical_key("diet", veg)
    assert canonical_phrase("diet", halal) == "饮食 不吃 清真"
    assert canonical_phrase("diet", veg) == "饮食 不吃 素食"


@pytest.mark.parametrize(
    "prefix",
    [
        "这个", "那个", "这家", "那家", "这次", "这趟", "这样的", "这种",
        "你的", "你们", "我们的", "它", "他", "她",
    ],
)
def test_interest_topic_with_demonstrative_produces_nothing(prefix):
    assert explicit_memories(f"我喜欢{prefix}安排") == []


@pytest.mark.parametrize(
    "text", ["我喜欢这个安排", "我喜欢这家酒店", "我喜欢这样的行程"],
)
def test_interest_demonstrative_sentences_produce_nothing(text):
    assert explicit_memories(text) == []


def test_interest_keeps_concrete_topic():
    found = explicit_memories("我喜欢博物馆")
    assert [(item.category, item.value) for item in found] == [
        ("interest", {"description": "博物馆"}),
    ]


@pytest.mark.parametrize(
    "person",
    [
        "室友", "同学", "邻居", "哥哥", "姐姐", "弟弟", "妹妹", "儿子",
        "女儿", "叔叔", "阿姨", "舅舅", "姑姑", "男朋友", "女朋友",
        "朋友", "同事", "家人",
    ],
)
def test_pace_does_not_fire_for_third_person_subject(person):
    assert explicit_memories(f"我{person}不想太累") == []


@pytest.mark.parametrize(
    "text", ["我室友不想太累", "这个团不想太累"],
)
def test_pace_requires_first_person_or_trip_subject(text):
    assert explicit_memories(text) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("我不想太累", {"preference": "慢"}),
        ("这次别太赶", {"preference": "慢"}),
        ("行程轻松一点", {"preference": "慢"}),
    ],
)
def test_pace_keeps_first_person_and_trip_subject_sentences(text, expected):
    found = explicit_memories(text)
    assert len(found) == 1
    assert found[0].category == "pace" and found[0].value == expected


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("改成新的", "改成新的"),
        ("我选改成新的", "改成新的"),
        ("那就改成新的吧", "改成新的"),
        ("选 改成新的！", "改成新的"),
        ("要两条都留啊", "两条都留"),
        ("同一个意思了", "同一个意思"),
        ("我选同一个意思", "同一个意思"),
        ("  两 条 都 留  ", "两条都留"),
        ("不要改成新的", None),
        ("把酒店改成新的", None),
        ("先别改成新的，两条都留", None),
        ("别改成新的哦", None),
        ("我觉得还是不要改成新的", None),
        ("", None),
    ],
)
def test_match_answer_requires_the_whole_normalized_option(message, expected):
    question = {
        "kind": "memory",
        "options": ["改成新的", "同一个意思", "两条都留"],
    }
    assert match_answer(question, message) == expected


def test_canonical_phrases_match_the_contract():
    assert canonical_phrase("diet", {"restriction": "海鲜"}) == "饮食 不吃 海鲜"
    assert canonical_phrase("diet", {"accepts": "牛肉"}) == "饮食 吃 牛肉"
    assert canonical_phrase("home", {"description": "上海"}) == "常住地 上海"
    assert canonical_phrase("pace", {"preference": "慢"}) == "节奏 慢"
    assert canonical_phrase("companion", {"description": "老人"}) == "同行 老人"
    assert canonical_phrase("mobility", {"limitation": "走太久"}) == "行动能力 不能 走太久"
    assert canonical_phrase(
        "interest", {"description": "博物馆"},
    ) == "兴趣 喜欢 博物馆"
    assert canonical_phrase(
        "interest", {"description": "早起", "polarity": "negative"},
    ) == "兴趣 不喜欢 早起"


@pytest.mark.parametrize(
    ("category", "old_value", "expected"),
    [
        ("diet", {"restriction": "海鲜的东西"}, "不吃 海鲜"),
        ("diet", {"accepts": "牛肉的东西"}, "吃 牛肉"),
        ("diet", {"religious": "清真", "restriction": "宗教饮食"}, "不吃 清真"),
        ("diet", {"religious": "素食", "restriction": "宗教饮食"}, "不吃 素食"),
        ("mobility", {"limitation": "我走不了很长的路"}, "不能 走太久"),
        ("mobility", {"limitation": "我需要使用轮椅"}, "不能 轮椅"),
        ("interest", {"description": "我喜欢参观博物馆"}, "喜欢 参观博物馆"),
        ("interest", {"description": "我讨厌人多的地方"}, "不喜欢 人多的地方"),
        ("home", {"description": "我住在上海"}, "上海"),
        ("home", {"description": "我的家在杭州"}, "杭州"),
        ("home", {"description": "我来自成都"}, "成都"),
        ("companion", {"description": "这次带老人一起出行"}, "老人"),
        ("companion", {"description": "同行的人里有小孩"}, "孩子"),
        ("pace", {"preference": "我希望行程轻松一点"}, "慢"),
        ("pace", {"preference": "我喜欢慢节奏旅行"}, "慢"),
        ("pace", {"preference": "赶很多景点"}, "快"),
        ("pace", {"preference": "节奏适中"}, "适中"),
    ],
)
def test_canonical_key_derives_from_old_whole_phrase_rows(category, old_value, expected):
    assert canonical_key(category, old_value) == expected


@pytest.mark.parametrize(
    ("category", "value"),
    [
        ("interest", {"name": "寺庙"}),
        ("pace", {"preference": "随便"}),
        ("home", {"description": "   "}),
        ("companion", {"description": "一只猫"}),
        ("note", {"text": "anything"}),
    ],
)
def test_canonical_key_unknown_values_return_none(category, value):
    assert canonical_key(category, value) is None


def test_memory_document_content_is_the_canonical_phrase():
    row = {
        "id": "m1", "user_id": "u", "scope": "global", "trip_id": None,
        "category": "diet", "value": {"restriction": "海鲜"},
        "source": "user_explicit", "status": "active",
    }
    assert document_for("memory_items", row)["content"] == "饮食 不吃 海鲜"
    legacy = {**row, "category": "interest", "value": {"name": "寺庙"}}
    assert document_for("memory_items", legacy)["content"].startswith("interest ")


@pytest.mark.asyncio
async def test_es_find_similar_memory_converts_cosine_score_and_filters_scope():
    class _ES:
        def __init__(self):
            self.calls: list[dict[str, Any]] = []

        async def search(self, **kwargs):
            self.calls.append(kwargs)
            return {"hits": {"hits": [
                {"_source": {"memory_id": "m1"}, "_score": 0.95},
            ]}}

    class _Provider:
        model = "fake"
        dimensions = 3

        async def embed(self, texts):
            return [[1.0, 0.0, 0.0] for _ in texts]

    es = _ES()
    index = ElasticSearchIndex(
        es, names={"memory_items": "test_memory_items"},
        embedding_dimensions=3, embedding_provider=_Provider(),
    )
    index._initialized = True
    hits = await index.find_similar_memory(
        "u1", "兴趣 喜欢 逛博物馆", category="interest",
        scope="trip", trip_id="trip-1", k=3,
    )
    assert hits == [("m1", pytest.approx(0.90))]
    filters = es.calls[0]["knn"]["filter"]["bool"]["filter"]
    assert {"term": {"category": "interest"}} in filters
    assert {"term": {"scope": "trip"}} in filters
    assert {"term": {"trip_id": "trip-1"}} in filters
    assert {"term": {"status": "active"}} in filters


def test_statement_eval_fixture_counts_report_and_wrong_hit_exit(capsys, tmp_path):
    from evals.run_memory_statement_evals import (
        DEFAULT_STATEMENTS,
        main as statement_main,
        run_report,
    )

    statements = json.loads(DEFAULT_STATEMENTS.read_text(encoding="utf-8"))
    assert len(statements) == 76
    groups = {
        group: sum(1 for row in statements if row["group"] == group)
        for group in ("rule", "paraphrase", "non_personal", "d")
    }
    assert groups == {
        "rule": 16, "paraphrase": 20, "non_personal": 12, "d": 28,
    }
    report = run_report(statements)
    assert report["wrong_hits"] == []
    assert len(report["correct_hits"]) == 25
    assert len(report["correct_rejections"]) == 31
    assert len(report["correct_hits"]) + len(report["correct_rejections"]) == 56
    assert len(report["misses"]) == 20
    assert statement_main([]) == 0
    captured = capsys.readouterr()
    assert "wrong hits:        0" in captured.out
    assert "Misses (rule gaps):" in captured.out

    # A synthesis hit where null was expected is a wrong hit and exits non-zero.
    bad = [
        {"id": "bad1", "text": "我朋友不吃辣", "expected": None},
    ]
    # Make the rule hit by using the user's own statement but expecting null.
    bad[0]["text"] = "我不吃海鲜"
    from evals.run_memory_statement_evals import render
    bad_report = run_report(bad)
    assert bad_report["wrong_hits"] == ["bad1"]
    assert "Wrong hits:" in render(bad_report)
    path = tmp_path / "bad-statements.json"
    path.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    assert statement_main(["--statements", str(path)]) == 1


def test_semantic_thresholds_come_from_config_and_env(monkeypatch, tmp_path):
    monkeypatch.delenv("TRIPFLOW_SEMANTIC_NEAR", raising=False)
    monkeypatch.delenv("TRIPFLOW_SEMANTIC_SAME", raising=False)
    monkeypatch.delenv("TRIPFLOW_SEMANTIC_LLM_PARSE", raising=False)
    monkeypatch.delenv("TRIPFLOW_SEMANTIC_LLM_RELATION", raising=False)
    cfg = semantic_config({"memory": {"semantic": {
        "near": 0.4, "same": 0.9, "llm_parse": False, "llm_relation": False,
        "merge_pairs_per_run": 5,
    }}})
    assert cfg == {
        "near": 0.4, "same": 0.9, "llm_parse": False,
        "llm_relation": False, "merge_pairs_per_run": 5,
    }
    monkeypatch.setenv("TRIPFLOW_SEMANTIC_NEAR", "0.55")
    monkeypatch.setenv("TRIPFLOW_SEMANTIC_SAME", "0.91")
    monkeypatch.setenv("TRIPFLOW_SEMANTIC_LLM_PARSE", "true")
    monkeypatch.setenv("TRIPFLOW_SEMANTIC_LLM_RELATION", "1")
    overridden = semantic_config({"memory": {"semantic": {"near": 0.4, "same": 0.9}}})
    assert overridden == {
        "near": 0.55, "same": 0.91,
        "llm_parse": True, "llm_relation": True, "merge_pairs_per_run": 5,
    }
    monkeypatch.delenv("TRIPFLOW_SEMANTIC_NEAR")
    monkeypatch.delenv("TRIPFLOW_SEMANTIC_SAME")
    monkeypatch.delenv("TRIPFLOW_SEMANTIC_LLM_PARSE")
    monkeypatch.delenv("TRIPFLOW_SEMANTIC_LLM_RELATION")
    assert semantic_config()["near"] == 0.40
    assert semantic_config()["same"] == 0.86


# ---------------------------------------------------------------------------
# 2A.4 decision table: one test per row
# ---------------------------------------------------------------------------


def _existing(memory_id, category, value, similarity=None, key="auto"):
    return ExistingMemory(
        id=memory_id,
        category=category,
        value=value,
        key=canonical_key(category, value) if key == "auto" else key,
        polarity=polarity(category, value),
        similarity=similarity,
    )


def test_decision_table_row1_no_existing_creates():
    plan = decide_write(
        [], category="diet", value={"restriction": "海鲜"},
        correction=False, same_threshold=0.90,
    )
    assert (plan.relation, plan.create, plan.archive_ids, plan.question_kind) == (
        "create", True, [], None,
    )
    assert plan.reason == "row1_no_existing"


def test_decision_table_row2_equal_canonical_key_appends():
    existing = _existing(
        "m1", "diet", {"restriction": "海鲜"},
    )
    plan = decide_write(
        [existing], category="diet", value={"restriction": "海鲜"},
        correction=False, same_threshold=0.90,
    )
    assert (plan.relation, plan.create, plan.append_to, plan.question_kind) == (
        "same", False, "m1", None,
    )
    assert plan.reason == "row2_canonical_key_equal"


def test_decision_table_row3_same_value_opposite_polarity_without_cue_conflicts():
    existing = _existing("m1", "diet", {"restriction": "海鲜"})
    plan = decide_write(
        [existing], category="diet", value={"accepts": "海鲜"},
        correction=False, same_threshold=0.90,
    )
    assert (
        plan.relation, plan.create, plan.archive_ids,
        plan.question_kind, plan.question_against,
    ) == ("conflict", True, [], "conflict", "m1")
    assert plan.reason == "row3_same_value_opposite_polarity"


def test_decision_table_row4_correction_archives_target_and_creates():
    existing = _existing("m1", "diet", {"restriction": "牛肉"})
    plan = decide_write(
        [existing], category="diet", value={"accepts": "牛肉"},
        correction=True, same_threshold=0.90,
    )
    assert (
        plan.relation, plan.create, plan.archive_ids, plan.question_kind,
    ) == ("correction", True, ["m1"], None)
    assert plan.reason == "row4_correction_target"


def test_decision_table_row5_single_valued_different_value_conflicts():
    existing = _existing("m1", "home", {"description": "上海"})
    plan = decide_write(
        [existing], category="home", value={"description": "杭州"},
        correction=False, same_threshold=0.90,
    )
    assert (
        plan.relation, plan.create, plan.question_kind, plan.question_against,
    ) == ("conflict", True, "conflict", "m1")
    assert plan.reason == "row5_single_valued_different_value"


def test_decision_table_row6_multi_valued_same_polarity_high_similarity_asks_same():
    existing = _existing(
        "m1", "interest", {"description": "参观博物馆"}, similarity=0.95,
    )
    plan = decide_write(
        [existing], category="interest", value={"description": "逛博物馆"},
        correction=False, same_threshold=0.90,
    )
    assert (
        plan.relation, plan.create, plan.question_kind, plan.question_against,
    ) == ("same?", True, "same", "m1")
    assert plan.reason == "row6_multi_valued_high_similarity"


def test_decision_table_row7_multi_valued_otherwise_is_compatible():
    existing = _existing(
        "m1", "interest", {"description": "参观博物馆"}, similarity=0.70,
    )
    plan = decide_write(
        [existing], category="interest", value={"description": "逛博物馆"},
        correction=False, same_threshold=0.90,
    )
    assert (
        plan.relation, plan.create, plan.question_kind,
    ) == ("compatible", True, None)
    assert plan.reason == "row7_multi_valued_compatible"


def test_decision_table_row8_unknown_old_key_is_different_never_silently_merged():
    unknown_high = _existing(
        "m1", "interest", {"name": "寺庙"}, similarity=0.96, key=None,
    )
    plan = decide_write(
        [unknown_high], category="interest", value={"description": "博物馆"},
        correction=False, same_threshold=0.90,
    )
    assert plan.create is True and plan.append_to is None
    assert plan.question_kind == "same"
    assert plan.reason == "row8_unknown_key_high_similarity"

    unknown_low = ExistingMemory(
        id="m2", category="interest", value={"name": "寺庙"},
        key=None, polarity="positive", similarity=0.50,
    )
    plan_low = decide_write(
        [unknown_low], category="interest", value={"description": "博物馆"},
        correction=False, same_threshold=0.90,
    )
    assert plan_low.relation == "compatible" and plan_low.create is True

    unknown_home = ExistingMemory(
        id="m3", category="home", value={"name": "上海"},
        key=None, polarity="positive", similarity=0.99,
    )
    plan_home = decide_write(
        [unknown_home], category="home", value={"description": "杭州"},
        correction=False, same_threshold=0.90,
    )
    assert plan_home.relation == "conflict" and plan_home.question_kind == "conflict"


# ---------------------------------------------------------------------------
# Store-level matching, correction and evidence
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_store_row2_appends_quote_and_keeps_at_most_five(trip_pool):
    store = MemoryStore(trip_pool)
    first = (await _write_candidate(
        store, "evidence-owner", "我不吃海鲜", "diet",
        {"restriction": "海鲜"},
    )).applied[0]
    for _ in range(6):
        outcome = await _write_candidate(
            store, "evidence-owner", "我不吃海鲜", "diet",
            {"restriction": "海鲜"},
        )
        assert outcome.applied[0].id == first.id
        assert outcome.questions == []
    active = await store.list_items("evidence-owner", status="active")
    assert len(active) == 1
    assert len(active[0].evidence["quotes"]) == 5
    assert active[0].evidence["quote"] == "我不吃海鲜"


@pytest.mark.asyncio
async def test_trip_scoped_write_without_trip_id_does_not_compare_with_other_trip(
    trip_pool,
):
    store = MemoryStore(trip_pool)
    trip_a_pace = (await _write_candidate(
        store, "cross-trip-owner", "这次不想太累", "pace",
        {"preference": "慢"}, quote="不想太累",
        conversation_id="c1", turn_index=1, trip_id="trip-A",
    )).applied[0]
    assert trip_a_pace.trip_id == "trip-A"

    outcome = await _write_candidate(
        store, "cross-trip-owner", "这次不想太累", "pace",
        {"preference": "慢"}, quote="不想太累",
        conversation_id="c2", turn_index=2, trip_id=None,
    )
    assert outcome.questions == []
    assert len(outcome.applied) == 1
    created = outcome.applied[0]
    assert created.id != trip_a_pace.id
    assert created.trip_id is None
    assert created.category == "pace"
    active = await store.list_items("cross-trip-owner", status="active")
    assert {item.id for item in active} == {trip_a_pace.id, created.id}


@pytest.mark.asyncio
async def test_negated_or_qualified_answer_does_not_resolve_memory_choice(trip_pool):
    store = MemoryStore(trip_pool)
    old = (await _write_candidate(
        store, "answer-safety-owner", "我住在上海", "home",
        {"description": "上海"},
    )).applied[0]
    outcome = await _write_candidate(
        store, "answer-safety-owner", "我住在杭州", "home",
        {"description": "杭州"},
    )
    question = outcome.questions[0].pending_payload()
    for message in ("不要改成新的", "把酒店改成新的", "先别改成新的，两条都留"):
        result = await store.resolve_memory_choice(
            "answer-safety-owner", question, message,
        )
        assert result.answered is False
    active = await store.list_items("answer-safety-owner", status="active")
    assert {item.value["description"] for item in active} == {"上海", "杭州"}
    assert (await store.get("answer-safety-owner", old.id)).status == "active"


@pytest.mark.asyncio
async def test_store_creates_new_item_before_asking_conflict(trip_pool):
    store = MemoryStore(trip_pool)
    old = (await _write_candidate(
        store, "conflict-owner", "我住在上海", "home",
        {"description": "上海"},
    )).applied[0]
    outcome = await _write_candidate(
        store, "conflict-owner", "我住在杭州", "home",
        {"description": "杭州"},
    )
    assert len(outcome.questions) == 1
    question = outcome.questions[0]
    assert question.kind == "conflict"
    assert question.existing_id == old.id
    assert question.new_id == outcome.applied[0].id
    assert question.question == (
        "你之前记的是『上海』，这次说的是『杭州』。要改成新的，还是两条都留？"
    )
    assert question.options == ("改成新的", "两条都留")
    active = await store.list_items("conflict-owner", status="active")
    assert {item.id for item in active} == {old.id, outcome.applied[0].id}


@pytest.mark.asyncio
async def test_store_row6_uses_injected_similarity_and_threshold(trip_pool):
    base = MemoryStore(trip_pool)
    old = (await _write_candidate(
        base, "similar-owner", "我喜欢参观博物馆", "interest",
        {"description": "参观博物馆"},
    )).applied[0]
    fake = FakeSimilaritySearch({"interest": [(old.id, 0.95)]})
    store = MemoryStore(trip_pool, search=fake)
    outcome = await _write_candidate(
        store, "similar-owner", "我喜欢逛博物馆", "interest",
        {"description": "逛博物馆"},
    )
    assert fake.calls and fake.calls[0]["text"] == "兴趣 喜欢 逛博物馆"
    assert outcome.questions and outcome.questions[0].kind == "same"
    assert outcome.questions[0].question == (
        "你之前记的是『喜欢 参观博物馆』，这次说的是『喜欢 逛博物馆』。"
        "是同一个意思吗？"
    )
    assert outcome.questions[0].options == ("同一个意思", "两条都留")
    # Below the configured 0.90 threshold the same pair is compatible instead.
    low_old = (await _write_candidate(
        base, "similar-owner-low", "我喜欢参观博物馆", "interest",
        {"description": "参观博物馆"},
    )).applied[0]
    low_fake = FakeSimilaritySearch({"interest": [(low_old.id, 0.70)]})
    low_store = MemoryStore(trip_pool, search=low_fake)
    low_outcome = await _write_candidate(
        low_store, "similar-owner-low", "我喜欢逛博物馆", "interest",
        {"description": "逛博物馆"},
    )
    assert low_outcome.questions == []
    assert low_outcome.trace[0]["relation"] == "compatible"


@pytest.mark.asyncio
async def test_correction_archives_only_matching_opposite_polarity_item(trip_pool):
    store = MemoryStore(trip_pool)
    seafood = (await _write_candidate(
        store, "correction-owner", "我不吃海鲜", "diet",
        {"restriction": "海鲜"},
    )).applied[0]
    beef = (await _write_candidate(
        store, "correction-owner", "我不吃牛肉", "diet",
        {"restriction": "牛肉"},
    )).applied[0]
    outcome = await _write_candidate(
        store, "correction-owner", "我其实能吃牛肉了", "diet",
        {"accepts": "牛肉"}, correction=True,
    )
    assert outcome.archived == [beef.id]
    assert outcome.questions == []
    assert (await store.get("correction-owner", beef.id)).status == "archived"
    assert (await store.get("correction-owner", seafood.id)).status == "active"
    active = await store.list_items("correction-owner", status="active")
    assert any(item.value == {"accepts": "牛肉"} for item in active)
    assert not any(item.value == {"restriction": "牛肉"} for item in active)


@pytest.mark.asyncio
async def test_without_cue_archives_nothing_and_asks_conflict(trip_pool):
    store = MemoryStore(trip_pool)
    beef = (await _write_candidate(
        store, "no-cue-owner", "我不吃牛肉", "diet",
        {"restriction": "牛肉"},
    )).applied[0]
    outcome = await _write_candidate(
        store, "no-cue-owner", "我能吃牛肉", "diet",
        {"accepts": "牛肉"},
    )
    assert outcome.archived == []
    assert (await store.get("no-cue-owner", beef.id)).status == "active"
    assert outcome.questions and outcome.questions[0].kind == "conflict"


@pytest.mark.asyncio
async def test_correction_without_matching_target_creates_and_archives_nothing(trip_pool):
    store = MemoryStore(trip_pool)
    seafood = (await _write_candidate(
        store, "no-target-owner", "我不吃海鲜", "diet",
        {"restriction": "海鲜"},
    )).applied[0]
    outcome = await _write_candidate(
        store, "no-target-owner", "我其实能吃牛肉了", "diet",
        {"accepts": "牛肉"}, correction=True,
    )
    assert outcome.archived == []
    assert outcome.questions == []
    assert (await store.get("no-target-owner", seafood.id)).status == "active"
    assert any(item.value == {"accepts": "牛肉"} for item in outcome.applied)


@pytest.mark.asyncio
async def test_empty_semantic_plan_never_revives_regex_or_fuzzy_writing(trip_pool):
    store = MemoryStore(trip_pool)
    seafood = (await _write_candidate(
        store, "no-candidate-owner", "我不吃海鲜", "diet",
        {"restriction": "海鲜"},
    )).applied[0]
    outcome = await store.apply_semantic_preferences(
        "no-candidate-owner", [],
        user_text="我其实想换个方式了，我喜欢博物馆",
    )
    assert outcome.archived == [] and outcome.applied == []
    assert outcome.trace == []
    assert (await store.get("no-candidate-owner", seafood.id)).status == "active"


@pytest.mark.asyncio
async def test_confirm_candidates_dedupes_by_canonical_key(trip_pool):
    store = MemoryStore(trip_pool)
    # Existing active global row written with the old whole-phrase shape.
    await store.create(
        "promote-owner", category="home", value={"description": "我住在上海"},
        source="user_confirmed", status="active", scope="global",
    )
    for number in range(3):
        await store.create(
            "promote-owner", category="home", value={"description": "上海"},
            source="user_explicit", status="active", scope="trip",
            trip_id=f"trip-{number}",
        )
    candidates = [
        candidate for candidate in await store.candidates("promote-owner")
        if candidate.category == "home"
    ]
    assert len(candidates) == 1
    assert await store.confirm_candidates("promote-owner", [candidates[0].id]) == []


# ---------------------------------------------------------------------------
# API ask flow, no-model answer turn and resolver coexistence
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


async def _install_runner(main_script: list[Any], resolver_script: list[Any]):
    registry = await PluginRegistry().load()
    resolver = ScriptedLLM(list(resolver_script))
    main = ScriptedLLM(list(main_script))
    extractor = ScriptedLLM([json.dumps({"memories": []})] * 8)
    runner = AgentRunner(
        main, PluginHost(registry), AgentConfig(),
        resolver_llm=resolver, memory_llm=extractor,
    )
    app.dependency_overrides[get_agent_runner] = lambda: runner
    return runner, resolver, main, extractor


def _intent(
    message: str, candidates: list[dict[str, Any]] | None = None,
) -> str:
    return json.dumps({
        "intent": "continue", "topic_target": "current", "topic_id": None,
        "rewritten": message, "patches": [], "clarification": None,
        "confidence": 0.95, "evidence": [], "guide_queries": [], "related": [],
        "needs_history": False,
        "preference_candidates": candidates or [],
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
    return [data for event_name, data in events if event_name == name]


@pytest.mark.asyncio
async def test_ask_conflict_question_does_not_pause_and_replace_answer_uses_no_model_call(
    api_pool,
):
    runner, resolver, main, _ = await _install_runner(
        ["好的，记下了。", "好的，收到你的新说法。"],
        [
            _intent("我住在上海", [
                _candidate("home", {"description": "上海"}, "我住在上海"),
            ]),
            _intent("我住在杭州", [
                _candidate("home", {"description": "杭州"}, "我住在杭州"),
            ]),
        ],
    )
    first = await _post("我住在上海", "ask-replace-owner")
    cid = _event(first, "session")[0]["session_id"]
    assert _event(first, "need_input") == []
    assert len(_event(first, "memory_applied")) == 1

    second = await _post("我住在杭州", "ask-replace-owner", cid)
    questions = _event(second, "need_input")
    assert questions == [{
        "question": "你之前记的是『上海』，这次说的是『杭州』。要改成新的，还是两条都留？",
        "options": ["改成新的", "两条都留"],
        "field": "memory",
        "input_type": "text",
    }]
    assert _event(second, "done") == [{"reason": "completed"}]
    text = "".join(data.get("delta", "") for data in _event(second, "text_delta"))
    assert "收到你的新说法" in text and "已记住" in text
    applied = _event(second, "memory_applied")[0]
    assert len(applied) == 1 and applied[0]["category"] == "home"
    store = MemoryStore(api_pool)
    active = await store.list_items("ask-replace-owner", status="active")
    assert {item.value["description"] for item in active} == {"上海", "杭州"}
    assert resolver.calls and main.calls and len(resolver.calls) == 2 and len(main.calls) == 2

    third = await _post("改成新的", "ask-replace-owner", cid)
    assert _event(third, "need_input") == []
    assert _event(third, "done") == [{"reason": "completed"}]
    confirmation = "".join(
        data.get("delta", "") for data in _event(third, "text_delta")
    )
    assert "已改成新的" in confirmation
    # The answer is host work: neither resolver nor main model was called.
    assert len(resolver.calls) == 2 and len(main.calls) == 2
    active = await store.list_items("ask-replace-owner", status="active")
    assert [item.value["description"] for item in active] == ["杭州"]
    archived = await store.list_items("ask-replace-owner", status="archived")
    assert [item.value["description"] for item in archived] == ["上海"]


@pytest.mark.asyncio
async def test_ask_same_question_merge_archives_new_and_appends_quote_without_model(
    api_pool, monkeypatch,
):
    monkeypatch.setenv("TRIPFLOW_SEMANTIC_LLM_PARSE", "false")
    monkeypatch.setenv("TRIPFLOW_SEMANTIC_LLM_RELATION", "false")
    base = MemoryStore(api_pool)
    old = (await _write_candidate(
        base, "ask-merge-owner", "我喜欢参观博物馆", "interest",
        {"description": "参观博物馆"},
    )).applied[0]
    fake = FakeSimilaritySearch({"interest": [(old.id, 0.95)]})
    app.state.search_index = fake
    runner, resolver, main, _ = await _install_runner(
        ["好的，这个兴趣记下了。"],
        [_intent("我喜欢逛博物馆", [
            _candidate(
                "interest", {"description": "逛博物馆"}, "我喜欢逛博物馆",
                confidence=0.95,
            ),
        ])],
    )
    first = await _post("我喜欢逛博物馆", "ask-merge-owner")
    cid = _event(first, "session")[0]["session_id"]
    assert _event(first, "need_input") == [{
        "question": (
            "你之前记的是『喜欢 参观博物馆』，这次说的是『喜欢 逛博物馆』。"
            "是同一个意思吗？"
        ),
        "options": ["同一个意思", "两条都留"],
        "field": "memory",
        "input_type": "text",
    }]
    new_id = _event(first, "memory_applied")[0][0]["id"]
    assert len(resolver.calls) == 1 and len(main.calls) == 1

    second = await _post("同一个意思", "ask-merge-owner", cid)
    assert _event(second, "done") == [{"reason": "completed"}]
    assert len(resolver.calls) == 1 and len(main.calls) == 1
    store = MemoryStore(api_pool)
    old_after = await store.get("ask-merge-owner", old.id)
    assert old_after.status == "active"
    assert old_after.evidence["quotes"] == ["我喜欢参观博物馆", "我喜欢逛博物馆"]
    assert (await store.get("ask-merge-owner", new_id)).status == "archived"
    active = await store.list_items("ask-merge-owner", status="active")
    assert [item.id for item in active] == [old.id]


@pytest.mark.asyncio
async def test_ask_keep_both_answer_and_unrelated_reply_and_no_reply(api_pool):
    # 两条都留 keeps both, no model call.
    base = MemoryStore(api_pool)
    shanghai = (await _write_candidate(
        base, "keep-owner", "我住在上海", "home", {"description": "上海"},
    )).applied[0]
    runner, resolver, main, _ = await _install_runner(
        ["好的。", "随便聊聊也可以。", "好的，记下了。", "好的，记下了。"],
        [
            _intent("我住在杭州", [
                _candidate("home", {"description": "杭州"}, "我住在杭州"),
            ]),
            _intent("我住在成都", [
                _candidate("home", {"description": "成都"}, "我住在成都"),
            ]),
            _intent("随便聊聊"),
            _intent("我住在杭州", [
                _candidate("home", {"description": "杭州"}, "我住在杭州"),
            ]),
        ],
    )
    first = await _post("我住在杭州", "keep-owner")
    cid = _event(first, "session")[0]["session_id"]
    assert len(_event(first, "need_input")) == 1
    hangzhou_id = _event(first, "memory_applied")[0][0]["id"]
    calls_before = (len(resolver.calls), len(main.calls))
    second = await _post("两条都留", "keep-owner", cid)
    assert _event(second, "done") == [{"reason": "completed"}]
    assert (len(resolver.calls), len(main.calls)) == calls_before
    store = MemoryStore(api_pool)
    active = await store.list_items("keep-owner", status="active")
    assert {item.value["description"] for item in active} == {"上海", "杭州"}

    # A reply that is not an answer closes the question, keeps both, and the
    # turn proceeds as usual.
    third = await _post("我住在成都", "keep-owner", cid)
    assert len(_event(third, "need_input")) == 1
    chengdu_id = _event(third, "memory_applied")[0][0]["id"]
    calls_before = (len(resolver.calls), len(main.calls))
    fourth = await _post("随便聊聊", "keep-owner", cid)
    assert _event(fourth, "done") == [{"reason": "completed"}]
    assert (len(resolver.calls), len(main.calls)) == (
        calls_before[0] + 1, calls_before[1] + 1,
    )
    assert "好的，记下了。" in "".join(
        data.get("delta", "") for data in _event(fourth, "text_delta")
    )
    active = await store.list_items("keep-owner", status="active")
    assert {item.value["description"] for item in active} == {"上海", "杭州", "成都"}
    conversation = MySQLConversationStore(api_pool)
    # No reply: the most recent memory question stays pending and both rows stay.
    await _write_candidate(
        store, "no-reply-owner-2", "我住在上海", "home",
        {"description": "上海"},
    )
    no_reply = await _post("我住在杭州", "no-reply-owner-2")
    assert len(_event(no_reply, "need_input")) == 1
    active = await store.list_items("no-reply-owner-2", status="active")
    assert {item.value["description"] for item in active} == {"上海", "杭州"}
    cid = _event(no_reply, "session")[0]["session_id"]
    pending = await conversation.get_pending_need_input("no-reply-owner-2", cid)
    assert pending and pending["kind"] == "memory"


@pytest.mark.asyncio
async def test_resolver_paused_turn_does_not_write_memory_and_records_skip(
    api_pool, monkeypatch,
):
    runner, resolver, main, _ = await _install_runner(
        ["不该被调用"], [_intent("我不吃海鲜")],
    )

    async def paused_resolve(self, user_id, conversation_id, **kwargs):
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

    monkeypatch.setattr(
        "src.agent.turn_service.TurnResolver.resolve", paused_resolve,
    )
    events = await _post("我不吃海鲜，帮我安排杭州", "paused-owner")
    assert _event(events, "need_input") == [{
        "question": "换成杭州，还是另开一趟？",
        "options": ["替换", "另开"],
        "field": "topic_mode",
        "input_type": "text",
    }]
    assert _event(events, "done") == [{"reason": "need_input"}]
    assert _event(events, "memory_applied") == []
    text = "".join(data.get("delta", "") for data in _event(events, "text_delta"))
    assert "已记住" not in text
    assert resolver.calls == [] and main.calls == []

    store = MemoryStore(api_pool)
    assert await store.list_items("paused-owner", status="active") == []
    traces = await TurnTraceStore(api_pool).rows(user_id="paused-owner", days=1)
    spans = [
        span for row in traces for span in row["spans"]
        if span.get("kind") == "memory"
    ]
    assert any(
        span.get("action") == "skipped_resolver_paused"
        and span.get("status") == "SKIPPED"
        for span in spans
    )


@pytest.mark.asyncio
async def test_memory_question_is_not_emitted_when_resolver_need_input_is_pending(
    api_pool,
):
    runner, resolver, main, _ = await _install_runner(
        ["好的。"], [
            _intent("我住在上海", [
                _candidate("home", {"description": "上海"}, "我住在上海"),
            ]),
            _intent("我住在杭州", [
                _candidate("home", {"description": "杭州"}, "我住在杭州"),
            ]),
        ],
    )

    async def run_with_need_input(messages, recorder, context=None, **kwargs):
        recorder.assistant("请问你想去哪里？")
        yield ev.TEXT_DELTA, {"agent": "main", "delta": "请问你想去哪里？"}
        yield ev.NEED_INPUT, {
            "question": "你想去东京还是大阪？",
            "options": ["东京", "大阪"],
            "field": "dest",
        }
        yield ev.DONE, {"reason": "need_input"}

    runner.run = run_with_need_input  # type: ignore[method-assign]
    first = await _post("我住在上海", "coexist-owner")
    cid = _event(first, "session")[0]["session_id"]
    assert _event(first, "need_input") == [{
        "question": "你想去东京还是大阪？", "options": ["东京", "大阪"],
        "field": "dest",
        "input_type": "text",
    }]
    second = await _post("我住在杭州", "coexist-owner", cid)
    # The resolver question is not overwritten by the memory conflict.
    assert _event(second, "need_input") == [{
        "question": "你想去东京还是大阪？", "options": ["东京", "大阪"],
        "field": "dest",
        "input_type": "text",
    }]
    assert _event(second, "done") == [{"reason": "need_input"}]
    conversation = MySQLConversationStore(api_pool)
    pending = await conversation.get_pending_need_input("coexist-owner", cid)
    assert pending and pending["question"] == "你想去东京还是大阪？"
    assert pending.get("kind") != "memory"

    store = MemoryStore(api_pool)
    active = await store.list_items("coexist-owner", status="active")
    assert {item.value["description"] for item in active} == {"上海", "杭州"}
    # Both kept and the skipped memory question is recorded in the privacy-bounded trace.
    traces = await TurnTraceStore(api_pool).rows(user_id="coexist-owner", days=1)
    spans = [span for row in traces for span in row["spans"] if span.get("kind") == "memory"]
    assert any(
        span.get("relation") == "conflict"
        and span.get("action") == "skipped_resolver_pending"
        for span in spans
    )


@pytest.mark.asyncio
async def test_pending_slots_do_not_clobber_each_other(trip_pool):
    conversation = MySQLConversationStore(trip_pool)
    turn = await conversation.begin_turn("slot-owner", None, "hello")
    cid = turn.conversation_id
    await conversation.set_pending_need_input(
        "slot-owner", cid, {
            "slot": "date", "question": "哪天出发？", "options": ["明天"],
        },
        turn_index=turn.turn_index,
    )
    stored = await conversation.set_pending_memory_question("slot-owner", cid, {
        "question": "要改成新的，还是两条都留？", "options": ["改成新的", "两条都留"],
        "existing_id": "old", "new_id": "new",
    })
    assert stored is False
    assert (await conversation.get_pending_need_input("slot-owner", cid))["question"] == "哪天出发？"

    await conversation.clear_pending_need_input(
        "slot-owner", cid, turn_index=turn.turn_index,
    )
    stored = await conversation.set_pending_memory_question("slot-owner", cid, {
        "question": "要改成新的，还是两条都留？", "options": ["改成新的", "两条都留"],
        "existing_id": "old", "new_id": "new",
    })
    assert stored is True
    # A resolver question cannot overwrite a pending memory question.
    await conversation.set_pending_need_input(
        "slot-owner", cid, {
            "slot": "date", "question": "哪天出发？", "options": ["明天"],
        },
        turn_index=turn.turn_index,
    )
    pending = await conversation.get_pending_memory_question("slot-owner", cid)
    assert pending and pending["kind"] == "memory"
    taken = await conversation.take_pending_memory_question("slot-owner", cid)
    assert taken and taken["kind"] == "memory"
    assert await conversation.get_pending_need_input("slot-owner", cid) is None


@pytest.mark.asyncio
async def test_undo_event_carries_one_id_per_applied_memory(api_pool):
    runner, resolver, main, _ = await _install_runner(
        ["好的，两个偏好都记下了。"],
        [_intent("我不吃海鲜，这次不想太累", [
            _candidate("diet", {"restriction": "海鲜"}, "我不吃海鲜"),
            _candidate(
                "pace", {"preference": "慢"}, "这次不想太累",
                confidence=0.95,
            ),
        ])],
    )
    events = await _post("我不吃海鲜，这次不想太累", "undo-owner")
    applied = _event(events, "memory_applied")
    assert len(applied) == 1
    payload = applied[0]
    assert len(payload) == 2
    assert {entry["category"] for entry in payload} == {"diet", "pace"}
    assert all(entry["id"] and "value" in entry for entry in payload)
    texts = {entry["category"]: entry["text"] for entry in payload}
    assert texts == {"diet": "不吃海鲜", "pace": "慢节奏"}
    for entry in payload:
        assert entry["text"] == human_value(entry["category"], entry["value"])
        assert human_value(entry["category"], entry["value"])
    store = MemoryStore(api_pool)
    active = await store.list_items("undo-owner", status="active")
    assert {item.id for item in active} == {entry["id"] for entry in payload}
    text = "".join(data.get("delta", "") for data in _event(events, "text_delta"))
    assert "已记住" in text and "海鲜" in text
    # Delete one id through the existing endpoint: only that row is archived.
    target = payload[0]["id"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.delete(
            f"/api/memory/{target}",
            headers={**HEADERS, "X-User-Id": "undo-owner"},
        )
    assert response.status_code == 200
    active_after = await store.list_items("undo-owner", status="active")
    assert {item.id for item in active_after} == {payload[1]["id"]}


@pytest.mark.asyncio
async def test_memory_applied_is_emitted_even_when_ack_note_was_not_appended(
    api_pool,
):
    ack = "已记住：不吃海鲜。你可以在“我的偏好”中修改或删除。"
    runner, resolver, main, _ = await _install_runner(
        [ack], [_intent("我不吃海鲜", [
            _candidate("diet", {"restriction": "海鲜"}, "我不吃海鲜"),
        ])],
    )
    events = await _post("我不吃海鲜", "ack-owner")
    applied = _event(events, "memory_applied")
    assert len(applied) == 1 and len(applied[0]) == 1
    assert applied[0][0]["category"] == "diet"
    assert applied[0][0]["text"] == "不吃海鲜"
    # The assistant note already contained the ack, so no extra host delta was
    # appended; the undo event must still be emitted.
    deltas = "".join(
        data.get("delta", "") for data in _event(events, "text_delta")
    )
    assert deltas == ack
