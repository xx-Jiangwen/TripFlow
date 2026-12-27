"""Tool execution (design §5.2).

``PluginHost.call`` runs the host-side checks in code, in this order, before
any byte reaches a plugin:

1. name not in the calling agent's mount set      -> DENIED
2. plugin disabled                                -> SKIPPED
3. token auth required (no AuthStore in step 1)   -> NEEDS_AUTH
4. required arguments missing                     -> DENIED(need_input)
5. ``confirm: true`` tool (gate arrives in step 2) -> DENIED
6. other inputSchema violations                   -> ERROR(bad_arguments)
7. call exceeds the server's ``timeoutS``         -> TIMEOUT
8. MCP ``isError`` / transport failure            -> ERROR
9. otherwise normalised to OK / EMPTY

In-process servers are reached over the official SDK's in-memory transport,
so built-in plugins exercise the same MCP protocol path as external ones.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import dataclasses
import json
import logging
import os
import re
import time
import uuid
from collections.abc import AsyncIterator
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .outcome import (
    Artifact,
    ToolOutcome,
    ToolStatus,
    _exception_status,
    failure,
    is_auth_error,
    is_rate_limit_error,
    is_quota_error,
    normalize,
    quota_failure,
    rate_limit_failure,
    redact_sensitive,
)
from .registry import PluginRegistry
from .requirements import is_required_plugin
from .security import RemoteURLRejected, secure_http_client, validate_remote_url
from .settings import plugin_settings
from .cache import get_quota_store, get_tool_result_cache
from .types import RemoteServer, SkillEntry, ToolEntry

logger = logging.getLogger("tripflow")

# (server_obj, tool, args) -> CallToolResult. Injected by tests; default is MCP in-memory.
CallFn = Callable[[Any, str, dict], Awaitable[Any]]


class RemoteAttemptsTimedOut(TimeoutError):
    def __init__(self, attempts: int):
        self.attempts = attempts
        super().__init__(f"remote attempts timed out: {attempts}")


class RemoteHTTPError(Exception):
    """An upstream HTTP failure with a bounded, credential-free diagnostic."""

    def __init__(
        self,
        status_code: int,
        body: Any = "",
        *,
        sensitive_values: tuple[str, ...] | list[str] = (),
        retry_after_s: float | None = None,
    ):
        self.status_code = status_code
        excerpt = redact_sensitive(body, sensitive_values).strip()
        if len(excerpt) > 300:
            excerpt = excerpt[:299] + "…"
        self.body_excerpt = excerpt
        self.retry_after_s = retry_after_s
        detail = f": {excerpt}" if excerpt else ""
        super().__init__(f"remote HTTP {status_code}{detail}")


def _header_sensitive_values(headers: dict[str, str]) -> tuple[str, ...]:
    values: list[str] = []
    for value in headers.values():
        value = str(value or "").strip()
        if not value:
            continue
        values.append(value)
        parts = value.split(None, 1)
        if len(parts) == 2:
            values.append(parts[1])
    return tuple(dict.fromkeys(values))


def _retry_after_seconds(response: Any) -> float | None:
    raw = getattr(getattr(response, "headers", None), "get", lambda *_: None)(
        "retry-after",
    )
    if raw is None:
        return None
    raw = str(raw).strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        try:
            target = parsedate_to_datetime(raw)
            if target.tzinfo is None:
                target = target.replace(tzinfo=timezone.utc)
            return max(0.0, (target - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


async def _response_http_error(
    response: Any,
    sensitive_values: tuple[str, ...] | list[str] = (),
) -> RemoteHTTPError:
    try:
        await response.aread()
    except Exception:  # noqa: BLE001 - an unreadable body must not hide the status
        pass
    try:
        body = bytes(response.content[:4000]).decode("utf-8", errors="replace")
    except (AttributeError, TypeError):
        body = ""
    return RemoteHTTPError(
        response.status_code,
        body,
        sensitive_values=sensitive_values,
        retry_after_s=_retry_after_seconds(response),
    )


def find_remote_http_error(exc: BaseException) -> RemoteHTTPError | None:
    """Find a remote HTTP failure even when wrapped in an ExceptionGroup."""
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, RemoteHTTPError):
            return current
        for nested in (getattr(current, "exceptions", ()) or ()):
            if isinstance(nested, BaseException):
                stack.append(nested)
        for nested in (current.__cause__, current.__context__):
            if isinstance(nested, BaseException):
                stack.append(nested)
    return None


def _timing_ms(started: float) -> int:
    return max(0, int(round((time.monotonic() - started) * 1000)))


def _log_remote_timing(
    tool: str,
    handshake_ms: int,
    call_ms: int,
    total_ms: int,
    *,
    stage: str | None = None,
    status: int | None = None,
) -> None:
    suffix = ""
    if stage is not None:
        suffix += f" stage={stage}"
    if status is not None:
        suffix += f" status={status}"
    logger.info(
        "[plugins] %s remote timing: handshake=%dms call=%dms total=%dms%s",
        tool,
        handshake_ms,
        call_ms,
        total_ms,
        suffix,
    )


class DirectRPCProtocolError(Exception):
    pass


class _NoDirectData(Exception):
    pass


@dataclass(frozen=True)
class _DirectAttempt:
    finished_at: float
    result: Any = None
    error: BaseException | None = None
    no_data: bool = False


@dataclass(frozen=True)
class _ToolListItem:
    name: str
    description: str
    input_schema: dict[str, Any]


def new_artifact_id() -> str:
    return "a_" + uuid.uuid4().hex[:16]


async def call_in_memory(server_obj: Any, tool: str, args: dict) -> Any:
    from mcp import ClientSession
    from mcp.client._memory import InMemoryTransport

    async with InMemoryTransport(server_obj) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await session.call_tool(tool, args)


async def _remote_session_call(server: RemoteServer, tool: str, args: dict) -> Any:
    """Open, initialize and use one fresh MCP connection."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    started = time.monotonic()
    stage = "handshake"
    handshake_ms = 0
    call_ms = 0
    call_started: float | None = None
    try:
        await validate_remote_url(server.url)
        async with contextlib.AsyncExitStack() as stack:
            async def check_status(response) -> None:
                if response.status_code >= 400:
                    raise await _response_http_error(
                        response,
                        _header_sensitive_values(server.headers),
                    )

            client = await stack.enter_async_context(secure_http_client(
                headers=server.headers,
                max_redirects=plugin_settings().max_redirects,
            ))
            client.event_hooks["response"].append(check_status)
            streams = await stack.enter_async_context(
                streamable_http_client(server.url, http_client=client)
            )
            session = await stack.enter_async_context(ClientSession(streams[0], streams[1]))
            await session.initialize()
            handshake_ms = _timing_ms(started)
            stage = "call"
            call_started = time.monotonic()
            if tool == "__tools__":
                result = await session.list_tools()
            else:
                result = await session.call_tool(tool, args)
        call_ms = _timing_ms(call_started)
        _log_remote_timing(
            tool,
            handshake_ms,
            call_ms,
            _timing_ms(started),
        )
        return result
    except BaseException as exc:
        if stage == "handshake":
            handshake_ms = _timing_ms(started)
        elif call_started is not None:
            call_ms = _timing_ms(call_started)
        http_error = find_remote_http_error(exc)
        _log_remote_timing(
            tool,
            handshake_ms,
            call_ms,
            _timing_ms(started),
            stage=stage,
            status=http_error.status_code if http_error is not None else None,
        )
        raise


