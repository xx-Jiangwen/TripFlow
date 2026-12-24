"""目的地闸门：不受支持的地点必须在入口被挡下，而不是让 planner 编一份行程。

回归背景：`param_extract` 的提示词里**只举了目的地例子、没有白名单**，`parse_agent`
的提示词里**有白名单**。于是同一句"火星玩3天"：

- 走 `parse_agent` 降级路径 → 稳定拒绝（白名单命中）→ `status="error"` ✅
- 走 `param_extract` 路径 → 模型偶尔把"火星"当合法目的地放行 → planner 为一个
  不存在的地方编出完整多日行程，**校验还全绿**（来源核验拦不住 `llm:*` 推断）❌

实测 `param_extract("火星玩3天")` 5 次里有 1 次返回 `complete=True, dest='火星'`。
`test_orchestrator_handles_invalid_dest` 因此**时过时不过**——测试的偶发性正是
这个缺陷本身，不是测试写坏了。

要点：约束必须由**代码**判定。写在提示词里的规则只是建议，模型可以不遵守；
而"两条路走同一个约束"才是它稳定的前提。
"""
import pytest

from src.knowledge.paths import xhs_available

requires_snapshot = pytest.mark.skipif(
    not xhs_available(),
    reason="XHS snapshot unavailable (set TRIPFLOW_XHS_DIR)",
)


def _state(query, params, complete=True):
    from src.models import IntentResult, IntentType, ParamResult
    from src.state.trip_state import TripState

    return TripState(
        request_id="t",
        raw_query=query,
        rewritten_query=query,
        intent_result=IntentResult(intent=IntentType.TRAVEL, reply=""),
        param_result=ParamResult(params=params, complete=complete),
    )


def test_unsupported_dest_routes_to_incomplete():
    """模型放行了"火星"，路由也必须把它挡回来。"""
    from src.orchestrator import route_by_intent

    assert route_by_intent(_state("火星玩3天", {"dest": "火星", "days": 3})) == "incomplete"
    assert route_by_intent(_state(
        "浙江省上海市玩3天", {"dest": "浙江省上海市", "days": 3},
    )) == "incomplete"
    assert route_by_intent(_state(
        "广东省北京市玩3天", {"dest": "广东省北京市", "days": 3},
    )) == "incomplete"


@requires_snapshot
def test_supported_dest_proceeds():
    from src.orchestrator import route_by_intent

    assert route_by_intent(_state("东京玩3天", {"dest": "东京", "days": 3})) == "proceed"
    assert route_by_intent(_state("北京玩5天", {"dest": "北京", "days": 5})) == "proceed"


def test_cancellation_still_wins_over_dest_check():
    """取消优先于一切——包括目的地检查。"""
    from src.orchestrator import route_by_intent

    assert route_by_intent(_state("算了不去了", {"dest": "火星", "days": 3})) == "cancel"


def test_missing_params_still_incomplete():
    """参数不完整仍是 incomplete（别把新分支写成唯一出口）。"""
    from src.orchestrator import route_by_intent

    assert route_by_intent(_state("随便说说", {}, complete=False)) == "incomplete"


