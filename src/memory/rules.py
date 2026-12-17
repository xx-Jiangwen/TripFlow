"""Deterministic memory classification, canonical values and repair rules (§8.6).

The language model can propose memories, but only these host-owned rules can make
one active. This module deliberately has no model or storage dependency.

Stage 2A additions:

- clause splitting and a fixed category priority (one memory per clause);
- first-person adjacency for verbs ("我朋友不吃辣" is not the user's fact);
- canonical keys / canonical embedding phrases shared by write-time matching
  and the evaluation fixtures;
- explicit correction cues instead of "every positive diet statement".
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

GLOBAL_CATEGORIES = {"diet", "mobility", "home"}
TRIP_CATEGORIES = {
    "companion", "pace", "interest", "visited", "date", "trip_date", "note",
}
ALLOWED_CATEGORIES = {
    "diet", "mobility", "pace", "interest", "visited",
    "companion", "home", "note", "date", "trip_date",
}
SENSITIVE_CATEGORIES = {"mobility"}

# Category priority inside one clause (2A.2).
CLAUSE_PRIORITY = ("diet", "mobility", "pace", "companion", "home", "interest")
MULTI_VALUED_CATEGORIES = {"diet", "mobility", "interest"}
SINGLE_VALUED_CATEGORIES = {"home", "companion", "pace"}

_CLAUSE_SPLIT = re.compile(r"[，。！？；,\.!\?;\n]+")

# A third-person subject right after 我 means the clause is about someone else.
_THIRD_PERSON = re.compile(
    r"我(?:的)?(?:朋友|爸妈|父母|老公|老婆|爱人|爱人|家人|同事|老板|孩子|小孩|"
    r"长辈|爷爷|奶奶|外婆|外公|闺蜜|兄弟|姐妹|室友|同学|邻居|哥哥|姐姐|弟弟|"
    r"妹妹|儿子|女儿|叔叔|阿姨|舅舅|姑姑|男朋友|女朋友)"
)

_SELF = r"我(?:其实|现在|一直|以后)?"
_ALLERGY_TO = re.compile(
    rf"{_SELF}对(?P<x>[^，。,.!?！？\s不没]{{1,12}}?)过敏"
)
_EATING_ALLERGY = re.compile(
    rf"{_SELF}吃(?P<x>[^，。,.!?！？\s]{{1,12}}?)会过敏"
)
_NEGATIVE_DIET = re.compile(
    rf"{_SELF}(?:不(?:能|可以|敢)?(?:再)?吃|忌口)\s*"
    rf"(?P<x>[^，。,.!?！？\s]{{1,12}})"
)
_POSITIVE_DIET = re.compile(
    rf"{_SELF}(?:能|可以|也)?吃\s*(?P<x>[^，。,.!?！？\s]{{1,12}})"
)
_RELIGIOUS_DIET = re.compile(
    rf"{_SELF}(?:(?:坚持)?吃(?P<veg>素|斋)|"
    r"[^，。,.!?！？不没]{0,4}(?P<religious>清真|宗教饮食|素食|纯素))"
)
_DOUBLE_NEGATION = re.compile(
    r"(?:不是|并非|并不是)(?:不|不能|不敢|不可以)"
)

_MOBILITY = re.compile(
    r"(?:"
    r"我(?:需要(?:使用)?轮椅|坐轮椅|行动不便|不能用?轮椅)"
    r"|我(?:不能|不可以|无法)(?:提重物|拿重物|拎重物)"
    r"|我(?:提不了重物|拿不了重物|拎不了重物)"
    r"|我(?:不能|不可以|无法)(?:爬楼梯|上楼)"
    r"|我(?:爬不了楼梯|上不了楼)"
    r"|我(?:不能|不可以|无法)站太久|我站不了太久"
    r"|我(?:不能|不可以|无法)走太久|我(?:走不了很长的路|走不了很远|走不了太远|走不远|"
    r"不能走太多路|走不了路|走不了|走路(?:比较|有点|很)?慢)"
    r"|(?:^|我(?:其实|现在|一直)?)腿脚(?:不太好|不好|不便|不太方便)"
    r"|我(?:行动|腿脚)(?:完全)?不便"
    r")"
)

_PACE = re.compile(
    r"(?:不想太累|轻松一点|轻松一些|轻松点|慢节奏|慢悠悠|别太赶|不要赶|"
    r"行程松一点|节奏适中|行程适中|强度适中|只去一两个景点|一两个景点|"
    r"三四个景点|赶很多景点|特种兵|精疲力尽)"
)
_PACE_SUBJECT = re.compile(r"我|这次|这趟|本次|行程|旅程|旅途")

_COMPANION = re.compile(
    r"(?:"
    r"(?:这次|这趟|本次)?(?:带着|带)(?P<p1>老人|长辈|孩子|小孩|儿童|婴儿|伴侣|朋友|家人)"
    r"|(?:这次|这趟|本次)?(?:和|与|跟)(?P<pwith>老人|长辈|孩子|小孩|儿童|婴儿|伴侣|朋友|家人)"
    r"(?=[^，。,.!?！？]*(?:一起|同行|去|出行|旅行|旅游|玩))"
    r"|我们带着(?P<p2>老人|长辈|孩子|小孩|儿童|婴儿|伴侣|朋友|家人)"
    r"|同行的人里有(?P<p3>老人|长辈|孩子|小孩|儿童|婴儿|伴侣|朋友|家人)"
    r"|我(?:这次)?(?:一个|独自)(?:人)?(?:去)?旅行"
    r")"
)

_HOME = re.compile(
    r"(?:我(?:的)?家在|我住在|我来自)\s*(?P<x>[^，。,.!?！？\s]{1,20})"
)

_INTEREST = re.compile(
    r"我(?:其实|现在|一直|以后)?(?:很|最|非常)?"
    r"(?P<verb>讨厌|不喜欢|喜欢|偏爱|爱好|更喜欢)\s*"
    r"(?P<t>[^，。,.!?！？\s]{1,24})"
)
_INTEREST_DEMONSTRATIVES = (
    "这样的", "这个", "那个", "这家", "那家", "这次", "这趟", "这种",
    "你的", "你们", "我们的", "它", "他", "她",
)

_CORRECTION_CUE = re.compile(
    r"(?:其实[^，。,.!?！？]{0,24}了|不再[^，。,.!?！？]{0,24}了|"
    r"记错了|纠正一下|改成|改为)"
)
_CORRECTION_MARKER = re.compile(
    r"^(?:记错了|纠正一下|更正一下|说错了)[啊呀吧了的。!！]*$"
)

_CATEGORY_LABELS = {
    "diet": "饮食",
    "mobility": "行动能力",
    "home": "常住地",
    "companion": "同行",
    "pace": "节奏",
    "interest": "兴趣",
}

_DIET_TAIL = re.compile(r"(?:食物|的东西)$")
_MOBILITY_KEYS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("轮椅",), "轮椅"),
    (("提重物", "拿重物", "拎重物"), "提重物"),
    (("爬楼梯", "上楼"), "爬楼梯"),
    (("站太久",), "站太久"),
    (("走不远", "走不了很远", "不能走太远", "走不了太远"), "走远"),
    (("走不了", "不能走太久", "走太久", "不能走太多路", "很长的路"), "走太久"),
    (("行动不便",), "行动不便"),
    (("腿脚",), "腿脚不好"),
)
_COMPANION_KEYS = (
    ("老人", "老人"),
    ("长辈", "老人"),
    ("爸妈", "老人"),
    ("父母", "老人"),
    ("爸爸", "老人"),
    ("妈妈", "老人"),
    ("孩子", "孩子"),
    ("小孩", "孩子"),
    ("儿童", "孩子"),
    ("婴儿", "孩子"),
    ("伴侣", "伴侣"),
    ("女朋友", "伴侣"),
    ("男朋友", "伴侣"),
    ("朋友", "朋友"),
    ("家人", "家人"),
    ("独自", "独自"),
    ("一个人", "独自"),
    ("自己一个", "独自"),
)
_HOME_PREFIXES = ("我住在", "我的家在", "我家在", "我来自")
_INTEREST_PREFIXES = ("更喜欢", "不喜欢", "喜欢", "偏爱", "爱好", "讨厌")
_PACE_SLOW = (
    "慢节奏", "慢悠悠", "轻松", "别太赶", "不要赶", "不想太累", "行程松",
    "一两个景点", "慢慢逛", "悠闲", "别太累", "不要安排太满", "不用太赶",
)
_PACE_MEDIUM = ("适中", "刚刚好", "不紧不慢", "平衡")
_PACE_FAST = (
    "赶很多景点", "特种兵", "三四个景点", "精疲力尽", "多去几个景点",
    "排满", "紧凑", "打卡很多", "尽量多去",
)


@dataclass(frozen=True)
class ExplicitMemory:
    category: str
    value: Any
    evidence: str
    correction: bool = False


@dataclass(frozen=True)
class ForgetRequest:
    intent: str
    categories: tuple[str, ...]


FORGET_CATEGORY_ORDER = (
    "diet", "mobility", "home", "companion", "pace", "interest",
)
_FORGET_ALIASES = (
    ("diet", ("饮食", "忌口", "过敏")),
    ("mobility", ("行动能力", "腿脚")),
    ("home", ("常住地", "住址")),
    ("companion", ("同行", "同伴")),
    ("pace", ("节奏", "快慢")),
    ("interest", ("兴趣", "爱好")),
)
_FORGET_VERB = re.compile(r"(?:忘掉|忘记|删掉|删除|清除|清空)")
_NEVER_VERB = re.compile(
    r"(?:以后不要再记|不要再记|别再记录|不用再记|不要记录|以后别记|别再记)"
)
_UNSUPPRESS_VERB = re.compile(
    r"(?:可以|能|恢复|重新)(?:开始)?(?:再)?记(?:录)?"
)
_FORGET_QUESTION = re.compile(
    r"(?:怎么|如何|为什么|为什么|能不能|可不可以|是否|可以吗|吗$|呢$|[？?])"
)
_THIRD_PARTY = re.compile(
    r"(?:^|[，,。；;\s])(?:他|她|他们|她们|别人|朋友|"
    r"我(?:的)?(?:朋友|家人|同事|爸妈|父母|老公|老婆|室友|同学|邻居|"
    r"哥哥|姐姐|弟弟|妹妹|儿子|女儿|叔叔|阿姨|舅舅|姑姑|男朋友|女朋友))"
)


def _positioned(clause: str, term: str, verb_pattern: str) -> bool:
    """A term counts only directly after the verb or after 我的/关于/有关."""
    escaped = re.escape(term)
    return bool(
        re.search(rf"(?:{verb_pattern})(?:的)?\s*{escaped}", clause)
        or re.search(rf"(?:我的|关于|有关)\s*{escaped}", clause)
    )


def _request_categories(clause: str, verb_pattern: str) -> tuple[str, ...]:
    if any(
        _positioned(clause, term, verb_pattern)
        for term in ("所有", "全部")
    ):
        return FORGET_CATEGORY_ORDER
    found: set[str] = set()
    for category, aliases in _FORGET_ALIASES:
        if any(_positioned(clause, alias, verb_pattern) for alias in aliases):
            found.add(category)
    return tuple(category for category in FORGET_CATEGORY_ORDER if category in found)


def forget_requests(text: str) -> list[ForgetRequest]:
    """Return imperative forget/never-record requests in the user's own words."""
    requests: list[ForgetRequest] = []
    for clause in split_clauses(text):
        if _THIRD_PERSON.search(clause) or _THIRD_PARTY.search(clause):
            continue
        if _FORGET_QUESTION.search(clause):
            continue
        if _NEVER_VERB.search(clause):
            intent = "never"
            verb_pattern = _NEVER_VERB.pattern
        elif _FORGET_VERB.search(clause):
            intent = "forget"
            verb_pattern = _FORGET_VERB.pattern
        else:
            continue
        categories = _request_categories(clause, verb_pattern)
        if categories:
            requests.append(ForgetRequest(intent, categories))
    return requests