async def _remote_with_attempts(
    operation: Callable[[], Awaitable[Any]],
    *,
    attempt_timeout_s: float,
    total_timeout_s: float,
    max_attempts: int,
    label: str,
) -> tuple[Any, int]:
    """Run one operation with bounded attempts and a fixed total deadline."""
    started = time.monotonic()
    attempts = max(1, min(3, max_attempts))
    for attempt in range(1, attempts + 1):
        remaining = total_timeout_s - (time.monotonic() - started)
        if remaining <= 0:
            raise RemoteAttemptsTimedOut(attempt - 1)
        attempt_deadline = min(attempt_timeout_s, remaining)
        attempt_started = time.monotonic()
        try:
            async with asyncio.timeout(attempt_deadline):
                result = await operation()
        except (asyncio.TimeoutError, TimeoutError):
            elapsed = time.monotonic() - attempt_started
            logger.info(
                "[plugins] %s attempt %d/%d TIMEOUT after %.3fs (fresh connection)",
                label, attempt, attempts, elapsed,
            )
            if attempt >= attempts:
                raise RemoteAttemptsTimedOut(attempt) from None
            continue
        logger.info(
            "[plugins] %s attempt %d/%d completed in %.3fs",
            label, attempt, attempts, time.monotonic() - attempt_started,
        )
        return result, attempt
    raise RemoteAttemptsTimedOut(attempts)