@pytest.mark.parametrize(
    "dest,expected",
    [
        # 数据里有：必须放行
        pytest.param("东京", True, marks=requires_snapshot),
        pytest.param("大阪", True, marks=requires_snapshot),
        pytest.param("北京", True, marks=requires_snapshot),
        pytest.param("北京市", True, marks=requires_snapshot),
        pytest.param("上海", True, marks=requires_snapshot),
        pytest.param("成都", True, marks=requires_snapshot),
        pytest.param("昆明", True, marks=requires_snapshot),
        pytest.param("哈尔滨", True, marks=requires_snapshot),
        pytest.param("乌鲁木齐", True, marks=requires_snapshot),
        # 省名/前缀归一化：能解析出具体城市就放行
        pytest.param("云南省昆明", True, marks=requires_snapshot),
        pytest.param("广东省广州市", True, marks=requires_snapshot),
        pytest.param("内蒙古自治区呼和浩特", True, marks=requires_snapshot),
        pytest.param("浙江省杭州市", True, marks=requires_snapshot),
        pytest.param("江苏省南京", True, marks=requires_snapshot),
        # 省名与城市归属冲突：不能剥掉省名后静默当成另一座城市
        ("浙江省上海市", False), ("广东省北京市", False),
        ("江苏省广州市", False), ("浙江省东京", False),
        # 数据里没有：必须挡住（否则 planner 只能编）
        ("火星", False), ("月球", False), ("亚特兰蒂斯", False),
        ("霍格沃茨", False), ("", False), (None, False),
        # **省名本身不是目的地**：它不是一个能检索的城市。实测
        # `RAGStore.search("云南")` 命中 0 条，放行等于让 planner 凭空编。
        ("云南省", False), ("广东", False), ("云南", False),
        # **省名不得当通行证**：省名 + 不存在的地名必须拒绝。
        # 上一版用"词干双向包含"判断，省名被包含在输入里就全放行了——
        # 实测 `云南火星玩3天` 返回"已生成3天行程"，标题《云南昆明3天"火星感"
        # 地质人文行程》：**把"火星"静默替换成昆明还报成功**。
        ("云南火星", False), ("北京火星", False), ("广东霍格沃茨", False),
        ("东京火星", False), ("浙江省亚特兰蒂斯", False),
        # 真实存在但**没有资料**的城市：同样必须拒绝
        ("四川省阿坝州", False), ("云南省丽江", False), ("浙江省乌镇", False),
        ("广东省珠海", False), ("新疆喀什", False), ("陕西省华山", False),
        # 包含匹配会把这类非地名误命中
        ("成都火锅", False),
    ],
)
def test_supported_dest_matrix(dest, expected):
    """正反用例。判定从**数据推导**（`cities.json` + `data/guides/*.md`），
    不是手抄一份名单——手抄的名单会与数据漂移而无人察觉，这正是原缺陷的成因。
    """
    from src.destinations import is_supported_dest

    assert is_supported_dest(dest) is expected, f"{dest!r} 判定错误"


@requires_snapshot
def test_conflicting_province_city_is_rejected_not_silently_renamed():
    """「浙江省上海市」不能被剥成上海——用户写了一个自相矛盾的地名。"""
    from src.destinations import province_prefix_conflict, resolve_dest

    assert resolve_dest("浙江省上海市") is None
    assert resolve_dest("广东省北京市") is None
    assert resolve_dest("浙江省东京") is None
    assert resolve_dest("浙江省杭州市") == "杭州"
    assert province_prefix_conflict("浙江省上海市", 3, "上海") == "浙江省"
    # 并列城市不是省份前缀：北京上海是两个合法城市
    assert province_prefix_conflict("北京上海", 2, "上海") is None

def test_single_char_stem_is_rejected():
    """单字/过短输入不算命中。

    「都」曾能匹配「成都」，那是误命中——宁可让用户把目的地说完整，
    也不要为一个字符串恰好被包含的地方编排行程。
    """
    from src.destinations import is_supported_dest

    assert is_supported_dest("都") is False
    assert is_supported_dest("市") is False


@requires_snapshot
def test_whitelist_is_derived_from_data_not_hardcoded():
    """受支持城市规模必须反映真实数据量，而不是内置的那一小撮兜底城市。

    兜底集只有 10 个境外城市；真实数据是 32 城国内 + 攻略里的境外城市。
    若这条断言失败，通常意味着**数据读取路径写坏了**（比如 cities.json 的
    结构变了），而它会静默退化成兜底集——所有国内城市一并被判"不支持"。
    """
    from src.destinations import SUPPORTED_CITIES

    assert len(SUPPORTED_CITIES) > 20, (
        f"只加载到 {len(SUPPORTED_CITIES)} 个城市，疑似退化成兜底集："
        f"{sorted(SUPPORTED_CITIES)}"
    )


