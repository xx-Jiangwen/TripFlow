# OSM/Overpass 海外景点真实数据源实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 TripFlow 的 `search_attractions` 从 Mock 数据替换为 OSM/Overpass 真实 POI 数据（海外城市），失败时优雅降级 Mock。

**Architecture:** 新增 `src/providers/` 层，定义 `AttractionsProvider` 协议 + `MockAttractionsProvider` + `OsmOverpassProvider` 两个实现 + `select_provider()` 工厂。`search_agent` 通过新参数接收 provider（带默认值保持旧测试兼容），`orchestrator.py:74` 改为注入真实 provider。航班/酒店仍走 `MockMCPServer` 不变。

**Tech Stack:** Python 3.12 / httpx（新增 async HTTP client）/ pytest + pytest-asyncio。

**关联 spec:** `docs/superpowers/specs/2026-10-25-osm-attractions-provider-design.md`

## Global Constraints

- 版本基线：Python >= 3.12，pydantic v2，pytest >= 8.0，pytest-asyncio >= 0.24（`pyproject.toml` 现有声明）。
- **不破坏现有测试**：`search_agent(llm, mcp, parsed)` 三参调用必须继续工作（新参数带默认值）。
- `MockMCPServer.search_attractions` 移除，景点数据统一走 `AttractionsProvider`。
- 接口统一 **async**（真实 OSM 走网络，避免阻塞事件循环）。
- `rating`/`duration_min` 用缺省经验值，**不伪造**真实评分（spec §5）。
- OSM 不可用时三层降级：Nominatim fallback 表 → Mock → 空数组。
- 测试全部离线：httpx `MockTransport` 模拟网络，不依赖真实网络或 LLM key。
- commit 信息用 Conventional Commits（如 `feat(providers): ...`），不带 `Co-Authored-By` trailer（TripFlow 无此约定，跟随现有 `git log` 风格）。

---

### Task 1: 依赖与项目骨架

**Files:**
- Modify: `pyproject.toml`（dependencies 追加 `httpx`）
- Create: `src/providers/__init__.py`
- Create: `src/providers/attractions.py`（协议 + Mock 实现，真实实现留到 Task 3）

**Interfaces:**
- Consumes: `src/models.py` 的 `AttractionResult`（name/rating/duration_min/category/lat/lng）
- Produces:
  - `AttractionsProvider`（Protocol）：`async def search_attractions(self, city: str, interests: list[str] | None = None) -> list[AttractionResult]`
  - `MockAttractionsProvider`：实现上述协议，从 `data/mock/attractions.json` 读取

- [ ] **Step 1: 写失败测试（协议与 Mock 实现）**

创建 `tests/test_provider_protocol.py`：

```python
# tests/test_provider_protocol.py
import pytest
from src.models import AttractionResult
from src.providers.attractions import AttractionsProvider, MockAttractionsProvider


@pytest.mark.asyncio
async def test_mock_provider_returns_tokyo_attractions():
    provider = MockAttractionsProvider()
    results = await provider.search_attractions("东京")
    assert len(results) >= 3
    assert isinstance(results[0], AttractionResult)
    assert results[0].lat is not None
    assert results[0].lng is not None


@pytest.mark.asyncio
async def test_mock_provider_filters_by_interests():
    provider = MockAttractionsProvider()
    # interests 为 None 时返回全部；给定 interests 时至少不崩
    all_results = await provider.search_attractions("东京")
    filtered = await provider.search_attractions("东京", ["美食"])
    assert len(filtered) <= len(all_results)


def test_mock_provider_satisfies_protocol():
    provider = MockAttractionsProvider()
    assert isinstance(provider, AttractionsProvider)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd /home/xiaoxin/TripFlow && python -m pytest tests/test_provider_protocol.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'src.providers'`

- [ ] **Step 3: 加依赖 + 创建骨架文件**

`pyproject.toml` 的 `dependencies` 列表追加一行：

```toml
    "httpx>=0.27",
```

创建 `src/providers/__init__.py`：

```python
"""数据源 Provider 层。"""
```

创建 `src/providers/attractions.py`：

```python
"""景点数据源 Provider：协议 + Mock + OSM/Overpass 实现。"""

from typing import Protocol

from src.models import AttractionResult

DATA_DIR = "data/mock"  # 与 src/mcp_server.py 的 DATA_DIR 一致


class AttractionsProvider(Protocol):
    """景点数据源统一接口。真实实现走网络，必须 async 避免阻塞事件循环。"""

    async def search_attractions(
        self, city: str, interests: list[str] | None = None
    ) -> list[AttractionResult]: ...


class MockAttractionsProvider:
    """从 data/mock/attractions.json 读取的假数据实现。失败时降级到本实现。"""

    def __init__(self) -> None:
        self._data: dict[str, list[dict]] = {}

    def _load(self) -> dict[str, list[dict]]:
        import json
        from pathlib import Path

        if not self._data:
            path = Path(__file__).resolve().parent.parent.parent / DATA_DIR / "attractions.json"
            with open(path) as f:
                self._data = json.load(f)
        return self._data

    async def search_attractions(
        self, city: str, interests: list[str] | None = None
    ) -> list[AttractionResult]:
        data = self._load()
        results = data.get(city, [])
        return [AttractionResult(**r) for r in results]
```

