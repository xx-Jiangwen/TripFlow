# OSM/Overpass 海外景点真实数据源设计

> 版本：v1.0 ｜ 日期：2026-10-25 ｜ 状态：Approved
> 对应需求：TripFlow Phase 4「接真实 API」的第一阶段（海外免费源）
> 关联文档：`docs/迁移建议-自TripStar与TREK.md`（A1 项）

---

## 1. 背景与目标

TripFlow 的 `search_attractions` 目前由 `MockMCPServer` 返回写死的假景点（`data/mock/attractions.json`）。本设计把它替换为 **OSM/Overpass 真实 POI 数据**，海外城市（东京/大阪/京都…）走免费无 Key 接口，国内城市走高德留作第二阶段。

**范围（方案 A，本期最小闭环）**：
- 只替换 `search_attractions` → OSM/Overpass 真实数据。
- 航班/酒店（`search_flights` / `search_hotels`）**继续 Mock**，不在本期范围。
- 国内外双源路由**不做**——本期固定海外 OSM，国内高德留接口扩展位。

**成功标准**：用户输入"东京玩3天"，行程里出现的是**真实存在**的东京景点（含真实经纬度，可直接上地图），而非预设假数据；OSM 不可用时优雅降级 Mock，不拖垮整条规划链。

---

## 2. 现状与调用链（已核实）

```
orchestrator.py:74  mcp = MockMCPServer()
orchestrator.py:75  results = await search_agent(llm, mcp, state.parsed)
search_agent.py:29   attractions = [a.model_dump() for a in mcp.search_attractions(parsed.dest, parsed.interests)]
models.py:113       AttractionResult = name / rating / duration_min / category / lat / lng
```

- `search_agent` 是"简化实现"：**不经 LLM 决策**，直接同步调用三个工具后 `model_dump()`（`search_agent.py:25` 注释）。
- 注入点唯一：`orchestrator.py:74`。
- `pyproject.toml` **无 HTTP client**（需新增 `httpx`）。
- 现有测试 `tests/test_search_agent.py:19` 直接 `search_agent(llm, mcp, parsed)` 三参调用，且被 LLM key 门控跳过。

---

## 3. 组件设计

### 3.1 文件结构

```
src/providers/
├── __init__.py
├── attractions.py        # AttractionsProvider 协议 + Mock + OSM 实现 + 工厂
└── geocoding.py          # 城市 → bbox（Nominatim + 常用城市 fallback 表）
```

### 3.2 接口

```python
class AttractionsProvider(Protocol):
    async def search_attractions(self, city: str, interests: list[str] | None = None) -> list[AttractionResult]: ...

class MockAttractionsProvider(AttractionsProvider):
    """复用现有 data/mock/attractions.json 逻辑，抽离为独立类；async 以对齐协议"""

class OsmOverpassProvider(AttractionsProvider):
    """OSM/Overpass 真实数据源。构造注入 geocoder + httpx.AsyncClient，便于测试"""
```

**关键决策**：
- 接口统一 **async**（真实 OSM 走网络，必须 async 避免阻塞事件循环）。
- `MockAttractionsProvider` 从 `MockMCPServer` 中**抽出景点逻辑**独立成类；`MockMCPServer` 保留航班/酒店。
- `search_agent` 新增 `attractions_provider: AttractionsProvider = MockAttractionsProvider()` **带默认值** → 现有三参测试不改也通过。
- 工厂 `select_provider()`：本期固定返回 `OsmOverpassProvider`（失败内部降级 Mock）；国内高德阶段在此扩展路由。

### 3.3 调用点改动

```
orchestrator.py:74-75  改为：
  mcp = MockMCPServer()
  provider = select_provider()          # 本期 = OsmOverpassProvider()
  results = await search_agent(llm, mcp, provider, state.parsed)
```

`search_agent.py:29` 改为 `mcp` 取航班/酒店、`attractions_provider.search_attractions(...)` 取景点。

`MockMCPServer.search_attractions` **移除**（保留 search_flights/search_hotels），避免"同一逻辑两条实现路径"——景点数据统一走 `AttractionsProvider`。

---

## 4. 数据流

```
用户 query → Orchestrator parse → search_node
  → search_agent(llm, mcp, attractions_provider, parsed)
      ├─ flights / hotels  仍走 mcp (MockMCPServer)            [本期不变]
      └─ attractions 走 attractions_provider.search_attractions(dest, interests)
          ├─ ① Nominatim geocode(dest)  → bbox     [城市文本 → 坐标范围]
          ├─ ② Overpass query(bbox, interests) → raw POI
          ├─ ③ 映射 → AttractionResult(name/rating/category/duration_min/lat/lng)
          └─ 失败 → 降级 MockAttractionsProvider
  → 返回 {"flights": [...], "hotels": [...], "attractions": [...]}
```

- **① Nominatim**：`GET https://nominatim.openstreetmap.org/search?q={city}&format=json&limit=1`，取 `boundingbox`（south/north/west/east）。需携带 `User-Agent`（OSM 使用条款要求）。失败/无结果 → 常用海外城市 fallback 表（东京/大阪/京都…）。
- **② Overpass**：`POST https://overpass-api.de/api/interpreter`，表单 `data=`。tag 子句**由 §5.3 的 interests 映射构建**（而非写死 tourism）；无 interests 时用默认 `tourism=attraction`。示例（`interests=["美食"]`）：
  ```
  [out:json];node["amenity"~"restaurant|cafe|bar"](south,west,north,east);out center 20;
  ```
  > **bbox 顺序**：Overpass QL 的 bbox 过滤器顺序是 `(south, west, north, east)`，与 Nominatim `boundingbox` 字段的 `(south, north, west, east)` 不同；`_build_query` 在拼查询时做此转换（见 `osm_provider.py::_build_query`）。
  说明：`leisure=park`、`leisure=garden` 等通常是 **way** 而非 node，v1 采用 `out center` 亦可取到中心坐标，但公园类可能召回不全——属已知取舍。
