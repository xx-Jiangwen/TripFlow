# 用户自定义远程插件：远端改了以后怎么保鲜

> Author: Claude (plan). Date: 2026-12-21. 状态：自动保鲜方案已由用户决定不做（2026-12-21），改为手动更新时整体替换契约，见 [2026-12-21-plugin-contract-resync.md](./2026-12-21-plugin-contract-resync.md)。
> 2026-12-21 修订：按用户要求，实时触发改用 MCP 的订阅通知（`list_changed`），参考 `20-技术笔记/Agent/MCP工具列表变更的实时感知.md`。

用户的问题：自定义远程插件用的是缓存下来的工具清单，远端改了怎么办。

## 现状（读代码核对过的事实）

1. 用户插件包落在 `data/plugins/users/<用户>/<插件>/`。`ai.TripFlow/plugin.json` 的 `tools` 是「测试连接」那一刻记下的工具名（`src/plugin_host/user_plugins.py::record_tool_contract`）。它只做 `setdefault` 追加：远端删掉的工具不会删，新加的工具要再点一次测试才会加，而且**不保存 inputSchema**。
2. 注册表加载时对远程 server 不做 `tools/list`，用 `_FallbackTool` 兜底（`src/plugin_host/registry.py`）。没有声明 schema 的工具，模型看到的是一个通用的 `query: string` 参数，描述就是工具名。
3. 每个用户的注册表缓存在进程里（`_user_registries`），只在创建、编辑、删除、测试连接时 `refresh=True` 重建。
4. 调用时每次新建会话（`_remote_session_call`），没有常驻会话，所以收不到 MCP 的 `notifications/tools/list_changed`。

## 远端改动分三种，后果不同

| 远端改动 | 现在会发生什么 |
|---|---|
| 新增工具 | TripFlow 永远看不到，除非用户再去点一次测试连接 |
| 删除或改名工具 | 调用失败，变成普通 `ERROR`，模型可能反复重试或放弃 |
| 必填参数变化 | 宿主按旧 schema（常常是通用 `query`）校验放行，远端拒绝 |

## 总体思路

工具定义的唯一真相在远端 Server，宿主手里只是一份抄来的缓存。让缓存跟上远端，两条路：**订阅通知降延迟，轮询和重连重拉保最终一致**。生产做法是两者叠加，不是二选一。

通知只是门铃：它只说「变了」，不带 schema。收到后必须重新 `tools/list` 全量拉取，缓存以那次返回为准。

## 方案

### A. 契约存真

每次成功的 `tools/list` 都保存完整契约：工具名、description、经 `sanitize_tool_schema` 处理过的 inputSchema，以及 `synced_at` 和内容 hash。`record_tool_contract` 改成以远端为准：远端已不存在的工具从契约里删掉。契约变了，包版本号加一。

### B. 订阅通知做实时触发

1. **Watcher**：每个（用户，已启用的远程插件）一条常驻的 streamable-HTTP 会话。懒创建：用户第一次用到该插件或打开插件面板时才建，**不在进程启动时建**，保住「启动不依赖第三方端点」。空闲 10 分钟关闭；上限等于该用户已启用的远程插件数。
2. **能力判断**：`initialize()` 之后读 Server 的 `capabilities.tools.listChanged`。没声明就不订阅，只走 C 的兜底。订阅是双向 opt-in：Server 声明 + Client 订阅，缺一边都不发。
3. **两种协议都接**（本项目的 mcp 2.3.0 SDK 两种都支持）：
   - 2026-07-28：用 `mcp.client.subscriptions.listen(session, tools_list_changed=True)` 开订阅流，迭代事件，收到 `ToolsListChanged` 就刷新。
   - 更早的版本：通知经 `ClientSession(..., message_handler=...)` 送达，处理器认 `ToolListChangedNotification`；传输层异常也会进这个处理器。