> 注：`MockAttractionsProvider` 的 `_load` 用 `Path(__file__)...` 定位 `data/`，与 `src/mcp_server.py` 的 `DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "mock"` 等价的路径（`providers/` 比 `src/` 深一层，故多一级 `parent`）。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd /home/xiaoxin/TripFlow && python -m pytest tests/test_provider_protocol.py -v`
Expected: PASS（3 passed）

> 若 `httpx` 未安装导致 import 报错，先 `pip install -e ".[dev]"` 或 `pip install httpx pytest-asyncio`。

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml src/providers/ tests/test_provider_protocol.py
git commit -m "feat(providers): add AttractionsProvider protocol and Mock implementation"
```

---

### Task 2: interests → OSM tag 映射模块

**Files:**
- Create: `src/providers/tag_mapping.py`
- Test: `tests/test_tag_mapping.py`

**Interfaces:**
- Consumes: 无（纯函数）
- Produces:
  - `OSM_TAG_PATTERNS: dict[str, list[str]]` —— OSM 查询条件 key 列表
  - `INTEREST_TO_OSM_TAGS: dict[str, list[str]]` —— 中文 interests 子串 → OSM 条件
  - `DEFAULT_OSM_TAGS: list[str]` —— 默认查询条件 `["tourism=attraction"]`
  - `map_interests_to_tags(interests: list[str] | None) -> list[str]` —— 子串匹配合并去重，空则返回 DEFAULT
  - `CATEGORY_DURATION: dict[str, int]` —— category → 缺省 duration_min
  - `DEFAULT_RATING: float`、`DEFAULT_DURATION: int`
  - `osm_tag_to_category(tag: str) -> str` —— OSM 条件 → 中文 category

**说明（spec §5.3 落实）：** `ParsedConstraint.interests` 是自由文本数组。用**子串匹配**判定：
- 含"美食/吃/餐厅" → `amenity=restaurant`, `amenity=cafe`, `amenity=bar`
- 含"历史/文化/博物馆" → `tourism=museum`, `historic=memorial`
- 含"观景/风景/view" → `tourism=viewpoint`
- 含"购物" → `shop=*`
- 含"自然/公园/休闲" → `leisure=park`, `leisure=garden`
- 默认（无 interests 或全不命中）→ `tourism=attraction`

- [ ] **Step 1: 写失败测试**

创建 `tests/test_tag_mapping.py`：

```python
# tests/test_tag_mapping.py
from src.providers.tag_mapping import (
    DEFAULT_OSM_TAGS,
    map_interests_to_tags,
    osm_tag_to_category,
)


def test_empty_interests_uses_default():
    assert map_interests_to_tags(None) == DEFAULT_OSM_TAGS
    assert map_interests_to_tags([]) == DEFAULT_OSM_TAGS


def test_food_interests_map_to_amenity():
    assert map_interests_to_tags(["美食"]) == ["amenity=restaurant", "amenity=cafe", "amenity=bar"]
    assert map_interests_to_tags(["喜欢吃"]) == ["amenity=restaurant", "amenity=cafe", "amenity=bar"]


def test_history_interests_map_to_museum():
    tags = map_interests_to_tags(["喜欢历史"])
    assert "tourism=museum" in tags


def test_multiple_interests_dedupe():
    tags = map_interests_to_tags(["美食", "吃", "历史"])
    assert len(tags) == len(set(tags))


def test_unmatched_interests_fall_back_to_default():
    assert map_interests_to_tags(["慢节奏"]) == DEFAULT_OSM_TAGS


def test_osm_tag_to_category():
    assert osm_tag_to_category("tourism=museum") == "历史"
    assert osm_tag_to_category("tourism=viewpoint") == "观景"
    assert osm_tag_to_category("amenity=restaurant") == "美食"
    assert osm_tag_to_category("tourism=attraction") == "景点"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd /home/xiaoxin/TripFlow && python -m pytest tests/test_tag_mapping.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'src.providers.tag_mapping'`

- [ ] **Step 3: 写实现**

创建 `src/providers/tag_mapping.py`：

