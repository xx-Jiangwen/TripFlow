"""Stage 2B model-assisted memory parsing and relation classification.

The model only proposes a canonical statement or a relation.  The host
validates the schema, quote and category policy, and always keeps the write
path rule-gated: invalid output is dropped (parse) or falls back to row 7
(relation), and no model output can silently merge or replace a memory.
"""

from __future__ import annotations

import copy
import json
import logging
import re
from dataclasses import dataclass
from typing import Any

from src.observability.trace import use_model_purpose
from src.json_utils import extract_json
from src.memory.rules import (
    ExplicitMemory,
    _DOUBLE_NEGATION,
    _INTEREST_DEMONSTRATIVES,
    _PACE_SUBJECT,
    _THIRD_PERSON,
    canonical_key,
    canonical_value,
    evidence_quotes_user,
    has_correction_cue,
    is_sensitive,
    normalize_category,
    parse_trigger_clauses,
    split_clauses,
    stored_value_from_scalar,
)

logger = logging.getLogger("tripflow")

PARSE_CATEGORIES = ("diet", "mobility", "home", "companion", "pace", "interest")
RELATIONS = ("same", "compatible", "conflict")
PARSE_PROMPT_VERSION = 1
RELATION_PROMPT_VERSION = 1

PARSE_SYSTEM_PROMPT = """你是 TripFlow 的旅行记忆解析器。只解析用户本人（第一人称）或本次行程明确陈述的个人事实，只输出 JSON。

输入 JSON：{"message":"用户本轮原话","clauses":[{"index":0,"text":"待判定分句"}]}
输出 JSON：{"memories":[null 或 {"category":"...","value":"...","polarity":"positive|negative","evidence":"..."}]}
memories 数组长度必须等于 clauses 数量，并按输入顺序一一对应。

category 只能是 diet、mobility、home、companion、pace、interest。
value 必须是简短规范值，不要复述整句，不带标点：
- diet：食物或饮食主题，如 海鲜、虾、牛肉、花生、辛辣、坚果、带壳水产；忌口/过敏/宗教饮食为 polarity=negative（如 不吃海鲜、对虾过敏、吃素），能吃/吃为 positive。
- mobility：只能是 走太久、走远、提重物、轮椅、行动不便、腿脚不好、爬楼梯、站太久 之一；polarity 必须为 negative。走一小段路就喘、走路比较慢按 走太久 处理；否认限制或“没问题”返回 null。
- home：城市或地区，如 上海、杭州、成都、西安；也包括籍贯、老家、定居；polarity=positive。
- companion：只能是 老人、孩子、伴侣、朋友、家人、独自 之一；polarity=positive（长辈/爸妈→老人，小孩/儿童→孩子）。必须表达真实同行/一起/带/旅行/出行语境。
- pace：只能是 慢、适中、快 之一；polarity=positive。慢节奏/轻松/别太赶/不想太累/别排太满/悠闲/慢悠悠→慢；节奏适中→适中；紧凑/特种兵/赶很多景点/排满/精疲力尽→快。必须是用户本人或这次/这趟/本次/行程/旅程/旅途的要求。
- interest：具体兴趣主题，如 博物馆、摄影、逛街、登山、古迹和博物馆、人多的地方；喜欢/偏爱/爱好/吸引我/感兴趣为 positive，讨厌/反感/不喜欢为 negative。以 这个/那个/这家/那家/这次/这趟/这样的/这种/你的/你们/我们的/它/他/她 开头的是指代，不是兴趣，返回 null。

evidence 必须是输入 message 的逐字连续片段，原样引用，不得改写；每个非 null 结果都必须有 evidence。
以下情况必须对该分句返回 null：
- 第三人称或他人：我朋友、我室友、我爸妈、我老公、我女朋友、这个团等；
- 否定之否定（我不是不吃辣、我并非不能吃牛肉）；
- 对过敏的否认（我对海鲜不过敏、我对花生不过敏）；
- 能力正常声明（我提重物没问题、我爬楼梯没问题、我站太久没问题、我走太久没问题）；
- 闲聊、天气、推荐、查询、价格、开放时间、订房等非个人事实；
- 否定/怀疑/假设，或没有明确表达的事实；不要从暗示推断敏感信息（mobility、宗教饮食），除非用户明确说出。
只输出 JSON，不要 markdown、解释或多余字段。"""