4. **收到信号后**：在同一条会话上重新 `tools/list`，和已存契约做 diff，写入新契约（A），并把该用户的注册表标成 dirty。
5. **断线**：通知是 best-effort，重连期间可能丢，而且规范没有重放。订阅流异常结束（SDK 抛 `SubscriptionLost`）或连接断开时，按 1s、2s、4s… 上限 30s 退避重新订阅，并且**每次重连都重拉一次 `tools/list`**。
6. 一条会话只开一个订阅，不会串线；如果以后开多个，用 `Subscription.subscription_id` 关联。
7. Watcher 任何失败都只记日志（每次状态变化一条），绝不阻塞对话。

### C. 轮询与重连兜底

订阅只降延迟，不保证一致，所以兜底必须留着：

- **TTL 重拉**：注册表记住 `synced_at`；一轮开始时如果已超过 TTL（默认 30 分钟，可配），本轮仍用旧契约，同时后台拉一次。刷新失败保留旧契约并标 stale。
- **打开插件面板**时强制刷新一次。
- **调用失败触发**：调用返回「工具不存在」或「参数非法」（JSON-RPC `-32601` / `-32602`）时，标 stale 并立刻刷新。幂等工具刷新后允许重试一次；非幂等工具不自动重试，只提示用户。

### D. 生效时机：下一轮

注册表里的工具定义是每轮开始时注入模型上下文的，宿主也按它校验参数。所以：

- 通知到达时只更新已存契约并标 dirty，**不换注册表**。
- dirty 的注册表在**该用户下一轮开始时**重建（`get_registry_for_user(user_id, refresh=True)`）。
- 正在执行的调用仍按发起时的 schema 走；模型从下一轮开始看到新工具定义。

### E. 顺序稳定

工具顺序以 `tools/list` 的返回为准，刷新时不要重排。工具定义会进 prompt，顺序乱跳会打碎 prompt cache。

### F. 让漂移看得见

插件卡片显示上次同步时间；检测到差异时显示「远端已更新：新增 N、移除 M、变更 K」和一个「立即同步」按钮（复用 `/custom/{id}/test`）。

### G. 安全边界

- 远端返回的 schema 和 description 是不可信输入：长度上限，JSON Schema 只保留白名单字段，description 进模型上下文前标明是插件说明。现在只有工具结果被标成不可信数据，工具描述和技能正文没有这道边界，顺带补上。
- `tools/list` 用该用户自己的凭证调用：规范允许 Server 按调用方 scope 裁剪工具，所以同一插件对不同用户的工具集可以不同，契约本来就是按用户存的。
- 刷新不改 mount 和鉴权配置。远端不可达时不删工具。

### H. 测试

用可注入的假 MCP server，不走真实网络：

- 声明 `listChanged`，改了工具列表后推 `notifications/tools/list_changed`：契约和下一轮注册表更新，全程没有轮询。
- 订阅中途断开：退避后重新订阅，并重拉一次。
- 没声明能力的 server：只走轮询。
- 轮中变更：本轮不变，下一轮才生效。
- 远端挂掉：旧契约仍可用；非幂等工具不自动重试。

## 范围

同一套机制也适用于内置的远程插件（`tianyi-travel`、`ctrip-wendao`），它们的契约同样来自 manifest 而不是 `tools/list`。先在用户自定义插件上落地，内置远程插件随后接入。

## 不做的事

- 不做通知重放（规范没有）。
- 不让通知带 schema。
- 不把通知当一致性保证。
- 不给进程内插件建 watcher。

## 需要用户定的四件事

1. 兜底 TTL 取 30 分钟是否合适。有通知之后它只是最终一致兜底，可以比纯轮询时更长。
2. 调用失败后，幂等工具要不要自动重试一次。重试省事，但上游可能已经变过一次行为。
3. 远端契约变更是否自动落盘（下一轮生效），还是落盘要用户点确认。
4. Watcher 空闲 10 分钟关闭、上限等于已启用的远程插件数，是否合适。

## 建议

做 A + B + C + D + E + F + G，按 A → H 的假 server 夹具 → B → C → D → E → F → G 的顺序，每步单独可验收。
