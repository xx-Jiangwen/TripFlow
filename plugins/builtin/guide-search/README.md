# guide-search

攻略搜索插件（WorkBuddy A 类包格式），把只读的小红书攻略采集快照提供给
TripFlow 的 `main` 与 `research` Agent。工具 `search_guides(city, topic?, top_k?)`
按城市和主题返回带作者、互动数据与原文链接的笔记摘要。

快照目录优先读取 `TRIPFLOW_XHS_DIR`，其次读取
`config/config.yaml` 的 `knowledge.xhs_dir`。服务端代码依赖本仓库；独立运行需在
仓库根目录执行 `python3 ./plugins/builtin/guide-search/server/server.py`。
