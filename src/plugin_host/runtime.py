"""Tool execution (design §5.2).

``PluginHost.call`` runs the host-side checks in code, in this order, before
any byte reaches a plugin:

1. name not in the calling agent's mount set      -> DENIED
2. plugin disabled                                -> SKIPPED
3. token auth required (no AuthStore in step 1)   -> NEEDS_AUTH
4. ``confirm: true`` tool (gate arrives in step 2) -> DENIED
5. arguments fail the tool's inputSchema          -> ERROR(bad_arguments)
6. call exceeds the server's ``timeoutS``         -> TIMEOUT
7. MCP ``isError`` / transport failure            -> ERROR
8. otherwise normalised to OK / EMPTY

In-process servers are reached over the official SDK's in-memory transport,
so built-in plugins exercise the same MCP protocol path as external ones.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from .outcome import ToolOutcome, ToolStatus, failure, normalize
from .registry import PluginRegistry, ToolEntry
from .security import RemoteURLRejected, secure_http_client, validate_remote_url
from .settings import plugin_settings

logger = logging.getLogger("tripflow")

# (server_obj, tool, args) -> CallToolResult. Injected by tests; default is MCP in-memory.
CallFn = Callable[[Any, str, dict], Awaitable[Any]]
REMOTE_IDLE_S = 600.0


@dataclass(frozen=True)
class RemoteServer:
    url: str
    headers: dict[str, str] = dataclasses.field(default_factory=dict)


@dataclass
class _Worker:
    task: asyncio.Task
    ready: asyncio.Future
    requests: asyncio.Queue
    last_used: float
    response_statuses: list[int]
    expiry_task: asyncio.Task | None = None


class RemoteHTTPError(Exception):
    def __init__(self, status_code: int):
        self.status_code = status_code
        super().__init__(f"remote HTTP {status_code}")


def new_artifact_id() -> str:
    return "a_" + uuid.uuid4().hex[:16]


async def call_in_memory(server_obj: Any, tool: str, args: dict) -> Any:
    from mcp import ClientSession
    from mcp.client._memory import InMemoryTransport

    async with InMemoryTransport(server_obj) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await session.call_tool(tool, args)


class RemoteSessionPool:
    """One MCP HTTP session per (user/plugin/version), closed after ten idle minutes."""

    def __init__(self, idle_s: float = REMOTE_IDLE_S):
        self.idle_s = idle_s
        self._workers: dict[tuple[str, str], _Worker] = {}
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._pool_lock = asyncio.Lock()

    async def _session_task(self, server: RemoteServer, worker_ready: asyncio.Future,
                            requests: asyncio.Queue, response_statuses: list[int]) -> None:
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        try:
            async with contextlib.AsyncExitStack() as stack:
                async def record_status(response) -> None:
                    response_statuses.append(response.status_code)

                client = await stack.enter_async_context(secure_http_client(
                    headers=server.headers,
                    max_redirects=plugin_settings().max_redirects,
                ))
                client.event_hooks["response"].append(record_status)
                streams = await stack.enter_async_context(
                    streamable_http_client(server.url, http_client=client)
                )
                session = await stack.enter_async_context(ClientSession(streams[0], streams[1]))
                await session.initialize()
                if not worker_ready.done():
                    worker_ready.set_result(session)
                while True:
                    request = await requests.get()
                    if request is None:
                        return
                    tool, args, future = request
                    if future.cancelled():
                        continue
                    try:
                        if tool == "__tools__":
                            result = await session.list_tools()
                        else:
                            result = await session.call_tool(tool, args)
                        if not future.done():
                            future.set_result(result)
                    except Exception as exc:  # noqa: BLE001
                        if not future.done():
                            status = response_statuses[-1] if response_statuses else None
                            future.set_exception(
                                RemoteHTTPError(status) if status is not None and status >= 400 else exc
                            )
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # noqa: BLE001
            if not worker_ready.done():
                status = response_statuses[-1] if response_statuses else None
                worker_ready.set_exception(
                    RemoteHTTPError(status) if status is not None and status >= 400 else exc
                )
            else:
                logger.warning("[plugins] remote session ended: %s", type(exc).__name__)

    async def _worker(self, key: tuple[str, str], server: RemoteServer) -> _Worker:
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            worker = self._workers.get(key)
            if worker is None or worker.task.done():
                ready: asyncio.Future = asyncio.get_running_loop().create_future()
                requests: asyncio.Queue = asyncio.Queue()
                statuses: list[int] = []
                task = asyncio.create_task(self._session_task(server, ready, requests, statuses))
                worker = _Worker(task=task, ready=ready, requests=requests,
                                 last_used=time.monotonic(), response_statuses=statuses)
                self._workers[key] = worker
        await worker.ready
        worker.last_used = time.monotonic()
        return worker

    async def _request(self, key: tuple[str, str], server: RemoteServer, tool: str, args: dict) -> Any:
        # Validate before opening or reusing a session; PinnedHTTPTransport
        # repeats this for every HTTP request, including redirects.
        await validate_remote_url(server.url)
        await self.close_idle()
        worker = await self._worker(key, server)
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        await worker.requests.put((tool, args, future))
        worker.last_used = time.monotonic()
        try:
            return await future
        except BaseException:
            if worker.task.done():
                self._workers.pop(key, None)
            raise
        finally:
            if self._workers.get(key) is worker and not worker.task.done():
                self._schedule_expiry(key, worker)

    def _schedule_expiry(self, key: tuple[str, str], worker: _Worker) -> None:
        if worker.expiry_task is not None and not worker.expiry_task.done():
            worker.expiry_task.cancel()

        async def expire() -> None:
            await asyncio.sleep(self.idle_s)
            if (self._workers.get(key) is worker
                    and time.monotonic() - worker.last_used >= self.idle_s):
                await self.close(key)

        worker.expiry_task = asyncio.create_task(expire())

    async def list_tools(self, server: RemoteServer, key: tuple[str, str] = ("probe", "probe")) -> list[Any]:
        result = await self._request(key, server, "__tools__", {})
        return list(result.tools)

    async def call_tool(self, key: tuple[str, str], server: RemoteServer, tool: str, args: dict) -> Any:
        return await self._request(key, server, tool, args)

    async def close_idle(self) -> None:
        now = time.monotonic()
        expired = [key for key, worker in self._workers.items() if now - worker.last_used >= self.idle_s]
        for key in expired:
            await self.close(key)

    async def close(self, key: tuple[str, str]) -> None:
        worker = self._workers.pop(key, None)
        if worker is None:
            return
        if (worker.expiry_task is not None and not worker.expiry_task.done()
                and worker.expiry_task is not asyncio.current_task()):
            worker.expiry_task.cancel()
        if not worker.task.done():
            await worker.requests.put(None)
            with contextlib.suppress(Exception):
                await worker.task
        self._locks.pop(key, None)

    async def close_all(self) -> None:
        for key in list(self._workers):
            await self.close(key)


_remote_pool = RemoteSessionPool()


async def call_mcp_server(server_obj: Any, tool: str, args: dict, *,
                          session_key: tuple[str, str] | None = None) -> Any:
    if isinstance(server_obj, RemoteServer):
        key = session_key or ("anonymous", server_obj.url)
        return await _remote_pool.call_tool(key, server_obj, tool, args)
    return await call_in_memory(server_obj, tool, args)


async def list_remote_tools(url: str, *, headers: dict[str, str] | None = None) -> list[Any]:
    await validate_remote_url(url)
    key = (f"probe:{uuid.uuid4().hex}", url)
    try:
        return await _remote_pool.list_tools(RemoteServer(url, headers or {}), key=key)
    finally:
        await _remote_pool.close(key)


async def close_remote_sessions() -> None:
    await _remote_pool.close_all()


def _validate_args(schema: dict, args: Any) -> str | None:
    if not isinstance(args, dict):
        return "参数必须是 JSON 对象"
    try:
        import jsonschema
    except ImportError:  # pragma: no cover - declared dependency
        return None
    try:
        jsonschema.validate(args, schema or {"type": "object"})
    except jsonschema.ValidationError as exc:
        path = ".".join(str(p) for p in exc.absolute_path)
        return f"{path + ': ' if path else ''}{exc.message}"[:300]
    except jsonschema.SchemaError:
        return None  # a broken schema is the plugin's problem; let the server judge
    return None


class PluginHost:
    def __init__(self, registry: PluginRegistry, *, call_fn: CallFn | None = None,
                 auth_store: Any = None, workspace_saver: Any = None,
                 argument_filter: Callable[[str, Any], Awaitable[Any]] | None = None):
        self.registry = registry
        self.call_fn = call_fn or call_mcp_server
        self._default_call = call_fn is None
        self.auth_store = auth_store
        self.workspace_saver = workspace_saver
        self.argument_filter = argument_filter

    def tools_for(self, mount: str, user_id: str | None = None) -> list[ToolEntry]:
        return self.registry.tools_for(mount)

    async def tools_for_async(self, mount: str, user_id: str | None = None) -> list[ToolEntry]:
        tools = self.registry.tools_for(mount)
        if self.auth_store is None or not user_id:
            return tools
        out = []
        for entry in tools:
            if await self.auth_store.is_enabled(user_id, entry.plugin):
                out.append(entry)
        return out

    def entry(self, name: str) -> ToolEntry | None:
        return self.registry.entries.get(name)

    async def call(self, name: str, args: Any, *, mount: str,
                   artifact_id: str | None = None,
                   user_id: str | None = None,
                   conversation_id: str | None = None,
                   confirmed: bool = False) -> ToolOutcome:
        started = time.monotonic()

        def ms() -> int:
            return int((time.monotonic() - started) * 1000)

        entry = self.registry.entries.get(name)
        if entry is None or mount not in entry.mounts:
            return failure(ToolStatus.DENIED, f"工具 {name} 不在当前 Agent 的可用范围内", code="not_mounted")
        if entry.plugin in self.registry.disabled:
            return failure(ToolStatus.SKIPPED, f"插件 {entry.plugin} 未启用", code="disabled")
        if self.auth_store is not None and user_id and not await self.auth_store.is_enabled(user_id, entry.plugin):
            return failure(ToolStatus.SKIPPED, f"插件 {entry.plugin} 未启用", code="disabled")
        manifest = self.registry.manifests.get(entry.plugin)
        server = manifest.servers.get(entry.server) if manifest else None
        credentials: dict[str, str] | None = None
        if server is not None and server.auth_type == "token":
            if self.auth_store is None or not user_id:
                return failure(ToolStatus.NEEDS_AUTH, f"{entry.display_name} 需要先连接授权", code="needs_auth")
            try:
                credentials = await self.auth_store.get_credentials(user_id, entry.plugin)
            except Exception:  # noqa: BLE001 - never echo storage errors or secrets
                credentials = None
            required = [k for k, spec in (manifest.token_fields if manifest else {}).items()
                        if spec.get("required", False)]
            if not credentials or any(not credentials.get(key) for key in required):
                return failure(ToolStatus.NEEDS_AUTH, f"{entry.display_name} 需要先连接授权", code="needs_auth")
        outgoing_args = args
        if self.argument_filter is not None and user_id and isinstance(args, dict):
            try:
                outgoing_args = await self.argument_filter(user_id, args)
            except Exception:  # noqa: BLE001 - privacy failures fail closed
                logger.warning("[plugins] argument privacy filter failed")
                return failure(
                    ToolStatus.ERROR,
                    "个人偏好保护检查失败，本次未调用外部服务",
                    code="privacy_filter_error",
                    duration_ms=ms(),
                )
        if entry.spec.confirm and not confirmed:
            out = failure(
                ToolStatus.DENIED,
                f"{entry.display_name} 需要用户确认后才能执行",
                code="confirm_required",
            )
            out.extra["confirm_required"] = {
                "plugin": entry.plugin,
                "tool": entry.tool,
                "args": outgoing_args,
                "description": f"确认执行「{entry.display_name}」？",
            }
            return out
        call_args = dict(outgoing_args) if isinstance(outgoing_args, dict) else outgoing_args
        if server is not None and server.auth_type == "token" and isinstance(call_args, dict):
            # A stored credential is injected into the authorized header. The
            # optional per-call token is only a fallback and must never reach
            # transport debug logs when platform auth is already available.
            call_args.pop("token", None)
        problem = _validate_args(entry.input_schema, call_args)
        if problem:
            return failure(ToolStatus.ERROR, f"参数不合法：{problem}。请修正参数后再调用一次。",
                           code="bad_arguments", duration_ms=ms())
        server_obj = entry.server_obj
        headers: dict[str, str] = {}
        if isinstance(server_obj, RemoteServer) and credentials:
            bindings = (manifest.auth_headers.get(entry.server) if manifest else None) or {
                "Authorization": {"field": "API_KEY", "prefix": "Bearer "}
            }
            for header, binding in bindings.items():
                value = credentials.get(binding.get("field", ""))
                if value:
                    headers[header] = f"{binding.get('prefix', '')}{value}"
            server_obj = dataclasses.replace(server_obj, headers={**server_obj.headers, **headers})
        try:
            if (entry.plugin == "trip-workspace" and entry.tool == "save_itinerary"
                    and self.workspace_saver is not None):
                if not user_id or not conversation_id:
                    return failure(ToolStatus.ERROR, "保存行程缺少当前用户或会话上下文",
                                   code="missing_context", duration_ms=ms())
                saved = await self.workspace_saver(
                    user_id=user_id, conversation_id=conversation_id, args=call_args,
                )
                trip_id = saved.get("trip_id") if isinstance(saved, dict) else None
                title = saved.get("title") if isinstance(saved, dict) else None
                summary = f"行程已保存到旅行工作区{f'：{title}' if title else ''}"
                return ToolOutcome(ToolStatus.OK, f"[OK] {summary}" +
                                   (f" [trip:{trip_id}]" if trip_id else ""),
                                   duration_ms=ms(), extra={"summary": summary, "trip_id": trip_id})
            if self._default_call:
                version = manifest.version if manifest else "0"
                raw = await asyncio.wait_for(
                    call_mcp_server(server_obj, entry.tool, call_args,
                                    session_key=(f"{entry.plugin}:{version}", user_id or "anonymous")),
                    entry.timeout_s,
                )
            else:
                raw = await asyncio.wait_for(self.call_fn(server_obj, entry.tool, call_args), entry.timeout_s)
        except (asyncio.TimeoutError, TimeoutError):
            logger.info("[plugins] %s TIMEOUT after %.1fs", name, entry.timeout_s)
            return failure(ToolStatus.TIMEOUT,
                           f"{entry.display_name} 在 {entry.timeout_s:g} 秒内未返回，本次没有取得结果",
                           code="timeout", duration_ms=ms())
        except RemoteURLRejected as exc:
            logger.warning("[plugins] %s remote URL rejected: %s", name, str(exc))
            return failure(ToolStatus.ERROR, str(exc), code="ssrf_blocked", duration_ms=ms())
        except Exception as exc:  # noqa: BLE001 - transport failures become ERROR, not 500
            from .registry import _exception_status

            if _exception_status(exc) in (401, 403):
                return failure(ToolStatus.NEEDS_AUTH, f"{entry.display_name} 授权已失效，请重新连接",
                               code="needs_auth", duration_ms=ms())
            logger.warning("[plugins] %s transport error: %s", name, type(exc).__name__)
            return failure(ToolStatus.ERROR, f"{entry.display_name} 连接失败", code="transport_error",
                           duration_ms=ms())
        if getattr(raw, "is_error", False) or getattr(raw, "isError", False):
            detail = " ".join(getattr(c, "text", "") or "" for c in (getattr(raw, "content", None) or []))
            return failure(ToolStatus.ERROR, f"{entry.display_name} 执行失败：{detail.strip()[:300] or '未知错误'}",
                           code="tool_error", duration_ms=ms())
        settings = plugin_settings()
        try:
            encoded_size = len(json.dumps(
                raw.model_dump(mode="json") if hasattr(raw, "model_dump")
                else getattr(raw, "__dict__", {"repr": repr(raw)}),
                ensure_ascii=False,
                default=str,
            ).encode("utf-8"))
        except (TypeError, ValueError):
            encoded_size = 0
        if settings.max_result_bytes and encoded_size > settings.max_result_bytes:
            return failure(
                ToolStatus.ERROR,
                f"{entry.display_name} 返回的数据超过 {settings.max_result_bytes} 字节限制",
                code="result_too_large",
                duration_ms=ms(),
            )
        try:
            outcome = normalize(raw, plugin=entry.plugin, tool=entry.tool, display_name=entry.display_name,
                                spec=entry.spec, demo=entry.demo, artifact_id=artifact_id or new_artifact_id())
        except Exception as exc:  # noqa: BLE001
            logger.warning("[plugins] %s result normalisation failed: %s", name, type(exc).__name__)
            return failure(ToolStatus.ERROR, f"{entry.display_name} 返回了无法解析的结果", code="bad_result",
                           duration_ms=ms())
        outcome.duration_ms = ms()
        logger.info("[plugins] %s %s %dms", name, outcome.status, outcome.duration_ms)
        return outcome
