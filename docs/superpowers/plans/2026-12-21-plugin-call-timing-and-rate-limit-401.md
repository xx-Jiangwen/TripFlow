# 插件调用分段计时 + 401 限流误判修复（2026-12-21）

> For: Codex. Author: Claude (plan). Date: 2026-12-21

基线：`main@aad0864`。分支 `xx-Jiangwen/feat-chat-polish-5`（worktree `trout`），在 aad0864 之上继续。

## 背景

用户问路线比价为什么跑了 137 秒。Claude 读了主检出 `logs/backend.log`（22:42:40–22:44:57 那次）：

- 18 个 `check_flight`：3 个约 2 秒，其余 13–17 秒，合计 233.8 秒。9 个 `check_hotel`：每个约 3.5 秒，合计 31.4 秒。没有重试。
- 并发几乎全程是 2（121.5 秒），墙钟 133.5 秒。瓶颈是机票单次调用慢，加上同插件 2 路并发。
- 最后 2 个酒店调用：上游返回 `HTTP 401`，响应体 `{"detail":"该密钥请求过于频繁，请稍后再试"}`。现有分类只在 403 时才看响应体里的限流特征，401 一律当鉴权失败，于是被误判成「授权已失效」并熔断。

用户选择「先查清再定」：本轮只做两件事——修 401 限流误判、给远程调用加分段计时（握手 / 工具调用）。不改并发、间隔、重试、缓存。提速方案（复用连接、减调用、调并发）等拿到分段计时后再定。

## 1. 401/403 带限流特征归为限流，不归鉴权（runtime.py、outcome.py）

- 把 `_RATE_LIMIT_RESPONSE_MARKERS` / `_is_rate_limit_response` 挪到 `outcome.py`，作为共享的 `is_rate_limit_error(text)`，`runtime.py` 继续用它。标记里确认有「频繁」（覆盖「请求过于频繁」）。
- 传输层异常路径（`RemoteHTTPError`）：`limited = status_code == 429 or (status_code in (401, 403) and is_rate_limit_error(excerpt))`。命中就走现有的 `rate_limited` 分支（`ToolStatus.ERROR`、`code="rate_limited"`、文案「请求太频繁，请稍后重试」），不再进 `NEEDS_AUTH`。
- 工具结果错误路径（`raw.is_error` 且 `detail` 命中限流特征）：同样返回 `rate_limited`，判断放在 `is_quota_error` / `is_auth_error` 之前。
- 401 且响应体没有限流特征：仍是 `NEEDS_AUTH`，文案不变。
- 路线比价不用改：限流已经按「暂停 10 秒、单查询最多重试 2 次、不熔断」处理。

**测试**（`tests/test_ctrip_resilience.py` 或相邻文件）

- 401 + `{"detail":"该密钥请求过于频繁，请稍后再试"}` → `rate_limited`。
- 401 + 普通鉴权响应体 → `needs_auth`。
- 403 + 限流特征 → `rate_limited`；429 → `rate_limited`。
- 工具结果错误文本含限流特征 → `rate_limited`。
- 现有鉴权、额度用例保持通过。

## 2. 远程调用分段计时（runtime.py）

`_remote_session_call` 分两段计时（`time.monotonic()`）：

- handshake：`validate_remote_url` + 建 HTTP client + `streamable_http_client` + `ClientSession` + `session.initialize()`。
- call：`session.call_tool(...)`（`__tools__` 时是 `list_tools()`）。

每次尝试结束（成功或抛异常）打一条 INFO：

`[plugins] <tool> remote timing: handshake=<ms> call=<ms> total=<ms>`

失败时追加 `stage=handshake|call`，有 `RemoteHTTPError` 时再加 `status=<code>`。握手阶段失败时 `call` 记 0。计时行里不要出现凭据、URL 里的密钥参数或响应体全文（响应摘要仍由现有 warning 日志负责）。

已有日志可对照，不要改这两条：`[plugins] <tool> attempt 1/3 completed in 3.538s`（`_remote_with_attempts`）和 `[plugins] <tool> OK 3556ms`（host 层）。

`_direct_rpc_once` 暂不加。

**测试**：用假的 session / transport（或 monkeypatch `streamable_http_client`）断言成功时打出一行含 `handshake=` 和 `call=` 的计时日志，握手失败时 `stage=handshake`；断言日志里不含凭据值。

## 不做的事

- 不改并发、间隔、重试、缓存、路线比价的查询数量；不改前端和卡片数据结构。
- 不动 `config/models.yaml`；不新增依赖；不碰 8000 / 5173；不连真实天翼接口。

## 测试与检查

- 后端：`/Users/xiaoxin/Developer/TripFlow/.venv/bin/python -m pytest tests/test_ctrip_resilience.py tests/test_agent_host.py tests/test_route_delegate.py tests/test_plugin_defaults.py`，输出写到文件。需要时把 `TRIPFLOW_XHS_DIR` 指向主检出的 `data/xhs_travel_dataset`。
- 前端不动，跳过。

## 约束

- 只在本 worktree 改；不提交、不推送；不动主检出 `/Users/xiaoxin/Developer/TripFlow` 和其他 worktree。

## 交付

回报：改了哪些文件、测试结果（数字）、哪些没验。
