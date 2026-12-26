"""Plugin discovery and tool projection (design §5.1, §5.4).

Built-in packages under ``plugins/builtin`` are loaded once per process
(cache-first). User packages live below
``data/plugins/users/<principal>/<plugin>`` and are included only in that
user's registry. Each package fails independently: a broken manifest, an import
error or a failing ``tools/list`` only removes that plugin and is recorded in
``load_errors`` (WB §2.2 "单插件失败不影响全局").

User packages are validated with ``builtin=False`` and can only expose remote
streamable-HTTP servers. A newly created user package has no tool contract
until its successful connection test records the live ``tools/list`` names.
"""

from __future__ import annotations

import asyncio
import copy
import importlib
import importlib.util
import logging
import sys
from pathlib import Path
from typing import Any

from .manifest import (
    ManifestError,
    PluginManifest,
    find_manifest_file,
    load_manifest,
    tool_name,
)
from .types import RemoteServer, SkillEntry, ToolEntry

logger = logging.getLogger("tripflow")

BUILTIN_ROOT = Path(__file__).resolve().parent.parent.parent / "plugins" / "builtin"


def sanitize_tool_schema(schema: dict[str, Any] | None) -> dict[str, Any]:
    """Hide host-owned credentials and timing knobs from model-visible tools."""
    clean = copy.deepcopy(schema or {"type": "object", "properties": {}})
    if not isinstance(clean, dict):
        return {"type": "object", "properties": {}}
    properties = clean.get("properties")
    if isinstance(properties, dict):
        for hidden in ("token", "timeout"):
            properties.pop(hidden, None)
    required = clean.get("required")
    if isinstance(required, list):
        clean["required"] = [
            key for key in required if key not in {"token", "timeout"}
        ]
    return clean