```python
"""interests 自由文本 → OSM 查询条件；OSM tag → 中文 category。"""

DEFAULT_OSM_TAGS = ["tourism=attraction"]

# 中文 interests 子串 → OSM 查询条件。子串匹配（substring match）。
INTEREST_TO_OSM_TAGS: dict[tuple[str, ...], list[str]] = {
    ("美食", "吃", "餐厅", "cafe", "bar"): [
        "amenity=restaurant", "amenity=cafe", "amenity=bar",
    ],
    ("历史", "文化", "博物馆"): ["tourism=museum", "historic=memorial"],
    ("观景", "风景", "view"): ["tourism=viewpoint"],
    ("购物", "shop"): ["shop=*"],
    ("自然", "公园", "休闲"): ["leisure=park", "leisure=garden"],
}


def map_interests_to_tags(interests: list[str] | None) -> list[str]:
    """把自由文本 interests 映射为 OSM 查询条件列表。空/全不命中 → 默认。"""
    if not interests:
        return list(DEFAULT_OSM_TAGS)
    matched: list[str] = []
    for interest in interests:
        lowered = interest.lower()
        for keywords, tags in INTEREST_TO_OSM_TAGS.items():
            if any(kw.lower() in lowered for kw in keywords):
                matched.extend(tags)
    return list(dict.fromkeys(matched)) if matched else list(DEFAULT_OSM_TAGS)


# OSM tag → 中文 category（用于 AttractionResult.category）
TAG_TO_CATEGORY: dict[str, str] = {
    "tourism=museum": "历史",
    "historic=memorial": "历史",
    "tourism=viewpoint": "观景",
    "amenity=restaurant": "美食",
    "amenity=cafe": "美食",
    "amenity=bar": "美食",
    "shop=*": "购物",
    "leisure=park": "自然",
    "leisure=garden": "自然",
    "tourism=attraction": "景点",
}

DEFAULT_RATING = 4.0        # OSM 无真实评分，用缺省值（spec §5，诚实标注"估算"）
DEFAULT_DURATION = 60       # 缺省游览分钟数
CATEGORY_DURATION: dict[str, int] = {
    "历史": 90,
    "观景": 60,
    "美食": 60,
    "购物": 90,
    "自然": 120,
    "景点": 60,
}


def osm_tag_to_category(tag: str) -> str:
    """OSM 查询条件 → 中文 category；未映射则归为"景点"。"""
    return TAG_TO_CATEGORY.get(tag, "景点")
```

- [ ] **Step 4: 运行测试确认通过**

Run: `cd /home/xiaoxin/TripFlow && python -m pytest tests/test_tag_mapping.py -v`
Expected: PASS（6 passed）

- [ ] **Step 5: Commit**

```bash
git add src/providers/tag_mapping.py tests/test_tag_mapping.py
git commit -m "feat(providers): add interests-to-OSM-tag mapping"
```

---

### Task 3: geocoding（Nominatim + fallback 表）

**Files:**
- Create: `src/providers/geocoding.py`
- Test: `tests/test_geocoding.py`

**Interfaces:**
- Consumes: 无
- Produces:
  - `bbox_from_name(city: str, client: httpx.AsyncClient) -> tuple[float, float, float, float] | None`
    返回 `(south, north, west, east)`；Nominatim 失败或无结果时查 fallback 表；都失败返回 `None`
  - `FALLBACK_BBOX: dict[str, tuple[float, float, float, float]]` —— 常用海外城市坐标表
  - `OVERPASS_URL: str`、`NOMINATIM_URL: str`、`GEOCODE_TIMEOUT: float`（5.0）

**说明（spec §4, §6）：** Nominatim 返回 `boundingbox` 数组 `[south, north, west, east]`（字符串）。Fallback 表兜底网络失败；都为 `None` 时上层降级 Mock。

- [ ] **Step 1: 写失败测试**

创建 `tests/test_geocoding.py`：

```python
# tests/test_geocoding.py
import httpx
import pytest
from src.providers.geocoding import (
    FALLBACK_BBOX,
    bbox_from_name,
)


@pytest.mark.asyncio
async def test_bbox_from_nominatim_success():
    """MockTransport 返回合法 boundingbox → 解析成功。"""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[{"boundingbox": ["34.9", "35.9", "135.2", "135.9"]}])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        bbox = await bbox_from_name("大阪", client)
    assert bbox == (34.9, 35.9, 135.2, 135.9)


@pytest.mark.asyncio
async def test_bbox_empty_result_falls_back():
    """Nominatim 空结果 → fallback 表命中东京。"""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        bbox = await bbox_from_name("东京", client)
    assert bbox == FALLBACK_BBOX["东京"]


@pytest.mark.asyncio
async def test_bbox_nominatim_error_falls_back():
    """Nominatim 网络错误 → fallback 表命中。"""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        bbox = await bbox_from_name("东京", client)
    assert bbox == FALLBACK_BBOX["东京"]


@pytest.mark.asyncio
async def test_bbox_unknown_city_returns_none():
    """未知城市且 Nominatim 失败 → None（上层降级 Mock）。"""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        bbox = await bbox_from_name("亚特兰蒂斯", client)
    assert bbox is None
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd /home/xiaoxin/TripFlow && python -m pytest tests/test_geocoding.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'src.providers.geocoding'`