RELATION_SYSTEM_PROMPT = """你是 TripFlow 的记忆关系分类器。只比较输入的新陈述与已有记忆，只输出 JSON。

输入 JSON：{"new_statement":{"category":"...","value":"...","polarity":"...","canonical":"...","quote":"..."},"existing":[{"id":"...","category":"...","value":"...","polarity":"...","canonical":"...","quote":"..."}]}
对每个 existing 项判断与 new_statement 的关系，输出：
{"relations":[{"id":"...","relation":"same|compatible|conflict","reason":"一句简短中文理由"}]}

关系定义（宿主的记忆政策）：
- same：同一个事实的同义说法（如 辣=辛辣、长辈=老人、自然风光=山水风景、慢节奏=慢悠悠），肯定/否定不变。
- compatible：同一主题但可以同时成立；不同食物忌口（不吃海鲜 vs 不吃牛肉）、不同兴趣（博物馆 vs 游乐园、登山 vs 潜水）、不同行动辅助/限制（轮椅 vs 不能走太久；走路慢 vs 不能提重物），以及范围不同但不等价（不吃海鲜 vs 对虾过敏，一个更宽泛）都属于 compatible。
- conflict：不能同时为真（相反极性/相反偏好，如 喜欢热闹 vs 讨厌人多、喜欢早起看日出 vs 最讨厌早起、行动不便 vs 行动完全自如、不能走太久 vs 可以连续走很久、素食 vs 离不开肉）；或者单值属性出现不同值：home（常住地，如上海 vs 杭州、成都 vs 西安、北方 vs 南方）与 companion（同行，如老人 vs 孩子、伴侣 vs 朋友、家人 vs 独自、带孩子 vs 没有孩子同行）不同值为 conflict。
- pace（节奏）：明确相反的快慢或强度（慢 vs 赶很多景点、不想太累 vs 精疲力尽、一两个景点 vs 三四个景点）为 conflict；只是强度相近（慢节奏 vs 节奏适中）按 compatible。
- 不确定时，多值类别优先 compatible；不要因为都提到吃/兴趣/旅行就判 same。

每个 existing 项必须且只能出现一次；id 必须原样返回；reason 必须是一句简短中文。只输出 JSON，不要 markdown、解释或多余字段。"""


@dataclass
class ModelJsonResult:
    raw: Any = None
    error: str | None = None


def temperature_zero_client(llm: Any) -> Any:
    """Return a client that sends temperature 0 without mutating the shared LLM."""
    cfg = getattr(llm, "cfg", None)
    if cfg is None or not hasattr(cfg, "temperature"):
        return llm
    try:
        clone = copy.copy(llm)
        clone_cfg = copy.copy(cfg)
        clone_cfg.temperature = 0.0
        clone.cfg = clone_cfg
        return clone
    except Exception:  # noqa: BLE001
        return llm


async def _chat_json(llm: Any, *, purpose: str, system: str,
                     payload: dict[str, Any]) -> ModelJsonResult:
    if llm is None:
        return ModelJsonResult(error="llm_unavailable")
    client = temperature_zero_client(llm)
    try:
        with use_model_purpose(purpose):
            response = await client.chat_messages(
                [
                    {"role": "system", "content": system},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                ],
                stream=False,
                disable_thinking=True,
                response_format={"type": "json_object"},
            )
    except Exception as exc:  # noqa: BLE001 - model failure has a deterministic fallback
        logger.warning("[memory] %s model call failed: %s", purpose, type(exc).__name__)
        return ModelJsonResult(error=type(exc).__name__)
    content = getattr(response, "content", None)
    if not isinstance(content, str) or not content.strip():
        return ModelJsonResult(error="empty_response")
    try:
        parsed = extract_json(content)
    except Exception:  # noqa: BLE001
        return ModelJsonResult(error="invalid_json")
    if not isinstance(parsed, (dict, list)):
        return ModelJsonResult(error="invalid_json_shape")
    return ModelJsonResult(raw=parsed)


_NON_PERSONAL_GUARD = re.compile(
    r"(?:怎么样|多少钱|几点|哪些|哪里|吗$|呢$|[？?]|帮我|帮忙|推荐|查一下|查询|"
    r"预订|订一|安排得|开放到)"
)
_POSITIVE_CAPABILITY_GUARD = re.compile(
    r"(?:没问题|没有问题|完全正常|行动完全自如)"
)
_NEGATED_ALLERGY_GUARD = re.compile(r"(?:不|没|不会|并不)过敏")
_INTEREST_DEMONSTRATIVE_CLAUSE = re.compile(
    r"(?:喜欢|偏爱|爱好|更喜欢|讨厌|不喜欢)\s*"
    r"(?:这个|那个|这家|那家|这次|这趟|这样的|这种|你的|你们|我们的|它|他|她)"
)
_COMPANION_WITH_PERSON = re.compile(
    r"(?:和|与|跟)(?:老人|长辈|孩子|小孩|儿童|婴儿|伴侣|朋友|家人)"
)
_TRIP_CONTEXT = re.compile(r"(?:一起|同行|去|出行|旅行|旅游|玩)")


def _clause_allows_parse(category: str, clause: str) -> bool:
    if not clause.strip():
        return False
    if _THIRD_PERSON.search(clause):
        return False
    if _NON_PERSONAL_GUARD.search(clause):
        return False
    if _POSITIVE_CAPABILITY_GUARD.search(clause):
        return False
    if _DOUBLE_NEGATION.search(clause):
        return False
    if category == "diet" and _NEGATED_ALLERGY_GUARD.search(clause):
        return False
    if category == "interest" and _INTEREST_DEMONSTRATIVE_CLAUSE.search(clause):
        return False
    if category == "pace" and not _PACE_SUBJECT.search(clause):
        return False
    if category == "companion" and _COMPANION_WITH_PERSON.search(clause) \
            and not _TRIP_CONTEXT.search(clause):
        return False
    return True