def _parse_rpc_body(body: bytes, content_type: str) -> Any:
    if not body:
        raise _NoDirectData()
    text = body.decode("utf-8")
    if "text/event-stream" not in content_type.lower() and not text.lstrip().startswith(
        ("event:", "data:")
    ):
        try:
            return json.loads(text)
        except ValueError as exc:
            raise DirectRPCProtocolError("MCP 返回了非 JSON 响应") from exc

    data_lines: list[str] = []
    for line in text.splitlines() + [""]:
        if not line:
            if data_lines:
                payload = "\n".join(data_lines)
                data_lines = []
                try:
                    decoded = json.loads(payload)
                except ValueError:
                    continue
                if isinstance(decoded, dict):
                    return decoded
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    raise DirectRPCProtocolError("MCP SSE 响应中没有 JSON-RPC 数据")


def _rpc_error_result(error: Any):
    from mcp import types

    if isinstance(error, dict):
        message = (
            error.get("message")
            or error.get("detail")
            or json.dumps(error, ensure_ascii=False)
        )
    else:
        message = str(error)
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=str(message))],
        isError=True,
    )


def _tool_list_result(result: Any) -> list[_ToolListItem]:
    if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
        raise DirectRPCProtocolError("tools/list 结果格式非法")
    tools = []
    for tool in result["tools"]:
        if not isinstance(tool, dict) or not isinstance(tool.get("name"), str):
            continue
        tools.append(_ToolListItem(
            name=tool["name"],
            description=str(tool.get("description") or tool["name"]),
            input_schema=dict(tool.get("inputSchema") or {}),
        ))
    return tools


async def _direct_rpc_once(
    server: RemoteServer,
    method: str,
    params: dict[str, Any],
    request_id: int,
) -> Any:
    from mcp import types

    headers = {
        "accept": "application/json, text/event-stream",
        "content-type": "application/json",
        **server.headers,
    }

    async def check_status(response: Any) -> None:
        if response.status_code >= 400:
            raise await _response_http_error(
                response,
                _header_sensitive_values(server.headers),
            )

    async with secure_http_client(
        headers=headers,
        max_redirects=plugin_settings().max_redirects,
    ) as client:
        client.event_hooks["response"].append(check_status)
        response = await client.post(server.url, json={
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": params,
        })
        payload = _parse_rpc_body(
            response.content,
            response.headers.get("content-type", ""),
        )
    if not isinstance(payload, dict):
        raise DirectRPCProtocolError("MCP 响应不是 JSON-RPC 对象")
    error = payload.get("error")
    if error is not None and error != "":
        return _rpc_error_result(error)
    result = payload.get("result")
    if method == "tools/list":
        return _tool_list_result(result)
    if not isinstance(result, dict):
        raise DirectRPCProtocolError("tools/call 结果格式非法")
    try:
        return types.CallToolResult.model_validate(result)
    except ValueError as exc:
        raise DirectRPCProtocolError("tools/call 结果格式非法") from exc


_HEDGE_CLEANUP_TASKS: set[asyncio.Task] = set()


def _schedule_direct_cleanup(tasks: Any) -> None:
    pending = [task for task in tasks if not task.done()]
    if isinstance(tasks, dict):
        tasks.clear()
    if not pending:
        return

    async def cleanup() -> None:
        for task in pending:
            task.cancel()
        try:
            async with asyncio.timeout(20.0):
                await asyncio.gather(*pending, return_exceptions=True)
        except TimeoutError:
            for task in pending:
                task.cancel()
            logger.warning("[plugins] direct hedge cleanup exceeded 20s")

    cleanup_task = asyncio.create_task(cleanup(), name="tripflow-hedge-cleanup")
    _HEDGE_CLEANUP_TASKS.add(cleanup_task)
    cleanup_task.add_done_callback(_HEDGE_CLEANUP_TASKS.discard)