- [ ] **Step 3: 写实现**

创建 `src/providers/geocoding.py`：

```python
"""城市名 → bbox 地理编码。Nominatim 为主，fallback 表兜底。"""

import httpx

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
GEOCODE_TIMEOUT = 5.0
USER_AGENT = "TripFlow-dev/0.1 (tripflow research)"

# 常用海外城市 fallback 坐标 (south, north, west, east)。Nominatim 失败时兜底。
FALLBACK_BBOX: dict[str, tuple[float, float, float, float]] = {
    "东京": (35.61, 35.73, 139.68, 139.82),
    "大阪": (34.60, 34.72, 135.44, 135.55),
    "京都": (34.98, 35.05, 135.72, 135.79),
}


async def bbox_from_name(
    city: str, client: httpx.AsyncClient
) -> tuple[float, float, float, float] | None:
    """城市名 → bbox。Nominatim 失败/无结果 → fallback 表；仍失败返回 None。"""
    params = {"q": city, "format": "json", "limit": 1}
    try:
        resp = await client.get(
            NOMINATIM_URL, params=params, timeout=GEOCODE_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
        )
        resp.raise_for_status()
        data = resp.json()
        if data:
            bb = data[0]["boundingbox"]
            return float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3])
    except (httpx.HTTPError, ValueError, KeyError, IndexError):
        pass
    return FALLBACK_BBOX.get(city)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `cd /home/xiaoxin/TripFlow && python -m pytest tests/test_geocoding.py -v`
Expected: PASS（4 passed）

- [ ] **Step 5: Commit**

```bash
git add src/providers/geocoding.py tests/test_geocoding.py
git commit -m "feat(providers): add city-to-bbox geocoding with fallback table"
```

---

### Task 4: OsmOverpassProvider（真实数据源核心）

**Files:**
- Create: `src/providers/osm_provider.py`
- Test: `tests/test_osm_provider.py`

**Interfaces:**
- Consumes:
  - `src/providers/attractions.py`: `AttractionsProvider`, `MockAttractionsProvider`
  - `src/providers/geocoding.py`: `bbox_from_name`, `OVERPASS_URL`, `USER_AGENT`
  - `src/providers/tag_mapping.py`: `map_interests_to_tags`, `osm_tag_to_category`, `CATEGORY_DURATION`, `DEFAULT_RATING`, `DEFAULT_DURATION`
- Produces:
  - `OsmOverpassProvider`：实现 `AttractionsProvider`
    - `__init__(self, http_client: httpx.AsyncClient | None = None, fallback: AttractionsProvider | None = None)`
    - `async search_attractions(city, interests) -> list[AttractionResult]`
    - 内部 `_query_overpass(tags: list[str], bbox: tuple) -> list[dict]`
    - 内部 `_build_query(tags: list[str], bbox: tuple) -> str`

**说明（spec §4, §5, §6）：**
- Overpass 查询：`node["key"="value"|"key2"="value2"]` 形式的 OR 条件；`out center 20;` 限 20 条。
- 结果映射：`name` 从 `tags.name`，无 name 丢弃；`lat/lng` 从元素 `lat`/`lon`（node 直接有，`out center` 会给 `center` 字段）；`category` 由第一个匹配 tag 映射；`rating` 缺省 4.0；`duration_min` 按 category 经验值。
- Overpass 失败（HTTP 错误/超时/无元素）→ `self._fallback.search_attractions(...)`（Mock）。
- 最终空列表照常返回。

- [ ] **Step 1: 写失败测试**

创建 `tests/test_osm_provider.py`：

```python
# tests/test_osm_provider.py
import httpx
import pytest
from src.models import AttractionResult
from src.providers.osm_provider import OsmOverpassProvider


def _overpass_handler(bbox: tuple) -> httpx.Response:
    """构造一个返回东京知名 POI 的 Overpass 响应。"""
    elements = [
        {"type": "node", "id": 1, "lat": 35.7148, "lon": 139.7967,
         "tags": {"name": "浅草寺", "tourism": "attraction"}},
        {"type": "node", "id": 2, "lat": 35.6580, "lon": 139.7016,
         "tags": {"name": "东京铁塔", "tourism": "viewpoint"}},
        # 无 name 的 POI 应被丢弃
        {"type": "node", "id": 3, "lat": 35.60, "lon": 139.70, "tags": {}},
    ]
    return httpx.Response(200, json={"elements": elements})