def validate_parsed_entry(raw: Any, clause: str, user_text: str) -> ExplicitMemory | None:
    if not isinstance(raw, dict):
        return None
    category = str(raw.get("category") or "").strip().lower()
    if category not in PARSE_CATEGORIES:
        return None
    polarity = str(raw.get("polarity") or "").strip().lower()
    evidence = raw.get("evidence")
    if not isinstance(evidence, str) or not evidence.strip():
        return None
    if not evidence_quotes_user(evidence, user_text):
        return None
    value = stored_value_from_scalar(category, raw.get("value"), polarity)
    if value is None:
        return None
    if not _clause_allows_parse(category, clause):
        return None
    if is_sensitive(category, value) and not evidence_quotes_user(evidence, user_text):
        return None
    return ExplicitMemory(
        category=category,
        value=value,
        evidence=evidence.strip(),
        correction=has_correction_cue(clause),
    )


def validate_parse_response(
    raw: Any,
    user_text: str,
    clauses: list[str],
) -> list[ExplicitMemory]:
    if not clauses:
        return []
    if isinstance(raw, dict):
        entries = raw.get("memories")
    elif isinstance(raw, list):
        entries = raw
    else:
        return []
    if not isinstance(entries, list) or len(entries) != len(clauses):
        return []
    validated: list[ExplicitMemory] = []
    seen: set[tuple[str, str]] = set()
    for entry, clause in zip(entries, clauses):
        memory = validate_parsed_entry(entry, clause, user_text)
        if memory is None:
            continue
        marker = (
            memory.category,
            canonical_key(memory.category, memory.value)
            or canonical_value(memory.value),
        )
        if marker in seen:
            continue
        seen.add(marker)
        validated.append(memory)
    return validated


async def request_parse_json(
    llm: Any,
    user_text: str,
    clauses: list[str],
) -> ModelJsonResult:
    payload = {
        "message": user_text,
        "clauses": [
            {"index": index, "text": clause}
            for index, clause in enumerate(clauses)
        ],
    }
    return await _chat_json(
        llm, purpose="memory_parse", system=PARSE_SYSTEM_PROMPT, payload=payload,
    )


async def parse_memories_with_llm(
    llm: Any,
    user_text: str,
    *,
    clauses: list[str] | None = None,
    excluded_categories: set[str] | None = None,
    force: bool = False,
) -> list[ExplicitMemory]:
    if llm is None:
        return []
    if clauses is None:
        clauses = split_clauses(user_text) if force else parse_trigger_clauses(user_text)
    if not clauses:
        return []
    result = await request_parse_json(llm, user_text, clauses)
    if result.error is not None or result.raw is None:
        return []
    memories = validate_parse_response(result.raw, user_text, clauses)
    if excluded_categories:
        memories = [
            memory for memory in memories
            if memory.category not in excluded_categories
        ]
    return memories


def build_relation_payload(
    new_statement: dict[str, Any],
    existing: list[dict[str, Any]],
) -> dict[str, Any]:
    return {"new_statement": new_statement, "existing": existing}


async def request_relation_json(
    llm: Any,
    payload: dict[str, Any],
) -> ModelJsonResult:
    return await _chat_json(
        llm,
        purpose="memory_relation",
        system=RELATION_SYSTEM_PROMPT,
        payload=payload,
    )


def validate_relation_response(
    raw: Any,
    candidate_ids: list[str],
) -> dict[str, str] | None:
    if not isinstance(raw, dict):
        return None
    items = raw.get("relations")
    if not isinstance(items, list) or len(items) != len(candidate_ids):
        return None
    wanted = [str(candidate_id) for candidate_id in candidate_ids]
    wanted_set = set(wanted)
    result: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict):
            return None
        memory_id = str(item.get("id") or "")
        relation = str(item.get("relation") or "").strip().lower()
        reason = item.get("reason")
        if memory_id not in wanted_set or memory_id in result:
            return None
        if relation not in RELATIONS:
            return None
        if not isinstance(reason, str) or not reason.strip():
            return None
        result[memory_id] = relation
    if set(result) != wanted_set:
        return None
    return result


async def classify_relations_with_llm(
    llm: Any,
    new_statement: dict[str, Any],
    existing: list[dict[str, Any]],
) -> dict[str, str] | None:
    if llm is None or not existing:
        return None
    payload = build_relation_payload(new_statement, existing)
    result = await request_relation_json(llm, payload)
    if result.error is not None or result.raw is None:
        return None
    return validate_relation_response(
        result.raw, [str(item["id"]) for item in existing],
    )