async def _hedged_direct_rpc(
    server: RemoteServer,
    method: str,
    params: dict[str, Any],
    *,
    interval_s: float = 9.0,
    max_in_flight: int = 4,
    total_s: float = 45.0,
    label: str,
) -> tuple[Any, int]:
    started = time.monotonic()
    deadline = started + total_s
    next_launch = started
    launched = 0
    tasks: dict[asyncio.Task, int] = {}

    async def attempt(index: int) -> _DirectAttempt:
        try:
            result = await _direct_rpc_once(
                server, method, params, request_id=index,
            )
            return _DirectAttempt(time.monotonic(), result=result)
        except _NoDirectData:
            return _DirectAttempt(time.monotonic(), no_data=True)
        except BaseException as exc:
            if isinstance(exc, asyncio.CancelledError):
                raise
            return _DirectAttempt(time.monotonic(), error=exc)

    try:
        while True:
            now = time.monotonic()
            if now >= deadline:
                _schedule_direct_cleanup(tasks)
                raise RemoteAttemptsTimedOut(launched)
            if launched < max_in_flight and now >= next_launch:
                launched += 1
                task = asyncio.create_task(
                    attempt(launched), name=f"tripflow-hedge-{label}-{launched}",
                )
                tasks[task] = launched
                logger.info(
                    "[plugins] %s hedge launch=%d at=%.3fs",
                    label, launched, now - started,
                )
                next_launch += interval_s
                continue
            if not tasks:
                await asyncio.sleep(max(0.0, min(next_launch, deadline) - now))
                continue
            timeout = max(
                0.0,
                min(next_launch, deadline) - time.monotonic(),
            )
            try:
                async with asyncio.timeout(timeout):
                    done, _ = await asyncio.wait(
                        set(tasks), return_when=asyncio.FIRST_COMPLETED,
                    )
            except TimeoutError:
                done = set()
            if not done:
                continue
            completed: list[tuple[asyncio.Task, int, _DirectAttempt]] = []
            for task in done:
                index = tasks.pop(task)
                completed.append((task, index, task.result()))
            completed.sort(key=lambda item: item[2].finished_at)
            for _task, index, completed_attempt in completed:
                if completed_attempt.no_data:
                    continue
                if completed_attempt.error is not None:
                    _schedule_direct_cleanup(tasks)
                    raise completed_attempt.error
                _schedule_direct_cleanup(tasks)
                logger.info(
                    "[plugins] %s hedge winner=%d latency=%.3fs launched=%d",
                    label, index, completed_attempt.finished_at - started, launched,
                )
                return completed_attempt.result, launched
    finally:
        if tasks:
            _schedule_direct_cleanup(tasks)


async def wait_for_direct_hedge_cleanup(timeout_s: float = 20.0) -> None:
    """Wait for bounded hedge cleanup; primarily useful in shutdown/tests."""
    if not _HEDGE_CLEANUP_TASKS:
        return
    try:
        async with asyncio.timeout(timeout_s):
            await asyncio.gather(*list(_HEDGE_CLEANUP_TASKS), return_exceptions=True)
    except TimeoutError:
        return


async def call_mcp_server(server_obj: Any, tool: str, args: dict, *,
                          session_key: tuple[str, str] | None = None) -> Any:
    if isinstance(server_obj, RemoteServer):
        # A remote attempt always owns a fresh initialize+call connection.
        # ``session_key`` remains in the signature for injected callers.
        return await _remote_session_call(server_obj, tool, args)
    return await call_in_memory(server_obj, tool, args)


async def list_remote_tools(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    attempt_timeout_s: float | None = None,
    total_timeout_s: float | None = None,
    stateless: bool = False,
    hedge_interval_s: float = 9.0,
    hedge_max_in_flight: int = 4,
    hedge_total_s: float = 45.0,
) -> list[Any]:
    settings = plugin_settings()
    if stateless:
        result, _ = await _hedged_direct_rpc(
            RemoteServer(url, headers or {}),
            "tools/list",
            {},
            interval_s=hedge_interval_s,
            max_in_flight=hedge_max_in_flight,
            total_s=hedge_total_s,
            label="tools/list",
        )
        return list(result)
    result, _ = await _remote_with_attempts(
        lambda: _remote_session_call(RemoteServer(url, headers or {}), "__tools__", {}),
        attempt_timeout_s=attempt_timeout_s or settings.attempt_timeout_s,
        total_timeout_s=total_timeout_s or settings.total_timeout_s,
        max_attempts=3,
        label="tools/list",
    )
    return list(result.tools)


async def close_remote_sessions() -> None:
    """Drain active hedge cleanup tasks with a bounded wait."""
    await wait_for_direct_hedge_cleanup()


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