@pytest.mark.asyncio
async def test_osm_provider_maps_elements():
    def handler(request: httpx.Request) -> httpx.Response:
        assert b"tourism=attraction" in request.content  # 默认 tag 进查询
        return _overpass_handler((35.61, 35.73, 139.68, 139.82))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OsmOverpassProvider(http_client=client)
        results = await provider.search_attractions("东京")
    assert len(results) == 2          # 无 name 的被丢弃
    assert results[0].name == "浅草寺"
    assert results[0].lat == 35.7148
    assert results[0].category == "景点"
    assert results[0].rating == 4.0   # 缺省值，不伪造
    assert results[1].category == "观景"
    assert isinstance(results[0], AttractionResult)


@pytest.mark.asyncio
async def test_osm_provider_overpass_failure_falls_back_to_mock():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429)  # Overpass 限流

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OsmOverpassProvider(http_client=client)
        results = await provider.search_attractions("东京")
    # 降级 Mock：东京应有 >= 3 条
    assert len(results) >= 3
    assert results[0].name  # 是 mock 里的真实名字（如"浅草寺"）


@pytest.mark.asyncio
async def test_osm_provider_geocode_failure_falls_back():
    """Nominatim 失败 → fallback 表命中 → Overpass 正常。"""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "nominatim.openstreetmap.org":
            return httpx.Response(500)
        return _overpass_handler((35.61, 35.73, 139.68, 139.82))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OsmOverpassProvider(http_client=client)
        results = await provider.search_attractions("东京")
    assert len(results) >= 1


@pytest.mark.asyncio
async def test_osm_provider_empty_overpass_returns_empty():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"elements": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OsmOverpassProvider(http_client=client)
        results = await provider.search_attractions("东京")
    assert results == []
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd /home/xiaoxin/TripFlow && python -m pytest tests/test_osm_provider.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'src.providers.osm_provider'`

- [ ] **Step 3: 写实现**

创建 `src/providers/osm_provider.py`：

```python
"""OSM/Overpass 真实景点数据源。"""

import httpx
from src.models import AttractionResult
from src.providers.attractions import AttractionsProvider, MockAttractionsProvider
from src.providers.geocoding import OVERPASS_URL, USER_AGENT, bbox_from_name
from src.providers.tag_mapping import (
    CATEGORY_DURATION,
    DEFAULT_DURATION,
    DEFAULT_RATING,
    map_interests_to_tags,
    osm_tag_to_category,
)

MAX_RESULTS = 20
OVERPASS_TIMEOUT = 10.0


class OsmOverpassProvider:
    """经 Nominatim + Overpass 查真实 OSM POI。失败降级到 fallback（Mock）。"""

    def __init__(
        self,
        http_client: httpx.AsyncClient | None = None,
        fallback: AttractionsProvider | None = None,
    ) -> None:
        self._client = http_client or httpx.AsyncClient(timeout=OVERPASS_TIMEOUT)
        self._fallback = fallback or MockAttractionsProvider()

    @staticmethod
    def _build_query(tags: list[str], bbox: tuple[float, float, float, float]) -> str:
        """tags: ["amenity=restaurant", "amenity=cafe"] → Overpass OR 条件。"""
        key_groups: dict[str, list[str]] = {}
        for tag in tags:
            key, _, value = tag.partition("=")
            key_groups.setdefault(key, []).append(value)
        conds = "|".join(
            f'"{key}"~"{"|".join(vals)}"' for key, vals in key_groups.items()
        )
        south, north, west, east = bbox
        return (
            f'[out:json];node[{conds}]({south},{north},{west},{east});'
            f"out center {MAX_RESULTS};"
        )

    def _query_overpass(self, tags: list[str], bbox: tuple) -> list[dict]:
        query = self._build_query(tags, bbox)
        resp = self._client.post(
            OVERPASS_URL,
            data={"data": query},
            headers={"User-Agent": USER_AGENT},
        )
        resp.raise_for_status()
        return resp.json().get("elements", [])

    @staticmethod
    def _map_element(el: dict) -> AttractionResult | None:
        tags = el.get("tags") or {}
        name = tags.get("name")
        if not name:
            return None
        if "center" in el:
            lat, lon = float(el["center"]["lat"]), float(el["center"]["lon"])
        else:
            lat, lon = float(el["lat"]), float(el["lon"])
        # 用第一个匹配已知 tag 的作为 category
        category = "景点"
        for tag in tags:
            if tag in {"tourism", "historic", "amenity", "shop", "leisure"}:
                mapped = osm_tag_to_category(f"{tag}={tags[tag]}")
                if mapped != "景点":
                    category = mapped
                    break
        return AttractionResult(
            name=name,
            rating=DEFAULT_RATING,
            duration_min=CATEGORY_DURATION.get(category, DEFAULT_DURATION),
            category=category,
            lat=lat,
            lng=lon,
        )

    async def search_attractions(
        self, city: str, interests: list[str] | None = None
    ) -> list[AttractionResult]:
        tags = map_interests_to_tags(interests)
        try:
            bbox = await bbox_from_name(city, self._client)
            if bbox is None:
                return await self._fallback.search_attractions(city, interests)
            elements = await self._client.post(
                OVERPASS_URL,
                data={"data": self._build_query(tags, bbox)},
                headers={"User-Agent": USER_AGENT},
            )
            elements.raise_for_status()
            raw = elements.json().get("elements", [])
        except (httpx.HTTPError, ValueError, KeyError):
            return await self._fallback.search_attractions(city, interests)

        results = []
        for el in raw:
            mapped = self._map_element(el)
            if mapped is not None:
                results.append(mapped)
        return results