- **③ 映射**：见 §5。
- **截断**：单次最多 20 个，避免塞爆行程规划 prompt。

---

## 5. 字段映射（诚实区）

OSM/Overpass **不提供 rating 与 duration_min**（TREK 分析已确认）。两字段用缺省经验值，**不伪造**：

| 输出字段 | 来源 | 处理 |
|---|---|---|
| `name` | OSM `name` tag | 直接取；无 name 的 POI 丢弃 |
| `lat` / `lng` | Overpass `lat` / `lon` | 直接取 |
| `category` | OSM tag → 中文类目 | `tourism=museum→"历史"`、`tourism=viewpoint→"观景"`、`amenity=restaurant→"美食"`、其余 `"景点"` |
| `rating` | **OSM 没有** | 缺省 `4.0`（标注"估算"） |
| `duration_min` | **OSM 没有** | 按 category 经验值：历史 90 / 观景 60 / 美食 60 / 默认 60 |

### 5.3 interests → OSM tag 映射

| TripFlow interests（中文） | OSM 查询条件 |
|---|---|
| 美食 / 吃 | `amenity=restaurant`, `amenity=cafe`, `amenity=bar` |
| 历史 / 文化 | `tourism=museum`, `historic=*` |
| 观景 / 风景 | `tourism=viewpoint` |
| 购物 | `shop=*`（可后续加） |
| 自然 / 公园 | `leisure=park`, `leisure=garden` |
| （默认） | `tourism=attraction` |

**可解释性**：行程项 `source` 标注 `osm:估算`（rating/duration 为经验值），满足 PRD §16.1「禁止幻觉」。

---

## 6. 错误处理与降级（三层兜底）

1. **Nominatim 失败**（网络/无结果）→ 常用海外城市坐标 fallback 表命中，跳过 geocode。
2. **Overpass 失败/超时**（429 限流、超时）→ 降级 `MockAttractionsProvider`。
3. **最终空列表** → 返回空数组（`search_agent` 已按"工具无数据返回空"契约处理，不报错）。

**超时**：geocode 5s、overpass 10s（可配置）；整体包一层 `asyncio.timeout` 兜底，避免拖死整条规划链（对齐 TripFlow ≤180s 首行程指标）。

---

## 7. 依赖

新增 `httpx`（async 原生，与 FastAPI/LangGraph 异步模型一致）。`pyproject.toml dependencies` 追加。

---

## 8. 测试（全部离线、无 LLM key、无网络）

| 文件 | 断言 |
|---|---|
| `tests/test_osm_provider_maps_overpass_response.py` | 用 httpx `MockTransport` 伪造 Overpass 返回，断言 tag → `AttractionResult` 映射正确（name/lat/lng/category，rating/duration 缺省值） |
| `tests/test_osm_provider_fallback.py` | MockTransport 抛 429/超时 → 断言降级到 `MockAttractionsProvider` |
| `tests/test_geocoding_fallback.py` | Nominatim 失败 → 常用城市表兜底命中（东京 → bbox） |
| `tests/test_provider_protocol.py` | 两个实现都满足 `AttractionsProvider` 协议（结构子类型检查） |
| `tests/test_search_agent.py` 新增轻量用例 | 传 `MockAttractionsProvider()`，断言三分类结构正确（把现有用例的 LLM 依赖解耦） |

现有 `test_search_agent_returns_all_categories` **不改签名也通过**（新参数带默认值）。

---

## 9. 开放问题

- **运行时验证受阻（本环境）**：实施环境外网受限，未能实际调通 Overpass/Nominatim。需在真实环境执行 §10.2 的冒烟命令确认真实 POI 召回。
- **预存测试损坏（与本法案无关）**：`tests/test_orchestrator.py` 因 `ModuleNotFoundError: No module named 'src.progress'` 在收集期失败——`src/progress.py` 从未被 track 进仓库（只在主工作区以未提交文件存在）。**修复方式**：将 `src/progress.py` 纳入版本控制（提交到其所属分支）即可恢复全量 `pytest tests/`。当前实施以 `--ignore=tests/test_orchestrator.py` 跑通其余 103 项。
- Overpass 公共实例限流策略（具体配额）待真实环境确认。

---

## 10. 验收标准

1. `pytest tests/ -v --ignore=tests/test_orchestrator.py` 全绿（86 passed / 17 skipped，含新增 provider/geocoding/tag_mapping/osm 测试 + search_agent 轻量用例）。注：`test_orchestrator.py` 因预存 `src.progress` 缺失在收集期失败（见 §9），修复后全量应全绿。
2. 真实环境跑 `search_agent` 于 `dest="东京"`：返回的 `attractions` 均为真实 OSM POI，`lat/lng` 落在东京范围内，`category` 非空。
3. 断网/Overpass 不可用时：仍能返回结果（降级 Mock），不抛错、不拖慢。
4. 航班/酒店结果与改造前一致（仍走 Mock）。

---

## 11. 下一步

- 写完 spec → 用户审阅 → `writing-plans` 生成实施计划 → 实施。
- 国内高德阶段（Phase 2）：新增 `AmapAttractionsProvider` 实现类 + `select_provider()` 加城市路由，编排层零改动。
