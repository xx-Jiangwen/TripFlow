# flight-hotel-mock

演示用机酒插件（WorkBuddy A 类包格式）。数据来自 `server/data/*.json`，**不是真实报价**。

- 运行前提：本机 Python 3.10+ 且已安装 `mcp` 包（`pip install mcp`）。
- 独立运行：`python3 ./server/server.py`（stdio MCP）。
- TripFlow 宿主通过 `ai.TripFlow/plugin.json` 的 `inProcess` 以内存传输加载，`dataClass: demo` 使宿主在卡片与模型摘要中强制标注「演示数据」。