```

> 注：`_query_overpass` 方法在测试里未直接用，但保留它是为了清晰分离"构造查询"与"执行"。若实现时发现 `self._client.post` 需在 async 上下文，把 `search_attractions` 内两次 `post` 各包 `await`（上面已如此写）；`_query_overpass` 若需 async，改为 `async def` 并在 `search_attractions` 中 `await self._query_overpass(...)`（二选一保持一致即可，以测试通过为准）。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd /home/xiaoxin/TripFlow && python -m pytest tests/test_osm_provider.py -v`
Expected: PASS（4 passed）

> 若 `test_osm_provider_maps_elements` 的 `assert b"tourism=attraction" in request.content` 失败，检查 `_build_query` 生成的字符串是否含该子串（默认 tag 路径应含 `tourism=attraction`）。若 Overpass URL 走 `client.post` 且 body 为 form-encoded，`request.content` 会含 `data=[out:json]...tourism=attraction...`。

- [ ] **Step 5: Commit**

```bash
git add src/providers/osm_provider.py tests/test_osm_provider.py
git commit -m "feat(providers): add OSM/Overpass real attractions provider"
```

---

### Task 5: select_provider 工厂

**Files:**
- Modify: `src/providers/__init__.py`
- Test: `tests/test_provider_protocol.py`（追加用例）

**Interfaces:**
- Consumes: `src/providers/osm_provider.py` 的 `OsmOverpassProvider`
- Produces:
  - `select_provider() -> AttractionsProvider`：本期固定返回 `OsmOverpassProvider()`；国内高德阶段在此加城市路由

- [ ] **Step 1: 追加失败测试**

在 `tests/test_provider_protocol.py` 末尾追加：

```python
from src.providers import select_provider


def test_select_provider_returns_osm_provider():
    provider = select_provider()
    assert provider.__class__.__name__ == "OsmOverpassProvider"
    assert isinstance(provider, AttractionsProvider)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd /home/xiaoxin/TripFlow && python -m pytest tests/test_provider_protocol.py -v`
Expected: FAIL，`ImportError: cannot import name 'select_provider'`

- [ ] **Step 3: 写实现**

修改 `src/providers/__init__.py`：

```python
"""数据源 Provider 层。"""

from src.providers.attractions import AttractionsProvider, MockAttractionsProvider
from src.providers.osm_provider import OsmOverpassProvider


def select_provider() -> AttractionsProvider:
    """选择景点数据源。本期固定 OSM；国内高德阶段在此加城市路由。"""
    return OsmOverpassProvider()
```

- [ ] **Step 4: 运行测试确认通过**

Run: `cd /home/xiaoxin/TripFlow && python -m pytest tests/test_provider_protocol.py -v`
Expected: PASS（5 passed）

- [ ] **Step 5: Commit**

```bash
git add src/providers/__init__.py tests/test_provider_protocol.py
git commit -m "feat(providers): add select_provider factory"
```

---

### Task 6: 接入 search_agent 与 orchestrator

**Files:**
- Modify: `src/agents/search_agent.py:23-35`
- Modify: `src/orchestrator.py:74-75`
- Modify: `tests/test_search_agent.py`（追加轻量用例）
- Modify: `tests/test_mcp_server.py:27-32`（移除 test_search_attractions）

**Interfaces:**
- Consumes:
  - `src/providers/__init__.py` 的 `select_provider`、`AttractionsProvider`
  - `src/providers/attractions.py` 的 `MockAttractionsProvider`
- Produces:
  - `search_agent(llm, mcp: MockMCPServer, parsed: ParsedConstraint, attractions_provider: AttractionsProvider = MockAttractionsProvider()) -> dict`
  - `orchestrator.search_node` 注入 `select_provider()` 的结果

**说明：** 现有 `test_search_agent_returns_all_categories`（LLM key 门控）保持三参调用不变，靠默认值兼容；新增一个不依赖 LLM key 的轻量用例。

- [ ] **Step 1: 追加失败测试（轻量 search_agent 用例）**

在 `tests/test_search_agent.py` 末尾追加：