def unsuppress_categories(text: str) -> tuple[str, ...]:
    """Return categories the user explicitly allows to be recorded again."""
    found: set[str] = set()
    for clause in split_clauses(text):
        if _THIRD_PERSON.search(clause) or _THIRD_PARTY.search(clause):
            continue
        if _FORGET_QUESTION.search(clause):
            continue
        if not _UNSUPPRESS_VERB.search(clause):
            continue
        categories = _request_categories(clause, _UNSUPPRESS_VERB.pattern)
        found.update(categories)
    return tuple(category for category in FORGET_CATEGORY_ORDER if category in found)


def normalize_category(category: str | None) -> str:
    value = (category or "").strip().lower()
    return value if value in ALLOWED_CATEGORIES else "note"


def default_scope(category: str | None) -> str:
    normalized = normalize_category(category)
    if normalized in GLOBAL_CATEGORIES:
        return "global"
    return "trip"


def canonical_value(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def value_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def is_sensitive(category: str, value: Any) -> bool:
    normalized = normalize_category(category)
    text = value_text(value)
    return normalized in SENSITIVE_CATEGORIES or (
        normalized == "diet"
        and any(word in text for word in ("宗教", "清真", "素食", "纯素"))
    )


def evidence_quotes_user(evidence: str, user_text: str) -> bool:
    quote = re.sub(r"\s+", "", (evidence or "").strip())
    source = re.sub(r"\s+", "", user_text or "")
    return bool(quote) and quote[:80] in source


def split_clauses(text: str) -> list[str]:
    """Split a turn on sentence/clause punctuation; never on whitespace alone."""
    return [
        part.strip()
        for part in _CLAUSE_SPLIT.split(text or "")
        if part and part.strip()
    ]


def has_correction_cue(text: str) -> bool:
    """True when any clause carries an explicit correction cue (2A.3)."""
    return any(_CORRECTION_CUE.search(clause) for clause in split_clauses(text))


def _trim_diet(value: Any) -> str:
    text = str(value or "").strip()
    text = re.sub(r"了$", "", text).strip()
    return text


def _canonical_diet_text(value: Any) -> str:
    text = _trim_diet(value)
    return _DIET_TAIL.sub("", text).strip()


def _mobility_key_from(text: str) -> str:
    cleaned = re.sub(r"\s+", "", str(text or ""))
    cleaned = re.sub(r"^(?:我(?:其实|现在|一直)?)", "", cleaned)
    if not cleaned:
        return ""
    for needles, key in _MOBILITY_KEYS:
        if any(needle in cleaned for needle in needles):
            return key
    return cleaned


def _canonical_companion(text: str) -> str | None:
    cleaned = str(text or "").strip()
    for needle, key in _COMPANION_KEYS:
        if needle in cleaned:
            return key
    return None


def _canonical_home(text: str) -> str | None:
    cleaned = str(text or "").strip()
    changed = True
    while changed:
        changed = False
        for prefix in _HOME_PREFIXES:
            if cleaned.startswith(prefix):
                cleaned = cleaned[len(prefix):].strip()
                changed = True
    cleaned = re.sub(r"^\[|\]$", "", cleaned).strip()
    return cleaned or None


def _interest_parts(category_value: Any) -> tuple[bool, str] | None:
    """Return ``(is_negative, topic)`` for new or old interest rows."""
    if isinstance(category_value, dict):
        raw = category_value.get("description")
        if not isinstance(raw, str):
            return None
        explicit_negative = str(category_value.get("polarity") or "") == "negative"
    elif isinstance(category_value, str):
        raw = category_value
        explicit_negative = False
    else:
        return None
    text = raw.strip()
    if not text:
        return None
    text = re.sub(r"^我(?:其实|现在|一直|以后)?", "", text).strip()
    negative = explicit_negative
    for prefix in _INTEREST_PREFIXES:
        if text.startswith(prefix):
            if prefix in ("讨厌", "不喜欢"):
                negative = True
            text = text[len(prefix):].strip()
            text = re.sub(r"^(?:很|最|非常|特别)", "", text).strip()
            break
    if text.startswith(("讨厌", "不喜欢")):
        negative = True
        text = text[2:].strip()
    return (negative, text or None) if text else None


def _canonical_pace(text: str) -> str | None:
    cleaned = str(text or "").strip()
    if not cleaned:
        return None
    if cleaned in {"慢", "适中", "快"}:
        return cleaned
    if any(cue in cleaned for cue in _PACE_FAST):
        return "快"
    if any(cue in cleaned for cue in _PACE_MEDIUM):
        return "适中"
    if any(cue in cleaned for cue in _PACE_SLOW):
        return "慢"
    return None


def polarity(category: str, value: Any) -> str:
    """Return the polarity carried by a stored memory value."""
    category = normalize_category(category)
    if category == "mobility":
        return "negative"
    if category == "diet":
        if isinstance(value, dict):
            if value.get("restriction") is not None or value.get("religious"):
                return "negative"
            if value.get("accepts") is not None:
                return "positive"
        return "positive"
    if category == "interest":
        parts = _interest_parts(value)
        if parts is not None and parts[0]:
            return "negative"
        return "positive"
    return "positive"


def canonical_key(category: str, value: Any) -> str | None:
    """Return a stable, human-readable key for equality checks, or ``None``.

    New rows store canonical values directly. Old rows stored whole phrases, so
    every branch also accepts those shapes where they can be derived; when the
    shape or phrase is unknown the item counts as "value unknown" (§2A.2).
    """
    category = normalize_category(category)
    if category == "diet":
        if isinstance(value, dict):
            if value.get("religious"):
                text = _canonical_diet_text(value.get("religious"))
                if text:
                    return f"不吃 {text}"
            if value.get("restriction") is not None:
                text = _canonical_diet_text(value.get("restriction"))
                if text:
                    return f"不吃 {text}"
            if value.get("accepts") is not None:
                text = _canonical_diet_text(value.get("accepts"))
                if text:
                    return f"吃 {text}"
            return None
        if isinstance(value, str):
            text = _canonical_diet_text(value)
            return f"吃 {text}" if text else None
        return None

    if category == "mobility":
        raw = value.get("limitation") if isinstance(value, dict) else value
        if not isinstance(raw, str):
            return None
        key = _mobility_key_from(raw)
        return f"不能 {key}" if key else None

    if category == "interest":
        parts = _interest_parts(value)
        if parts is None:
            return None
        negative, topic = parts
        return f"{'不喜欢' if negative else '喜欢'} {topic}"

    if category == "home":
        raw = value.get("description") if isinstance(value, dict) else value
        if not isinstance(raw, str):
            return None
        return _canonical_home(raw)

    if category == "companion":
        raw = value.get("description") if isinstance(value, dict) else value
        if not isinstance(raw, str):
            return None
        return _canonical_companion(raw)

    if category == "pace":
        raw = value.get("preference") if isinstance(value, dict) else value
        if not isinstance(raw, str):
            return None
        return _canonical_pace(raw)

    return None


def canonical_phrase(category: str, value: Any) -> str | None:
    """Embedding text built from the canonical key, e.g. ``饮食 不吃 海鲜``."""
    category = normalize_category(category)
    label = _CATEGORY_LABELS.get(category)
    key = canonical_key(category, value)
    if not label or not key:
        return None
    return f"{label} {key}"


def embedding_text(category: str, value: Any) -> str:
    """Canonical phrase when derivable, otherwise the legacy readable text."""
    return canonical_phrase(category, value) or (
        f"{category} {json.dumps(value, ensure_ascii=False)}"
    )


def opposite_polarity_key(category: str, value: Any) -> str | None:
    """The key for the same value with the opposite polarity (corrections)."""
    key = canonical_key(category, value)
    if not key:
        return None
    category = normalize_category(category)
    if category == "diet":
        if key.startswith("不吃 "):
            return "吃 " + key[3:]
        if key.startswith("吃 "):
            return "不吃 " + key[2:]
    if category == "interest":
        if key.startswith("不喜欢 "):
            return "喜欢 " + key[4:]
        if key.startswith("喜欢 "):
            return "不喜欢 " + key[3:]
    return None


# ---------------------------------------------------------------------------
# Stage 2B: deterministic pre-filter and canonical scalar validation
# ---------------------------------------------------------------------------

_PREFILTER_SUBJECT = re.compile(r"我|自己|这次|这趟|本次|行程|旅程|旅途")
_PREFILTER_IMPLICIT = re.compile(
    r"轮椅|代步|腿脚|行动不便|过敏|忌口|吃素|吃斋|清真|素食|纯素"
)
_PREFILTER_CUE = re.compile(
    r"吃|喝|碰|忌口|过敏|喜欢|讨厌|反感|兴趣|爱好|吸引|习惯|倾向|偏爱|偏好|"
    r"不能|住|家|来自|籍贯|老家|定居|行动|腿脚|走|站|爬|楼梯|"
    r"提|拿|拎|重物|轮椅|代步|同行|一起|带|独自|随行|小孩|老人|伴侣|朋友|家人|"
    r"累|赶|排|满|松|紧凑|悠闲|节奏|喘|吃力|方便|一个人"
)
_PREFILTER_OBVIOUS_DENIAL = re.compile(
    r"(?:没问题|没有问题|完全正常|行动完全自如|不过敏|没过敏|不会过敏)"
)
_PREFILTER_NON_PERSONAL = re.compile(
    r"(?:帮我|帮忙|推荐|查一下|查询|预订|订一)"
)
_SCALAR_VALUE = re.compile(r"^[\u3400-\u9fffA-Za-z0-9·]{1,24}$")


def parse_prefilter(text: str) -> bool:
    """Loose deterministic pre-filter for the LLM parse fallback (§2B.1)."""
    clause = (text or "").strip()
    if not clause:
        return False
    if _THIRD_PERSON.search(clause):
        return False
    if _PREFILTER_OBVIOUS_DENIAL.search(clause):
        return False
    if _PREFILTER_NON_PERSONAL.search(clause):
        return False
    if not (_PREFILTER_SUBJECT.search(clause) or _PREFILTER_IMPLICIT.search(clause)):
        return False
    return bool(_PREFILTER_CUE.search(clause))


def parse_trigger_clauses(
    text: str,
    rule_memories: list[ExplicitMemory] | None = None,
) -> list[str]:
    """Clauses where the rules produced nothing and the 2B pre-filter fires."""
    clauses = split_clauses(text)
    memories = explicit_memories(text) if rule_memories is None else rule_memories
    recognized = {item.evidence for item in memories}
    return [
        clause for clause in clauses
        if clause not in recognized and parse_prefilter(clause)
    ]


def stored_value_from_scalar(category: str, value: Any, polarity_value: str) -> Any | None:
    """Validate a model-produced canonical scalar and return the stored shape."""
    normalized = normalize_category(category)
    polarity_value = str(polarity_value or "").strip().lower()
    if polarity_value not in {"positive", "negative"}:
        return None
    if not isinstance(value, str):
        return None
    text = re.sub(r"\s+", "", value.strip()).strip("。，,;；")
    if not text or not _SCALAR_VALUE.fullmatch(text):
        return None

    if normalized == "diet":
        if polarity_value == "negative":
            religious = {
                "素": "素食", "斋": "素食", "吃素": "素食", "吃斋": "素食",
                "素食": "素食", "纯素": "纯素",
                "清真": "清真", "宗教饮食": "宗教饮食",
            }.get(text)
            if religious:
                return {"religious": religious, "restriction": "宗教饮食"}
            if text.startswith(("不", "没", "吃", "喝", "忌")):
                return None
            return {"restriction": text}
        if text.startswith(("不", "没", "忌")):
            return None
        return {"accepts": text}

    if normalized == "mobility":
        if polarity_value != "negative":
            return None
        key = _mobility_key_from(text)
        if not key or key.startswith(("不", "没")):
            return None
        return {"limitation": key}

    if normalized == "interest":
        if text.startswith(_INTEREST_DEMONSTRATIVES):
            return None
        stored: dict[str, Any] = {"description": text}
        if polarity_value == "negative":
            stored["polarity"] = "negative"
        return stored

    if normalized == "home":
        if polarity_value != "positive":
            return None
        city = _canonical_home(text)
        if not city or city.startswith(("不", "没")):
            return None
        return {"description": city}

    if normalized == "companion":
        if polarity_value != "positive":
            return None
        partner = _canonical_companion(text)
        if not partner:
            return None
        return {"description": partner}

    if normalized == "pace":
        if polarity_value != "positive":
            return None
        pace = _canonical_pace(text)
        if not pace:
            return None
        return {"preference": pace}

    return None


def _clause_memory(clause: str) -> tuple[str, Any, bool] | None:
    """Classify one clause into at most one category by fixed priority."""
    # 1. diet
    religion = _RELIGIOUS_DIET.search(clause)
    if religion:
        religious = religion.groupdict().get("veg") or religion.groupdict().get("religious")
        if religious in ("素", "斋"):
            religious = "素食"
        return (
            "diet",
            {"religious": religious, "restriction": "宗教饮食"},
            True,
        )
    if not _DOUBLE_NEGATION.search(clause):
        for pattern in (_ALLERGY_TO, _EATING_ALLERGY, _NEGATIVE_DIET):
            match = pattern.search(clause)
            if match:
                value = _trim_diet(match.group("x"))
                if value:
                    return "diet", {"restriction": value}, True
        positive = _POSITIVE_DIET.search(clause)
        if positive:
            value = _trim_diet(positive.group("x"))
            if value:
                return "diet", {"accepts": value}, True

    # 2. mobility
    mobility = _MOBILITY.search(clause)
    if mobility:
        limitation = mobility.group(0)
        if limitation.startswith("我"):
            limitation = limitation[1:]
        key = _mobility_key_from(limitation)
        if key:
            return "mobility", {"limitation": key}, True

    # 3. pace
    if _PACE.search(clause) and _PACE_SUBJECT.search(clause):
        pace = _canonical_pace(clause)
        if pace:
            return "pace", {"preference": pace}, True

    # 4. companion
    companion = _COMPANION.search(clause)
    if companion:
        if companion.groupdict().get("p1") or companion.groupdict().get("p2") \
                or companion.groupdict().get("p3") or companion.groupdict().get("pwith"):
            partner = (
                companion.group("p1") or companion.group("p2")
                or companion.group("p3") or companion.group("pwith") or ""
            )
        else:
            partner = "独自"
        key = _canonical_companion(partner)
        if key:
            return "companion", {"description": key}, True

    # 5. home
    home = _HOME.search(clause)
    if home:
        city = _canonical_home(re.sub(r"了$", "", home.group("x").strip()))
        if city:
            return "home", {"description": city}, True

    # 6. interest
    interest = _INTEREST.search(clause)
    if interest:
        verb = interest.group("verb")
        topic = re.sub(r"了$", "", interest.group("t").strip()).strip()
        if topic and not topic.startswith(_INTEREST_DEMONSTRATIVES):
            value: dict[str, Any] = {"description": topic}
            if verb in ("讨厌", "不喜欢"):
                value["polarity"] = "negative"
            return "interest", value, True
    return None


def explicit_memories(text: str) -> list[ExplicitMemory]:
    """Return only statements explicitly authored by the user in this turn."""
    found: list[ExplicitMemory] = []
    clauses = split_clauses(text)
    # 「记错了，我能吃牛肉」 puts the cue in its own marker clause.
    standalone_cue = any(
        _CORRECTION_MARKER.match(clause)
        for clause in clauses
    )
    for clause in clauses:
        if _THIRD_PERSON.search(clause):
            continue
        result = _clause_memory(clause)
        if result is None:
            continue
        category, value, _ = result
        found.append(ExplicitMemory(
            category=category,
            value=value,
            evidence=clause,
            correction=bool(
                _CORRECTION_CUE.search(clause) or standalone_cue
            ),
        ))

    seen: set[tuple[str, str]] = set()
    unique: list[ExplicitMemory] = []
    for item in found:
        key = canonical_key(item.category, item.value) or canonical_value(item.value)
        marker = (item.category, key)
        if marker not in seen:
            seen.add(marker)
            unique.append(item)
    return unique


def human_value(category: str, value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        if normalize_category(category) == "diet":
            if value.get("religious"):
                return f"不吃{value['religious']}"
            if value.get("restriction"):
                return f"不吃{value['restriction']}"
            if value.get("accepts"):
                return f"吃{value['accepts']}"
        if normalize_category(category) == "interest" and (
            value.get("polarity") == "negative"
        ):
            description = value.get("description")
            if description:
                return f"不喜欢 {description}"
        for key in (
            "restriction", "religious", "limitation", "preference",
            "description", "accepts", "style", "date",
        ):
            if value.get(key):
                return str(value[key])
        return canonical_value(value)
    return value_text(value)