@pytest.mark.parametrize(
    "dest,expected_city",
    [
        ("北京", "北京"), ("北京市", "北京"),
        ("云南省昆明", "昆明"), ("昆明", "昆明"),
        ("广东省广州市", "广州"),
        ("内蒙古自治区呼和浩特", "呼和浩特"),
    ],
)
@requires_snapshot
def test_resolve_dest_normalizes_to_searchable_city(dest, expected_city):
    """归一化必须给出**检索层能用的城市名**。

    检索按城市名**精确**过滤（`RAGStore.search` 的 `where={"city": city}`）。
    实测 `search("北京市")` 命中 **0 条**、`search("北京")` 命中 4 条——
    原样透传会让用户因为多写一个字就拿不到任何攻略，而"检索成功返回 0 条"
    在下游看起来是正常的空结果，不会报错。所以闸门与检索必须用同一个归一化。
    """
    from src.destinations import resolve_dest

    assert resolve_dest(dest) == expected_city


def test_whitelist_in_prompt_matches_code_data():
    """提示词里的白名单必须与代码判定**同源**，不能各维护一份。

    实测分叉的后果：`parse_agent("北京玩3天")` 报
    "请确认目的地，支持：东京/大阪/京都/北海道/首尔/曼谷/新加坡/巴黎/纽约/伦敦"
    ——北京有 4 条攻略资料，`param_extract` 能正常规划，可一旦触发降级解析
    就被自己的提示词说成"不支持"，用户看到的是**错误的失败原因**。
    """
    from src.agents.parse_agent import SYSTEM_PROMPT
    from src.destinations import SUPPORTED_CITIES

    missing = [c for c in SUPPORTED_CITIES if c not in SYSTEM_PROMPT]
    assert not missing, f"提示词白名单缺少这些真实城市: {missing}"


# ---------------------------------------------------------------------------
# 降级解析失败时不得沿用上游那份没通过校验的参数
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_parse_failure_clears_stale_parsed(monkeypatch):
    """`parse_node` 失败必须**清空** `parsed`，否则下游会拿旧参数继续规划。

    这是那个偶发失败真正的机制：`param_extract` 偶尔放行 `dest='火星'`，路由按
    目的地闸门转到 `parse` 降级；`parse_agent` 正确拒绝（白名单外），但
    `parse_node` 只返回 `errors`、没动 `parsed`，于是那个 `dest='火星'` 留在状态里，
    搜索照跑、planner 照编——《火星三日地表探索概念行程》。状态还是 `partial`
    而不是 `error`，测试因此**时过时不过**。

    "降级失败"必须等于"没有可信参数"，不能说成"用上游那份继续跑"。
    """
    from src import orchestrator as orch
    from src.models import ParsedConstraint
    from src.state.trip_state import TripState

    async def _boom(*a, **k):
        raise ValueError("目的地不在白名单")

    monkeypatch.setattr(orch, "parse_agent", _boom)

    stale = ParsedConstraint(dest="火星", days=3)
    state = TripState(
        request_id="t", raw_query="火星玩3天", parsed=stale,
    )
    out = await orch.parse_node(state)

    assert "parsed" in out, "失败时也必须显式覆盖 parsed，不能只写 errors"
    assert out["parsed"] is None, f"旧的 parsed 没被清掉: {out.get('parsed')!r}"
    assert out.get("errors"), "失败原因不能丢"


@pytest.mark.asyncio
async def test_plan_node_refuses_unsupported_dest(monkeypatch):
    """即使 state 被直接构造成不受支持的目的地，plan_node 也必须拒绝规划。

    路由层的闸门是本轮决策，而 state 可能来自历史或测试。闸门放在**真正会
    编内容的地方**才最可靠——否则 planner 会为不存在的地点编出完整行程，
    而且 `llm:推理` 来源能通过核验、状态还可能是 `partial`。
    """
    from src import orchestrator as orch
    from src.models import ParsedConstraint
    from src.state.trip_state import TripState

    async def _fake_plan(*a, **k):
        raise AssertionError("不受支持的目的地不该走到 planner")

    monkeypatch.setattr(orch, "plan_agent", _fake_plan)

    state = TripState(
        request_id="t", raw_query="火星玩3天",
        parsed=ParsedConstraint(dest="火星", days=3),
    )
    out = await orch.plan_node(state)

    itin = out["itinerary"]
    assert itin.status == "error", f"应为 error，实际 {itin.status}"
    assert itin.days == [], "拒绝规划时不得产出任何日程"