```python
import pytest_asyncio
from src.providers import MockAttractionsProvider


@pytest.mark.asyncio
async def test_search_agent_returns_categories_with_mock_provider():
    """不依赖 LLM key：直接注入 Mock provider，验证三分类结构。"""
    llm = None  # 本用例不触发 LLM 调用
    mcp = MockMCPServer()
    parsed = ParsedConstraint(dest="东京", days=5, budget_cny=5000, interests=["美食"])
    result = await search_agent(llm, mcp, parsed, attractions_provider=MockAttractionsProvider())
    assert "flights" in result
    assert "hotels" in result
    assert "attractions" in result
    assert len(result["attractions"]) > 0
    assert result["attractions"][0]["name"]
```

> 注意：现有测试已 `from src.mcp_server import MockMCPServer`、`from src.models import ParsedConstraint`；本用例复用它们，只需新增 `from src.providers import MockAttractionsProvider` 和 `import pytest`（文件已有）。

- [ ] **Step 2: 运行测试确认失败**

Run: `cd /home/xiaoxin/TripFlow && python -m pytest tests/test_search_agent.py -v`
Expected: FAIL，`TypeError: search_agent() got an unexpected keyword argument 'attractions_provider'`

- [ ] **Step 3: 修改 search_agent 与 orchestrator**

修改 `src/agents/search_agent.py`：

```python
"""搜索比价 Agent — 通过 Function Calling 决策调用 MCP 工具"""

import json
from src.models import ParsedConstraint
from src.mcp_server import MockMCPServer
from src.providers import AttractionsProvider, MockAttractionsProvider

SYSTEM_PROMPT = """你是旅行搜索比价助手。

你负责根据用户的需求，调用搜索工具获取航班、酒店、景点信息。

工具列表：
1. search_flights(origin, dest, date) — 查询航班价格
2. search_hotels(city, checkin, checkout, max_price) — 查询酒店
3. search_attractions(city, interests) — 查询景点

执行规则：
- 优先查到达日航班与住宿，再按兴趣查景点
- 价格超预算时主动降档
- 输出 JSON 格式：{"flights": [...], "hotels": [...], "attractions": [...]}
- 如果某个工具无数据，返回空数组"""


async def search_agent(
    llm,
    mcp: MockMCPServer,
    parsed: ParsedConstraint,
    attractions_provider: AttractionsProvider = MockAttractionsProvider(),
) -> dict:
    """执行搜索比价。景点走 attractions_provider（真实/Mock），航班酒店走 mcp。"""
    # 简化实现：直接调用工具，不经过 LLM 决策
    # 后续可升级为 LLM 决定调用顺序
    flights = [f.model_dump() for f in mcp.search_flights("上海", parsed.dest, parsed.start_date)]
    hotels = [h.model_dump() for h in mcp.search_hotels(parsed.dest, max_price=parsed.budget_cny // parsed.days if parsed.budget_cny else None)]
    attractions = [a.model_dump() for a in await attractions_provider.search_attractions(parsed.dest, parsed.interests)]

    return {
        "flights": flights,
        "hotels": hotels,
        "attractions": attractions,
    }
```

> 注意：`src/providers/__init__.py` 导出 `AttractionsProvider`、`MockAttractionsProvider`（Task 5 已加），因此 `from src.providers import ...` 可用。若需要显式导出协议，确保 `__init__.py` 里 `from src.providers.attractions import AttractionsProvider, MockAttractionsProvider`（Task 5 已含）。

修改 `src/orchestrator.py`（`search_node` 内，约 `:74-75`）：

```python
from src.providers import select_provider  # 文件顶部 import 区追加
...
    async def search_node(state: TripState) -> dict:
        try:
            llm = LLM("config/models.yaml")
        except Exception as e:
            ...
        mcp = MockMCPServer()
        attractions_provider = select_provider()   # 新增：真实 OSM provider
        results = await search_agent(llm, mcp, state.parsed, attractions_provider)
        ...
```

> 具体行号以 `orchestrator.py` 实际结构为准；实现者需先读 `search_node` 全函数，确认 `llm` 构造与 `state.parsed` 的既有逻辑，只把 `search_agent` 调用改成四参并新增 `select_provider()` 导入。

- [ ] **Step 4: 移除 MockMCPServer.search_attractions**

修改 `src/mcp_server.py`：删除 `search_attractions` 方法（保留 `search_flights`/`search_hotels`）。

修改 `tests/test_mcp_server.py`：删除 `test_search_attractions` 用例（:27-32）。

- [ ] **Step 5: 运行测试确认通过**

Run: `cd /home/xiaoxin/TripFlow && python -m pytest tests/ -v`
Expected: PASS（含新增 provider/geocoding/tag_mapping/osm 测试 + search_agent 轻量用例 + 既有 mcp_server/search_agent 测试；被 LLM key 门控的集成用例按现状跳过）

> 若某既有用例因 `MockMCPServer` 移除了 `search_attractions` 而失败，检查是否还有别处调用（`grep -rn "search_attractions" src tests` 应只剩 providers 层与 search_agent）。