def missing_required(schema: Any, args: Any) -> list[str]:
    """Return required fields missing, null, or blank in their schema order."""
    if not isinstance(schema, dict) or not isinstance(args, dict):
        return []
    required = schema.get("required")
    if not isinstance(required, list):
        return []
    missing: list[str] = []
    for name in required:
        if not isinstance(name, str) or name in missing:
            continue
        value = args.get(name)
        if value is None or (isinstance(value, str) and not value.strip()):
            missing.append(name)
    return missing


def _need_input_outcome(
    entry: ToolEntry, missing: list[str], duration_ms: int,
) -> ToolOutcome:
    properties = entry.input_schema.get("properties")
    properties = properties if isinstance(properties, dict) else {}

    def field_spec(name: str) -> dict[str, Any]:
        value = properties.get(name)
        return value if isinstance(value, dict) else {}

    labels: list[str] = []
    for name in missing:
        description = field_spec(name).get("description")
        first = (
            re.split(r"[，；。,;]", str(description), maxsplit=1)[0].strip()
            if description is not None else ""
        )
        label = first or name
        if len(label) > 24:
            label = label[:24] + "…"
        labels.append(label)
    question = f"「{entry.display_name}」还需要补充：{'、'.join(labels)}。"

    options: list[str] = []
    enum = field_spec(missing[0]).get("enum")
    if isinstance(enum, list):
        for value in enum:
            if (
                isinstance(value, (str, int, float))
                and not isinstance(value, bool)
            ):
                option = str(value)
                if option not in options:
                    options.append(option)
                    if len(options) == 6:
                        break
    outcome = failure(
        ToolStatus.DENIED,
        question,
        code="need_input",
        duration_ms=duration_ms,
    )
    outcome.extra["need_input"] = {
        "question": question,
        "options": options,
        "field": missing[0],
    }
    return outcome


def _cached_outcome(cached: Any, cache: Any, artifact_id: str) -> ToolOutcome:
    age_minutes = max(0, int((cache.clock() - cached.fetched_monotonic) / 60))
    content = re.sub(
        r"\[artifact:[^\s;]+",
        f"[artifact:{artifact_id}",
        f"[缓存结果，{age_minutes} 分钟前取得，价格可能已变化]\n{cached.content}",
    )
    return ToolOutcome(
        ToolStatus.OK,
        content,
        artifact=Artifact(
            id=artifact_id,
            renderer=cached.renderer,
            title=cached.title,
            data=copy.deepcopy(cached.data),
            provenance={
                **copy.deepcopy(cached.provenance),
                "cached": True,
                "cached_at": cache.utcnow().isoformat(),
                "fetched_at": cached.fetched_at,
            },
        ),
        duration_ms=0,
        extra={"summary": f"缓存 · {age_minutes} 分钟前"},
    )


_CAPTURE_SECRET_KEY = re.compile(
    r"(?i)^(?:authorization|proxy-authorization|api[-_]?key|cookie|"
    r"password|passwd|secret|access[-_]?token|refresh[-_]?token|token)$",
)


def _capture_safe(value: Any, secrets: tuple[str, ...] = ()) -> Any:
    """Copy capture data while removing host credentials and token-shaped text."""
    if isinstance(value, dict):
        return {
            str(key): (
                "[REDACTED]"
                if _CAPTURE_SECRET_KEY.match(str(key))
                else _capture_safe(item, secrets)
            )
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_capture_safe(item, secrets) for item in value]
    if isinstance(value, str):
        return redact_sensitive(value, secrets)
    return value


def _append_tianyi_capture(
    entry: ToolEntry,
    outcome: ToolOutcome,
    args: Any,
    secrets: list[str],
    duration_ms: int,
) -> None:
    directory = (os.getenv("TRIPFLOW_CAPTURE_DIR") or "").strip()
    if not directory:
        return
    artifact = outcome.artifact.to_event() if outcome.artifact is not None else None
    payload = {
        "tool": entry.name,
        "args": _capture_safe(args, tuple(secrets)),
        "status": outcome.status.value,
        "error_code": outcome.error_code,
        "content": redact_sensitive(outcome.content, secrets),
        "artifact": _capture_safe(artifact, tuple(secrets)),
        "duration_ms": max(0, int(duration_ms)),
        "captured_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        target = Path(directory).expanduser()
        target.mkdir(parents=True, exist_ok=True)
        line = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"), default=str,
        )
        with (target / "capture.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")
    except OSError as exc:
        # Capture is diagnostic output; a disk problem must not change the tool result.
        logger.warning("[plugins] capture write failed: %s", type(exc).__name__)


