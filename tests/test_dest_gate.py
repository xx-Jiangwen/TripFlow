"""目的地闸门的 live 纯函数覆盖。

宿主 planner 在检索/生成前调用同一组目的地判定，因此不受支持或省市区写法
冲突的地名永远不会进入规划。
"""
import pytest

from src.knowledge.paths import xhs_available

requires_snapshot = pytest.mark.skipif(
    not xhs_available(),
    reason="XHS snapshot unavailable (set TRIPFLOW_XHS_DIR)",
)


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
        # 攻略快照检索"云南"命中 0 条，放行等于让 planner 凭空编。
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

    检索按城市名精确过滤。
    实测 `search("北京市")` 命中 **0 条**、`search("北京")` 命中 4 条——
    原样透传会让用户因为多写一个字就拿不到任何攻略，而"检索成功返回 0 条"
    在下游看起来是正常的空结果，不会报错。所以闸门与检索必须用同一个归一化。
    """
    from src.destinations import resolve_dest

    assert resolve_dest(dest) == expected_city