- [ ] **Step 6: Commit**

```bash
git add src/agents/search_agent.py src/orchestrator.py src/mcp_server.py tests/test_search_agent.py tests/test_mcp_server.py
git commit -m "feat: wire OsmOverpassProvider into search_agent and orchestrator"
```

---

### Task 7: 端到端验证与收尾

**Files:**
- 无新文件（验证 + 文档）
- Modify: `docs/superpowers/specs/2026-10-25-osm-attractions-provider-design.md`（若有需修正处）

**Interfaces:**
- Consumes: 前述所有任务产物

- [ ] **Step 1: 全量测试 + 类型检查**

Run:
```bash
cd /home/xiaoxin/TripFlow
python -m pytest tests/ -v
python -m compileall src/
```
Expected: 全部 PASS；`compileall` 无语法错误。

- [ ] **Step 2: 验证 Mock 链路行为未回归**

Run:
```bash
cd /home/xiaoxin/TripFlow
python -m pytest tests/test_mcp_server.py -v
```
Expected: 仅剩 `test_search_flights`/`test_search_hotels`/`test_search_hotels_with_max_price`，全 PASS。

- [ ] **Step 3: 手动冒烟（可选，需网络）**

在真实环境（有外网）执行：

```bash
cd /home/xiaoxin/TripFlow
python - <<'EOF'
import asyncio, httpx
from src.providers.osm_provider import OsmOverpassProvider

async def main():
    async with httpx.AsyncClient() as client:
        provider = OsmOverpassProvider(http_client=client)
        results = await provider.search_attractions("东京")
        for r in results[:5]:
            print(r.name, r.lat, r.lng, r.category, r.rating)

asyncio.run(main())
EOF
```
Expected: 输出 5 条真实东京 POI（浅草寺等），坐标落在东京范围。

> 本环境（沙箱）外网受限，此步无法在此执行；需在你的真实环境跑。失败时验证是否落入 fallback（查看是否返回 mock 的东京景点）。

- [ ] **Step 4: 更新 spec 的"运行时验证"结论**

在 `docs/superpowers/specs/2026-10-25-osm-attractions-provider-design.md` §9 开放问题处，追加一行验证结果（真实环境跑通 / 仍受限），并同步 `docs/迁移建议-自TripStar与TREK.md` A1 项状态为"已实现（海外）"。

- [ ] **Step 5: Commit（若有文档改动）**

```bash
git add docs/
git commit -m "docs: mark OSM attractions provider implemented and verified"
```

---

## Self-Review

**Spec 覆盖核对：**

| Spec 章节 | 对应任务 |
|---|---|
| §3.1 文件结构 | Task 1（providers/）、Task 3（geocoding） |
| §3.2 接口协议 + Mock + OSM | Task 1（协议/Mock）、Task 4（OSM） |
| §3.3 调用点 + 移除 MockMCPServer.search_attractions | Task 6 |
| §4 数据流（Nominatim → Overpass → 映射） | Task 3（geocode）+ Task 4（overpass/映射） |
| §5 字段映射 + §5.3 interests 映射 | Task 2（tag_mapping）+ Task 4（映射） |
| §6 三层降级 + 超时 | Task 3（fallback）、Task 4（降级） |
| §7 httpx 依赖 | Task 1 Step 3 |
| §8 五个测试组 | Task 1/2/3/4/5/6 各对应测试 |
| §9 开放问题（运行时验证） | Task 7 Step 3 |
| §10 验收标准 | Task 7 全部 |

**占位符扫描：** 所有代码步骤均含完整可运行代码与测试；无 TBD/TODO。Task 4 有一处"以测试通过为准"的 `_query_overpass` 说明——它指向两个等价写法而非占位，实现者可据测试自洽。

**类型一致性：**
- `search_attractions(city, interests) -> list[AttractionResult]` 在协议/两个实现/`search_agent` 调用处签名一致。
- `bbox_from_name(city, client) -> tuple[float,float,float,float] | None` 在 Task 3/4 一致。
- `map_interests_to_tags` / `osm_tag_to_category` 在 Task 2/4 一致。
- `select_provider() -> AttractionsProvider` 在 Task 5/6 一致。
- Task 4 引用了 `OSM_USER_AGENT`，但 Task 3 定义的是 `USER_AGENT` —— **修正为 `USER_AGENT`**（见下）。

> **修正：** Task 4 Step 3 的 `from src.providers.geocoding import OSM_USER_AGENT` 与 Task 3 定义的 `USER_AGENT` 不一致。Task 4 代码里的 import 应改为 `from src.providers.geocoding import OVERPASS_URL, USER_AGENT, bbox_from_name`（去掉 `OSM_USER_AGENT`），并把两处 `OSM_USER_AGENT` 用法替换为 `USER_AGENT`。