class PluginHost:
    def __init__(self, registry: PluginRegistry, *, call_fn: CallFn | None = None,
                 auth_store: Any = None, workspace_saver: Any = None,
                 argument_filter: Callable[[str, Any], Awaitable[Any]] | None = None,
                 cache: Any = None, quota_store: Any = None):
        self.registry = registry
        self.call_fn = call_fn or call_mcp_server
        self._default_call = call_fn is None
        self.auth_store = auth_store
        self.workspace_saver = workspace_saver
        self.argument_filter = argument_filter
        self.cache = cache if cache is not None else get_tool_result_cache()
        self.quota_store = (
            quota_store if quota_store is not None else get_quota_store()
        )

    def tools_for(self, mount: str, user_id: str | None = None) -> list[ToolEntry]:
        return self.registry.tools_for(mount)

    async def tools_for_async(self, mount: str, user_id: str | None = None) -> list[ToolEntry]:
        tools = self.registry.tools_for(mount)
        if self.auth_store is None:
            return tools
        out = []
        for entry in tools:
            manifest = self.registry.manifests.get(entry.plugin)
            if manifest is None:
                continue
            if not is_required_plugin(entry.plugin):
                try:
                    enabled = await self.auth_store.is_enabled(
                        user_id, entry.plugin,
                    )
                except Exception as exc:  # noqa: BLE001 - authorization fails closed
                    logger.warning(
                        "[plugins] authorization check failed; hiding %s (%s)",
                        entry.plugin, type(exc).__name__,
                    )
                    enabled = False
                if not enabled:
                    continue
            if entry not in out:
                out.append(entry)
        return out

    async def skills_for_async(
        self, mount: str, user_id: str | None = None,
    ) -> list[SkillEntry]:
        """Return prompt-visible skills for plugins usable by this user."""
        out: list[SkillEntry] = []
        for manifest in self.registry.manifests.values():
            if mount not in manifest.mounts or (
                manifest.name in self.registry.disabled
                and not is_required_plugin(manifest.name)
            ):
                continue
            if self.auth_store is not None:
                try:
                    if (
                        not is_required_plugin(manifest.name)
                        and not await self.auth_store.is_enabled(user_id, manifest.name)
                    ):
                        continue
                except Exception:  # noqa: BLE001 - prompt must fail closed
                    continue
            out.extend(
                SkillEntry(
                    plugin=manifest.name,
                    plugin_display_name=manifest.display_name,
                    name=skill.name,
                    description=skill.description,
                    body=skill.body,
                    root=skill.root,
                    resources=skill.resources,
                )
                for skill in manifest.skills
            )
        return out

    def entry(self, name: str) -> ToolEntry | None:
        return self.registry.entries.get(name)

    def missing_required_args(
        self, name: str, args: Any, *, mount: str,
    ) -> list[str]:
        entry = self.registry.entries.get(name)
        if entry is None or mount not in entry.mounts:
            return []
        return missing_required(entry.input_schema, args)

    async def call(self, name: str, args: Any, *, mount: str,
                   artifact_id: str | None = None,
                   user_id: str | None = None,
                   conversation_id: str | None = None,
                   confirmed: bool = False,
                   refresh: bool = False) -> ToolOutcome:
        started = time.monotonic()
        entry = self.registry.entries.get(name)
        capture: dict[str, Any] | None = None
        if (
            entry is not None
            and entry.plugin == "tianyi-travel"
            and (os.getenv("TRIPFLOW_CAPTURE_DIR") or "").strip()
        ):
            capture = {"args": _capture_safe(copy.deepcopy(args)), "secrets": []}
        outcome = await self._call_impl(
            name,
            args,
            mount=mount,
            artifact_id=artifact_id,
            user_id=user_id,
            conversation_id=conversation_id,
            confirmed=confirmed,
            refresh=refresh,
            _capture=capture,
        )
        if capture is not None and entry is not None:
            _append_tianyi_capture(
                entry,
                outcome,
                capture["args"],
                capture["secrets"],
                int((time.monotonic() - started) * 1000),
            )
        return outcome

    async def _call_impl(self, name: str, args: Any, *, mount: str,
                         artifact_id: str | None = None,
                         user_id: str | None = None,
                         conversation_id: str | None = None,
                         confirmed: bool = False,
                         refresh: bool = False,
                         _capture: dict[str, Any] | None = None) -> ToolOutcome:
        started = time.monotonic()

        def ms() -> int:
            return int((time.monotonic() - started) * 1000)

        entry = self.registry.entries.get(name)
        if entry is None or mount not in entry.mounts:
            return failure(ToolStatus.DENIED, f"工具 {name} 不在当前 Agent 的可用范围内", code="not_mounted")
        if (
            entry.plugin in self.registry.disabled
            and not is_required_plugin(entry.plugin)
        ):
            return failure(ToolStatus.SKIPPED, f"插件 {entry.plugin} 未启用", code="disabled")
        if (
            self.auth_store is not None
            and user_id
            and not is_required_plugin(entry.plugin)
            and not await self.auth_store.is_enabled(user_id, entry.plugin)
        ):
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
            if _capture is not None:
                _capture["secrets"].extend(
                    str(value) for value in credentials.values() if value
                )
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
        call_args = dict(outgoing_args) if isinstance(outgoing_args, dict) else outgoing_args
        if isinstance(entry.server_obj, RemoteServer) and isinstance(call_args, dict):
            # Host-owned hidden parameters never reach cache keys or transport.
            call_args.pop("timeout", None)
            if server is not None and server.auth_type == "token":
                call_args.pop("token", None)
        if _capture is not None:
            _capture["args"] = copy.deepcopy(call_args)
        missing = missing_required(entry.input_schema, call_args)
        if missing:
            return _need_input_outcome(entry, missing, ms())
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
        problem = _validate_args(entry.input_schema, call_args)
        if problem:
            return failure(ToolStatus.ERROR, f"参数不合法：{problem}。请修正参数后再调用一次。",
                           code="bad_arguments", duration_ms=ms())
        if user_id:
            remembered = self.quota_store.get(user_id, entry.plugin)
            if remembered is not None:
                remembered.duration_ms = 0
                return remembered
        cache_ttl = entry.spec.cache_ttl_s if entry.spec.idempotent else None
        if user_id and cache_ttl and not refresh:
            cached = self.cache.get(user_id, entry.plugin, entry.tool, call_args)
            if cached is not None:
                return _cached_outcome(
                    cached, self.cache, artifact_id or new_artifact_id(),
                )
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
        attempts_used = 1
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
            if (self._default_call and isinstance(server_obj, RemoteServer)
                    and entry.stateless and entry.spec.idempotent):
                raw, attempts_used = await _hedged_direct_rpc(
                    server_obj,
                    "tools/call",
                    {"name": entry.tool, "arguments": call_args},
                    interval_s=entry.hedge_interval_s,
                    max_in_flight=entry.hedge_max_in_flight,
                    total_s=entry.hedge_total_s,
                    label=name,
                )
            elif isinstance(server_obj, RemoteServer):
                async def remote_attempt():
                    return await self.call_fn(server_obj, entry.tool, call_args)

                raw, attempts_used = await _remote_with_attempts(
                    remote_attempt,
                    attempt_timeout_s=entry.attempt_timeout_s,
                    total_timeout_s=entry.total_timeout_s,
                    max_attempts=3 if entry.spec.idempotent else 1,
                    label=name,
                )
            elif self._default_call:
                raw = await asyncio.wait_for(
                    self.call_fn(server_obj, entry.tool, call_args),
                    entry.timeout_s,
                )
            else:
                raw = await asyncio.wait_for(self.call_fn(server_obj, entry.tool, call_args), entry.timeout_s)
        except RemoteAttemptsTimedOut as exc:
            attempts = exc.attempts
            out = failure(
                ToolStatus.TIMEOUT,
                f"{entry.display_name} 的上游服务不稳定，{attempts} 次尝试均超时；"
                "本次没有取得结果，请稍后重试",
                code="timeout",
                duration_ms=ms(),
            )
            out.extra["attempts"] = attempts
            out.extra["timed_out_attempts"] = attempts
            return out
        except (asyncio.TimeoutError, TimeoutError):
            logger.info("[plugins] %s TIMEOUT after %.1fs", name, entry.timeout_s)
            out = failure(
                ToolStatus.TIMEOUT,
                f"{entry.display_name} 在 {entry.timeout_s:g} 秒内未返回，本次没有取得结果",
                code="timeout",
                duration_ms=ms(),
            )
            out.extra["attempts"] = 1
            return out
        except RemoteURLRejected as exc:
            logger.warning("[plugins] %s remote URL rejected: %s", name, str(exc))
            return failure(ToolStatus.ERROR, str(exc), code="ssrf_blocked", duration_ms=ms())
        except Exception as exc:  # noqa: BLE001 - transport failures become ERROR, not 500
            http_error = find_remote_http_error(exc)
            if http_error is not None:
                status_code = http_error.status_code
                excerpt = http_error.body_excerpt
                logger.warning(
                    "[plugins] %s upstream HTTP %d: %s",
                    name,
                    status_code,
                    excerpt or "无响应摘要",
                )
                diagnostic = f"上游返回 {status_code}"
                if excerpt:
                    diagnostic += f"：{excerpt}"
                limited = status_code == 429 or (
                    status_code in (401, 403) and is_rate_limit_error(excerpt)
                )
                if limited:
                    out = rate_limit_failure(
                        f"请求过于频繁，请稍后重试（{diagnostic}）",
                        duration_ms=ms(),
                    )
                elif status_code in (401, 403):
                    out = failure(
                        ToolStatus.NEEDS_AUTH,
                        f"{entry.display_name} 授权已失效（{diagnostic}），请重新连接",
                        code="needs_auth",
                        duration_ms=ms(),
                    )
                else:
                    out = failure(
                        ToolStatus.ERROR,
                        f"{entry.display_name} {diagnostic}",
                        code="transport_error",
                        duration_ms=ms(),
                    )
                out.extra["upstream_status"] = status_code
                if http_error.retry_after_s is not None:
                    out.extra["retry_after_s"] = http_error.retry_after_s
                return out
            if _exception_status(exc) in (401, 403):
                return failure(ToolStatus.NEEDS_AUTH, f"{entry.display_name} 授权已失效，请重新连接",
                               code="needs_auth", duration_ms=ms())
            logger.warning("[plugins] %s transport error: %s", name, type(exc).__name__)
            return failure(ToolStatus.ERROR, f"{entry.display_name} 连接失败", code="transport_error",
                           duration_ms=ms())
        if getattr(raw, "is_error", False) or getattr(raw, "isError", False):
            detail = " ".join(getattr(c, "text", "") or "" for c in (getattr(raw, "content", None) or []))
            detail = redact_sensitive(detail, (credentials or {}).values())
            if is_quota_error(detail):
                outcome = quota_failure(
                    entry.display_name, detail,
                    sensitive_values=tuple((credentials or {}).values()),
                    duration_ms=ms(),
                )
                if user_id:
                    self.quota_store.remember(user_id, entry.plugin, outcome)
                return outcome
            if is_rate_limit_error(detail):
                return rate_limit_failure(duration_ms=ms())
            status = ToolStatus.NEEDS_AUTH if is_auth_error(detail) else ToolStatus.ERROR
            return failure(
                status,
                f"{entry.display_name} 执行失败：{detail.strip()[:300] or '未知错误'}",
                code="needs_auth" if status is ToolStatus.NEEDS_AUTH else "tool_error",
                duration_ms=ms(),
            )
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
                                spec=entry.spec, demo=entry.demo, artifact_id=artifact_id or new_artifact_id(),
                                sensitive_values=tuple((credentials or {}).values()))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[plugins] %s result normalisation failed: %s", name, type(exc).__name__)
            return failure(ToolStatus.ERROR, f"{entry.display_name} 返回了无法解析的结果", code="bad_result",
                           duration_ms=ms())
        outcome.duration_ms = ms()
        if isinstance(server_obj, RemoteServer):
            outcome.extra["attempts"] = attempts_used
        if user_id and outcome.error_code == "quota_exceeded":
            self.quota_store.remember(user_id, entry.plugin, outcome)
        elif user_id and outcome.status is ToolStatus.OK:
            self.quota_store.clear(user_id, entry.plugin)
            if cache_ttl:
                self.cache.put(
                    user_id, entry.plugin, entry.tool, call_args, outcome,
                    ttl_s=cache_ttl,
                )
        logger.info("[plugins] %s %s %dms", name, outcome.status, outcome.duration_ms)
        return outcome
