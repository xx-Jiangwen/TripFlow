# 远程插件契约：手动更新时以远端为准整体替换

> For: Codex. Author: Claude (plan). Date: 2026-12-21.

## 背景与决定

2026-12-21 用户决定：远程插件的自动保鲜（订阅 `list_changed` 通知、TTL 轮询、调用失败触发刷新）**不做**。插件需要更新时，由用户在插件面板手动触发，后台在更新成功后刷新插件的全部信息。

现在的远程插件是用户填 URL 的远程 MCP，没有版本号。面板里唯一的手动刷新动作是「测试连接」（`POST /api/plugins/custom/{id}/test`）。问题是这个动作今天并没有"刷新全部信息"：

- `src/plugin_host/user_plugins.py::record_tool_contract` 只做 `setdefault` 追加工具名。远端删掉的工具不会从契约里删掉。
- 契约不保存 description 和 inputSchema。注册表对远程 server 用 `_FallbackTool` 兜底（`src/plugin_host/registry.py`），没有声明 schema 的工具，模型看到的是一个通用的 `query: string` 参数，描述就是工具名。

所以手动更新之后，模型看到的仍然是旧的工具集和假参数。本方案只补这一小块。

## 改法

### 1. `record_tool_contract` 改成整体替换

`src/plugin_host/user_plugins.py`：

- 签名从 `(user_id, name, tool_names: list[str])` 改成 `(user_id, name, tools: list[dict])`，每项是 `{"name": str, "description": str | None, "input_schema": dict | None}`。
- 以远端为准重建 `tools`：远端已不存在的工具删掉；仍存在的工具保留它原来的 TripFlow 设置（`renderer`、`summary`、`confirm`、`displayName`、`idempotent`、`cache`）；新工具用现有默认值。
- 每个工具写入 `inputSchema`（远端有且合法时）和 `description`（远端有且合法时），没有就移除这两个键。
- 合法性由这一步自己判断，不合法的远端字段丢掉而不是让整个同步失败：
  - `input_schema` 必须是 dict；`type` 缺省或等于 `"object"`；`properties` 缺省或是 dict；`required` 缺省或是字符串数组；序列化后不超过 64 KB。不满足就整个丢掉，该工具退回通用 `query` 兜底。
  - `description` 必须是字符串，去掉控制字符，截到 1024 字。
- 写完照旧 `load_manifest(package.root, builtin=False)`。

### 2. manifest 允许工具条目带 `description`

`src/plugin_host/manifest.py`：

- `_TOOL_KEYS` 加 `description`。
- `ToolSpec` 加 `description: str = ""`，解析时取 `spec.get("description")`，不是字符串就报错。

### 3. 注册表用契约里的 description

`src/plugin_host/registry.py`：`_FallbackTool` 增加 `description` 参数；远程 server 的兜底工具传 `manifest.tool_spec(name).description`。这样 `ToolEntry.description` 是远端描述，不再是工具名。

### 4. 测试连接接口传完整信息

`src/plugin_host/router.py::test_custom_plugin`：把已经拿到的 `tools`（含 `name`、`description`、已 `sanitize_tool_schema` 的 `input_schema`）整体传给 `record_tool_contract`，不再只传名字。

## 不做的事

- 不做订阅通知、轮询、调用失败触发刷新。
- 不做插件市场，不加「有更新」提示（填 URL 的远程插件没有版本号）。
- 不加同步时间戳（`ai.TripFlow/plugin.json` 的顶层键由 manifest 校验，加工具键以外的新字段会牵动校验器）。
- 不改前端。

## 测试

新增或并入 `tests/test_step3b_user_plugins.py`：

1. 替换：契约原有 `{a, b}`，远端现在返回 `{b, c}`，断言契约变成 `{b, c}`，`a` 没了。
2. 保留：`b` 之前设过 `renderer`，替换后还在。
3. 注册表：`host.tools_for(mount)` 里该插件工具的 `input_schema` 等于远端 schema（经 sanitize），`description` 等于远端描述。
4. 端到端：远端 schema 声明了必填字段 `city`，`host.call` 不带 `city` 时得到 `need_input`（这是本次会话第 2 部分的行为，正好串起来）。
5. 脏数据：远端 schema 是 `{"type": "string"}`、`required` 不是字符串数组、超过 64 KB、description 超长或带控制字符，同步都成功，对应字段被丢掉或截断。
6. 现有用户插件测试全部仍然通过（`tests/test_step3b_user_plugins.py`、`tests/test_plugin_defaults.py`、`tests/test_agent_host.py` 里涉及远程插件的部分）。

## 约束

- 只在当前 worktree `/Users/xiaoxin/orca/workspaces/TripFlow/trout` 工作，分支 `xx-Jiangwen/feat-chat-polish-4`，起点 `7025345`。不要碰主检出和其他 worktree，不要用裸 `git stash`。
- 不提交、不暂存、不推送。
- ES（localhost:9200）和 MySQL（localhost:3306）现在都开着，可以直接跑全量：`/Users/xiaoxin/Developer/TripFlow/.venv/bin/python -m pytest -q`。不要启动、停止或重启这些服务。
- 当前的基线是 `39 failed, 1248 passed, 63 skipped`；那 39 条是 worktree 缺小红书数据集导致的既有失败，不要去动。目标是失败集合不变、通过数增加。

## 文档

把 `docs/superpowers/plans/2026-12-21-remote-plugin-drift.md` 的状态行改成：自动保鲜方案已由用户决定不做（2026-12-21），改为手动更新时整体替换契约，见本文件。正文保留作背景，不要删。

## 交付

代码留在工作区，不提交。按测试清单报告结果，并给出全量测试的末行。
