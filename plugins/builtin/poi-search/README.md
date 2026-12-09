# poi-search

景点 POI 搜索插件（WorkBuddy A 类包格式），包装 TripFlow 的 `src/providers/osm_provider.py`
（Nominatim + Overpass，失败降级到 `data/mock/attractions.json` 并标记 `fallback`）。

已知限制：服务端代码依赖本仓库，独立运行需在仓库根目录、以仓库虚拟环境执行
`python3 ./plugins/builtin/poi-search/server/server.py`（设计稿 §10）。
