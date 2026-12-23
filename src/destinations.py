"""目的地解析：判断一个地名是否**有资料支撑**，并归一成可检索的城市名。

放在独立模块而不是 `orchestrator` 里，是因为编排层与 `parse_agent` 都要用它，
而 `orchestrator` 已经 import `parse_agent`——反向 import 会成环。

**为什么这件事必须由代码判定**：原实现把城市白名单只写在 `parse_agent` 的
SYSTEM_PROMPT 里，`param_extract` 那条路连提示词都没有白名单。提示词只是建议，
模型可以不遵守：实测 `param_extract("火星玩3天")` 5 次里 1 次放行 `dest='火星'`，
planner 随即编出《火星三日地表探索概念行程》，来源标 `llm:推理`（能通过核验）、
状态还是 `partial`——整条链路上没有一处说"这不成立"。
"""

import json
import logging
from pathlib import Path

from src.knowledge.paths import xhs_available, xhs_dir

logger = logging.getLogger("tripflow")

# 行政区后缀。归一化时剥掉，让"北京/北京市"指向同一个城市。
_ADMIN_SUFFIXES = (
    "特别行政区", "维吾尔自治区", "壮族自治区", "回族自治区", "自治区",
    "自治州", "省", "市",
)

_DATA_DIR = Path(__file__).resolve().parent.parent / "data"

# 数据读不到时的兜底。**故意很小**：它不是功能清单，只是"至少别把一切都判成不支持"
# 的最后防线。真实的受支持集合必须从数据推导——手抄的名单会与数据漂移，
# 且漂移了没人会注意到，那正是本模块要修的那类缺陷。
_FALLBACK = frozenset(
    {"东京", "大阪", "京都", "北海道", "首尔", "曼谷", "新加坡", "巴黎", "纽约", "伦敦"}
)


def _dest_core(name: str) -> str:
    """剥掉行政区后缀，得到用于比较的词干。

    **剥完太短就当作剥不动**：「京都」去掉「市」是「都」，「都」这种单字词干
    会到处误命中（「成都」）。因此要求剥完至少还剩 2 个字。
    """
    core = (name or "").strip()
    for suf in _ADMIN_SUFFIXES:
        if core.endswith(suf) and len(core) - len(suf) >= 2:
            return core[: -len(suf)]
    return core


def _load_data() -> tuple[frozenset[str], tuple[str, ...], dict[str, frozenset[str]]]:
    """从现有数据推导 (受支持城市集合, 省/直辖市全名列表, 城市→所属省词干)。

    国内城市来自 `data/xhs_travel_dataset/cities.json`（`city`/`short`），
    境外城市来自 `data/guides/<城市>攻略.md` 的文件名。

    **只收城市名，不收省名**：省名不是一个能检索的目的地。实测
    `RAGStore.search("云南")` 命中 0 条——把省名判为"支持"，等于放行一个
    必然检索不到任何资料的目的地，planner 只能靠编。

    城市→省份映射用来校验前缀省名是否真的管辖该城市。没有这层校验时，
    `浙江省上海市` 会被剥掉"浙江省"后静默当成上海——用户写出一个自相矛盾的
    地名，系统却当成合法输入继续规划。
    """
    cities: set[str] = set()
    provinces: list[str] = []
    city_provinces: dict[str, set[str]] = {}

    dataset = xhs_dir()
    p = dataset / "cities.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    rows = data.get("cities") if isinstance(data, dict) else data
    if isinstance(rows, list):
        for c in rows:
            if isinstance(c, str):
                if c:
                    cities.add(c)
            elif isinstance(c, dict):
                prov = c.get("province")
                prov_text = prov.strip() if isinstance(prov, str) else ""
                prov_stem = _dest_core(prov_text) if prov_text else ""
                if prov_text:
                    provinces.append(prov_text)
                for k in ("city", "short"):
                    v = c.get(k)
                    if isinstance(v, str) and v:
                        cities.add(v)
                        if prov_stem:
                            city_provinces.setdefault(_dest_core(v), set()).add(prov_stem)

    for f in (_DATA_DIR / "guides").glob("*攻略.md"):
        city = f.name[: -len("攻略.md")]
        if city:
            cities.add(city)

    if not xhs_available():
        logger.warning(
            "[knowledge] XHS 采集快照缺失，仅加载 %d 个城市: %s",
            len(cities), dataset,
        )
    mapping = {
        city: frozenset(stems)
        for city, stems in city_provinces.items()
        if city
    }
    if not cities:
        return _FALLBACK, tuple(provinces), mapping
    return frozenset(cities), tuple(provinces), mapping


SUPPORTED_CITIES, PROVINCES, CITY_PROVINCES = _load_data()