def _resolve_in_process(manifest: PluginManifest, ref: str) -> Any:
    target, attr = ref.split(":", 1)
    if target.startswith("./"):
        path = (manifest.root / target).resolve()
        mod_name = f"tripflow_plugin_{manifest.name.replace('-', '_').replace('.', '_')}_{path.stem}"
        module = sys.modules.get(mod_name)
        if module is None:
            spec = importlib.util.spec_from_file_location(mod_name, path)
            if spec is None or spec.loader is None:
                raise ImportError(f"cannot load {target}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = module
            try:
                spec.loader.exec_module(module)
            except BaseException:
                sys.modules.pop(mod_name, None)
                raise
    else:
        module = importlib.import_module(target)
    obj = getattr(module, attr)
    from mcp.server import Server
    from mcp.server.mcpserver import MCPServer

    if not isinstance(obj, (MCPServer, Server)):
        raise TypeError(f"{ref} is not an MCP server")
    return obj


async def list_server_tools(server_obj: Any) -> list[Any]:
    """``tools/list`` over the in-memory MCP transport (the real protocol path)."""
    from mcp import ClientSession
    from mcp.client._memory import InMemoryTransport

    async with InMemoryTransport(server_obj) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return list((await session.list_tools()).tools)


class PluginRegistry:
    def __init__(self, roots: list[Path] | None = None, *, builtin: bool = True,
                 user_root: Path | None = None):
        self.roots = [Path(r) for r in (roots or [BUILTIN_ROOT])]
        self.builtin = builtin
        self.user_root = Path(user_root) if user_root is not None else None
        self.manifests: dict[str, PluginManifest] = {}
        self.entries: dict[str, ToolEntry] = {}
        self.load_errors: dict[str, str] = {}
        self.disabled: set[str] = set()
        self.loaded = False

    async def load(self) -> "PluginRegistry":
        root_specs = [(root, self.builtin) for root in self.roots]
        if self.user_root is not None:
            root_specs.append((self.user_root, False))
        for root, is_builtin in root_specs:
            if not root.is_dir():
                continue
            for folder in sorted(p for p in root.iterdir() if p.is_dir()):
                if find_manifest_file(folder) is None:
                    continue
                try:
                    await self._load_one(folder, builtin=is_builtin)
                except ManifestError as exc:
                    self.load_errors[folder.name] = "; ".join(exc.errors)
                    logger.warning("[plugins] %s 校验失败: %s", folder.name, exc)
                except Exception as exc:  # noqa: BLE001 - isolate one plugin's failure
                    self.load_errors[folder.name] = f"{type(exc).__name__}: {exc}"
                    logger.warning("[plugins] %s 加载失败: %s", folder.name, exc)
        self.loaded = True
        return self

    async def _load_one(self, folder: Path, *, builtin: bool) -> None:
        manifest = load_manifest(folder, builtin=builtin)
        if manifest.name in self.manifests:
            raise ManifestError(manifest.name, ["插件重名"])
        new_entries: dict[str, ToolEntry] = {}
        skipped: list[str] = []
        for server in manifest.servers.values():
            if server.in_process:
                obj = _resolve_in_process(manifest, server.in_process)
                server_tools = list(await list_server_tools(obj))
            elif server.type == "streamable-http":
                obj = RemoteServer(str(server.config["url"]))
                # Remote discovery is lazy: process startup and offline use must
                # not depend on a third-party endpoint. The package's TripFlow
                # tool contract provides the model schema; /test performs an
                # authenticated tools/list and reports the live inventory.
                if manifest.tools:
                    server_tools = []
                    for name in manifest.tools:
                        spec = manifest.tool_spec(name)
                        server_tools.append(_FallbackTool(
                            name,
                            spec.input_schema,
                            description=spec.description,
                        ))
                else:
                    # A newly created user package gains its live tool contract
                    # after the first successful /custom/{id}/test call.
                    if builtin:
                        skipped.append(f"服务 {server.name} 没有声明远程工具契约")
                    continue
            else:
                skipped.append(f"服务 {server.name}（{server.type}）的运行时尚未支持")
                continue
            for tool in server_tools:
                spec = manifest.tool_spec(tool.name)
                name = tool_name(manifest.name, tool.name)
                if name in self.entries or name in new_entries:
                    raise ManifestError(manifest.name, [f"工具名冲突: {name}"])
                new_entries[name] = ToolEntry(
                    name=name, plugin=manifest.name, server=server.name, tool=tool.name,
                    description=tool.description or tool.name,
                    input_schema=sanitize_tool_schema(tool.input_schema),
                    spec=spec, timeout_s=server.timeout_s, demo=manifest.demo,
                    mounts=manifest.mounts,
                    display_name=spec.display_name or f"{manifest.display_name} · {tool.name}",
                    server_obj=obj,
                    attempt_timeout_s=server.attempt_timeout_s,
                    total_timeout_s=server.total_timeout_s,
                    stateless=server.stateless,
                    hedge_interval_s=server.hedge_interval_s,
                    hedge_max_in_flight=server.hedge_max_in_flight,
                    hedge_total_s=server.hedge_total_s,
                    builtin=manifest.builtin)
        self.manifests[manifest.name] = manifest
        self.entries.update(new_entries)
        if skipped:
            self.load_errors[manifest.name] = "; ".join(skipped)

    # -- projection -----------------------------------------------------

    def tools_for(self, mount: str) -> list[ToolEntry]:
        from .requirements import is_required_plugin

        return [
            entry for entry in self.entries.values()
            if mount in entry.mounts
            and (
                entry.plugin not in self.disabled
                or is_required_plugin(entry.plugin)
            )
        ]

    def skills_for(self, mount: str) -> list[SkillEntry]:
        """Prompt-visible skills for plugins mounted on ``mount``."""
        from .requirements import is_required_plugin

        out: list[SkillEntry] = []
        for m in self.manifests.values():
            if mount in m.mounts and (
                m.name not in self.disabled or is_required_plugin(m.name)
            ):
                out.extend(
                    SkillEntry(
                        plugin=m.name,
                        plugin_display_name=m.display_name,
                        name=s.name,
                        description=s.description,
                        body=s.body,
                        root=s.root,
                        resources=s.resources,
                    )
                    for s in m.skills
                )
        return out


_registry: PluginRegistry | None = None
_registry_lock = asyncio.Lock()
_user_registries: dict[str, PluginRegistry] = {}
_user_registry_locks: dict[str, asyncio.Lock] = {}


async def get_registry() -> PluginRegistry:
    """Process-wide built-in registry, loaded on first use."""
    global _registry
    if _registry is not None:
        return _registry
    async with _registry_lock:
        if _registry is None:
            _registry = await PluginRegistry().load()
    return _registry


async def get_registry_for_user(user_id: str, *, refresh: bool = False) -> PluginRegistry:
    """Return a cached registry containing built-ins plus this user's packages."""
    from .user_plugins import user_root

    if not refresh and user_id in _user_registries:
        return _user_registries[user_id]
    lock = _user_registry_locks.setdefault(user_id, asyncio.Lock())
    async with lock:
        if not refresh and user_id in _user_registries:
            return _user_registries[user_id]
        registry = await PluginRegistry(
            [BUILTIN_ROOT], builtin=True, user_root=user_root(user_id),
        ).load()
        _user_registries[user_id] = registry
        return registry


def clear_user_registry_cache() -> None:
    _user_registries.clear()


class _FallbackTool:
    """Minimal tools/list-compatible object when auth hides the schema."""

    def __init__(
        self,
        name: str,
        input_schema: dict[str, Any] | None = None,
        *,
        description: str = "",
    ):
        self.name = name
        self.description = description
        self.input_schema = input_schema or {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "用户的完整自然语言问题"},
            },
            "required": ["query"],
        }