# 省名的两种写法：全名（"广东省"）与词干（"广东"）。两种都要能剥，
# 否则"广东省广州市"（全名在前）与"广东广州市"（词干在前）只有一种能命中。
# 按长度倒序，保证"黑龙江省"先于"黑龙江"之外的短名被匹配，避免剥出残句。
_PROVINCE_FORMS: tuple[str, ...] = tuple(
    sorted({p for p in PROVINCES} | {_dest_core(p) for p in PROVINCES}, key=len, reverse=True)
)
_PROVINCE_FORM_STEMS: dict[str, str] = {
    form: _dest_core(form) for form in _PROVINCE_FORMS
}


def city_provinces(city: str | None) -> frozenset[str]:
    """返回城市所属省份词干；境外城市/未知城市为空集。"""
    return CITY_PROVINCES.get(_dest_core(city or ""), frozenset())


def province_prefix_conflict(text: str, city_start: int, city: str) -> str | None:
    """返回紧挨城市前的、与城市归属冲突的省名前缀（无冲突返回 ``None``）。

    只检查紧邻前缀，且当前缀本身是另一个受支持城市名时不算冲突——
    ``北京上海`` 是两个并列城市，不是"北京省上海市"。而 ``浙江省上海市``
    的"浙江省"不归上海管，属于自相矛盾的目的地写法。
    """
    prefix = (text or "")[:city_start]
    if any(
        prefix.endswith(name) or prefix.endswith(f"{name}市")
        for name in SUPPORTED_CITIES
    ):
        return None
    for prov in _PROVINCE_FORMS:
        if prefix.endswith(prov):
            stem = _PROVINCE_FORM_STEMS.get(prov, "")
            if stem and stem in city_provinces(city):
                return None
            return prov
    return None


def resolve_dest(dest: str | None) -> str | None:
    """把用户写的目的地解析成**一个有资料的城市名**，解析不出返回 ``None``。

    解析器只做两件事，都是确定性的：

    1. **剥后缀**：``北京市`` → ``北京``。
    2. **剥前缀省名**：``广东省广州市`` → ``广州``、``云南省昆明`` → ``昆明``。

    然后要求剩下的部分**恰好等于**一个受支持城市名（不做包含匹配），
    且前缀省名必须确实管辖该城市（``浙江省上海市`` 必须拒绝，不能静默当上海）。

    **为什么不再是"词干双向包含"**：上一版用 `s in d or d in s` 判断，省名
    于是成了万能通行证——``云南火星``/``北京火星``/``广东霍格沃茨`` 全部放行
    （省名被包含在输入里）。实测 ``云南火星玩3天`` 返回
    "已生成3天行程，总花费¥1005"、标题《云南昆明3天"火星感"地质人文行程》：
    **系统把"火星"静默替换成昆明并报成功**，比原来那份"火星行程"更难发现，
    因为标题看起来完全正常。真实但无资料的城市（丽江/乌镇/喀什/林芝/华山）
    也一并被误放行。包含匹配还让 ``成都火锅`` 这类非地名误命中。
    """
    raw = (dest or "").strip()
    if len(raw) < 2:
        return None

    core = _dest_core(raw)
    if len(core) >= 2 and core in SUPPORTED_CITIES:
        return core

    # 省名最多剥一层："广东省广州市" 剥掉"广东省"即得城市。
    for prov in _PROVINCE_FORMS:
        if not raw.startswith(prov) or len(raw) <= len(prov):
            continue
        rest = raw[len(prov):].strip()
        rest_core = _dest_core(rest)
        if len(rest_core) < 2 or rest_core not in SUPPORTED_CITIES:
            return None
        stem = _PROVINCE_FORM_STEMS.get(prov, "")
        if stem and stem in city_provinces(rest_core):
            return rest_core
        return None
    return None


def is_supported_dest(dest: str | None) -> bool:
    """目的地是否有资料支撑。空值/太短/解析不出具体城市，一律为 ``False``。

    空值必须为 ``False``：没有目的地时 planner 只会乱编。
    """
    return resolve_dest(dest) is not None


def whitelist_text() -> str:
    """给提示词用的受支持城市列表（**从同一份数据生成**）。

    提示词里那份名单必须与代码判定同源。两者分开维护时，代码收紧了而提示词
    还写着旧名单，就会出现"模型以为能规划、代码直接拒绝"的错位——反过来
    （代码放行、提示词拒绝）也一样，实测 `parse_agent("北京玩3天")` 就报
    "请确认目的地，支持：东京/大阪/…"，而北京其实有 4 条攻略资料。
    """
    return "/".join(sorted(SUPPORTED_CITIES))
