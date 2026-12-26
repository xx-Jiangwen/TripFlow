"""Authenticated, per-user plugin management API (design §9 and §11.2)."""

from __future__ import annotations

import logging
from dataclasses import asdict
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.auth.deps import get_principal, require_csrf
from src.plugin_host.auth import AuthStore, CredentialStoreUnavailable
from src.plugin_host.requirements import is_required_plugin
from src.plugin_host.cache import purge_plugin_state
from src.plugin_host.manifest import ManifestError
from src.plugin_host.registry import get_registry_for_user, sanitize_tool_schema
from src.plugin_host.runtime import find_remote_http_error, list_remote_tools
from src.plugin_host.security import RemoteURLRejected
from src.plugin_host.settings import plugin_settings
from src.plugin_host.user_plugins import (
    CustomPluginForm,
    create_user_plugin,
    delete_user_plugin,
    export_user_plugin,
    get_user_package,
    record_tool_contract,
    update_user_plugin,
)
from src.errors import NotFound, RequiredPluginCannotDisable, TripError, ValidationFailed

logger = logging.getLogger("tripflow")
router = APIRouter(prefix="/api/plugins", tags=["plugins"])


def get_auth_store(request: Request) -> AuthStore:
    return AuthStore(getattr(request.app.state, "trip_pool", None))


async def get_plugin_registry(
    user_id: Annotated[str, Depends(get_principal)],
):
    return await get_registry_for_user(user_id)


class EnabledBody(BaseModel):
    enabled: bool


class AuthBody(BaseModel):
    model_config = ConfigDict(extra="allow")
    credentials: dict[str, Any] | None = None


class ConnectionTestBody(BaseModel):
    credentials: dict[str, Any] | None = None


class I18nInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    zh: str = Field(min_length=1, max_length=500)
    en: str | None = Field(default=None, max_length=500)

    @field_validator("zh")
    @classmethod
    def _zh_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("中文内容不能为空")
        return value

    @field_validator("en")
    @classmethod
    def _en_trim(cls, value: str | None) -> str | None:
        return value.strip() or None if value is not None else None


class AuthInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["none", "token"] = "none"
    token_field: str = Field(default="API_KEY", pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    header: str = Field(default="Authorization", min_length=1, max_length=100)
    prefix: str = Field(default="", max_length=100)


class SkillInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str = Field(min_length=1, max_length=300)
    instructions: str = Field(min_length=1, max_length=4000)

    @field_validator("description", "instructions")
    @classmethod
    def _trim(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("技能内容不能为空")
        return value


class CustomPluginCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[a-z0-9](?:[a-z0-9.-]{0,62}[a-z0-9])?$")
    display_name: I18nInput
    description: I18nInput
    mcp_url: str = Field(min_length=1, max_length=2048)
    auth: AuthInput = Field(default_factory=AuthInput)
    skill: SkillInput
    mount: Literal["main", "transport", "research"] = "main"
    timeout_s: float | None = Field(default=None, gt=0, le=120)


class CustomPluginUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, pattern=r"^[a-z0-9](?:[a-z0-9.-]{0,62}[a-z0-9])?$")
    display_name: I18nInput | None = None
    description: I18nInput | None = None
    mcp_url: str | None = Field(default=None, min_length=1, max_length=2048)
    auth: AuthInput | None = None
    skill: SkillInput | None = None
    mount: Literal["main", "transport", "research"] | None = None
    timeout_s: float | None = Field(default=None, gt=0, le=120)


class PluginConnectionError(TripError):
    code = "plugin_connection_failed"
    http_status = 502


def _plugin(registry, plugin_id: str):
    manifest = registry.manifests.get(plugin_id)
    if manifest is None:
        raise NotFound("插件不存在")
    return manifest


def _requires_auth(manifest) -> bool:
    return any(server.auth_type == "token" for server in manifest.servers.values())


def _headers_for_credentials(manifest, credentials: dict[str, str] | None) -> dict[str, str]:
    if not credentials:
        return {}
    for server in manifest.servers.values():
        if server.auth_type != "token":
            continue
        bindings = manifest.auth_headers.get(server.name) or {
            "Authorization": {"field": "API_KEY", "prefix": ""},
        }
        headers = {}
        for header, binding in bindings.items():
            value = credentials.get(binding.get("field", ""))
            if value:
                headers[header] = f"{binding.get('prefix', '')}{value}"
        return headers
    return {}


def _candidate_credentials(
    manifest,
    supplied: dict[str, Any],
) -> dict[str, str]:
    allowed = set(manifest.token_fields)
    credentials = {
        key: value for key, value in supplied.items()
        if key in allowed and isinstance(value, str) and value.strip()
    }
    missing = [
        key for key, spec in manifest.token_fields.items()
        if spec.get("required", False) and not credentials.get(key)
    ]
    if missing:
        raise ValidationFailed("缺少必填授权字段", details={"fields": missing})
    return credentials


async def _test_credentials(
    manifest,
    auth_store: AuthStore,
    user_id: str,
    body: ConnectionTestBody | None,
) -> dict[str, str] | None:
    supplied = body.credentials if body is not None else None
    if supplied:
        return _candidate_credentials(manifest, supplied)
    try:
        return await auth_store.get_credentials(user_id, manifest.name)
    except Exception as exc:  # noqa: BLE001 - connection tests expose a stable domain error
        raise PluginConnectionError(_connection_failure_message(exc)) from None


def _connection_failure_message(exc: Exception) -> str:
    http_error = find_remote_http_error(exc)
    if http_error is not None and http_error.status_code in (401, 403):
        return "插件连接失败：API Key 无效或未授权"
    return "插件连接失败"


def _form_from_create(body: CustomPluginCreate) -> CustomPluginForm:
    settings = plugin_settings()
    timeout_s = body.timeout_s or settings.total_timeout_s
    return CustomPluginForm(
        name=body.name,
        display_name_zh=body.display_name.zh,
        display_name_en=body.display_name.en or body.display_name.zh,
        description_zh=body.description.zh,
        description_en=body.description.en or body.description.zh,
        mcp_url=body.mcp_url.strip(),
        auth_mode=body.auth.mode,
        token_field=body.auth.token_field,
        token_header=body.auth.header,
        token_prefix=body.auth.prefix,
        skill_description=body.skill.description,
        skill_instructions=body.skill.instructions,
        mount=body.mount,
        timeout_s=min(float(timeout_s), 120.0),
    )


def _form_from_update(existing: CustomPluginForm, body: CustomPluginUpdate) -> CustomPluginForm:
    values = asdict(existing)
    if body.name is not None:
        values["name"] = body.name
    if body.display_name is not None:
        values["display_name_zh"] = body.display_name.zh
        values["display_name_en"] = body.display_name.en or body.display_name.zh
    if body.description is not None:
        values["description_zh"] = body.description.zh
        values["description_en"] = body.description.en or body.description.zh
    if body.mcp_url is not None:
        values["mcp_url"] = body.mcp_url.strip()
    if body.auth is not None:
        values.update({
            "auth_mode": body.auth.mode,
            "token_field": body.auth.token_field,
            "token_header": body.auth.header,
            "token_prefix": body.auth.prefix,
        })
    if body.skill is not None:
        values["skill_description"] = body.skill.description
        values["skill_instructions"] = body.skill.instructions
    if body.mount is not None:
        values["mount"] = body.mount
    if body.timeout_s is not None:
        values["timeout_s"] = body.timeout_s
    return CustomPluginForm(**values)


def _custom_response(package) -> dict[str, Any]:
    config = package.config
    return {
        "id": package.name,
        "name": package.name,
        "version": package.version,
        "display_name": {"zh": config.display_name_zh, "en": config.display_name_en},
        "description": {"zh": config.description_zh, "en": config.description_en},
        "mcp_url": config.mcp_url,
        "auth": {
            "mode": config.auth_mode,
            "token_field": config.token_field if config.auth_mode == "token" else None,
            "header": config.token_header if config.auth_mode == "token" else None,
            "prefix": config.token_prefix if config.auth_mode == "token" else None,
        },
        "skill": {
            "description": config.skill_description,
            "instructions": config.skill_instructions,
        },
        "mount": config.mount,
        "timeout_s": config.timeout_s,
        "source": "user",
    }


@router.get("", dependencies=[Depends(require_csrf)])
async def list_plugins(
    user_id: Annotated[str, Depends(get_principal)],
    auth_store: Annotated[AuthStore, Depends(get_auth_store)],
    registry: Annotated[Any, Depends(get_plugin_registry)],
):
    items = []
    for manifest in sorted(registry.manifests.values(), key=lambda m: m.name):
        requires_auth = _requires_auth(manifest)
        source = "builtin" if manifest.builtin else "user"
        connected = not requires_auth
        if requires_auth:
            try:
                credentials = await auth_store.get_credentials(user_id, manifest.name)
                connected = bool(credentials)
            except CredentialStoreUnavailable:
                connected = False
        tools = [
            {"name": entry.tool, "description": entry.description}
            for entry in registry.entries.values()
            if entry.plugin == manifest.name
        ]
        installed = (
            source == "user"
            or is_required_plugin(manifest.name)
            or await auth_store.has_user_installation(user_id, manifest.name)
        )
        items.append({
            "id": manifest.name,
            "name": manifest.display_name,
            "description": manifest.description,
            "source": source,
            "builtin": manifest.builtin,
            "enabled": await auth_store.is_enabled(user_id, manifest.name),
            "required": is_required_plugin(manifest.name),
            "installed": installed,
            "connected": connected,
            "requires_auth": requires_auth,
            "token_schema": manifest.token_fields if requires_auth else None,
            "tools": tools,
            "load_error": registry.load_errors.get(manifest.name),
        })
    known = {item["id"] for item in items}
    for plugin_id, error in registry.load_errors.items():
        if plugin_id not in known:
            items.append({
                "id": plugin_id, "name": plugin_id, "description": "",
                "source": "user", "builtin": False, "enabled": False,
                "installed": True,
                "connected": False, "requires_auth": False,
                "token_schema": None, "tools": [], "load_error": error,
            })
    return {"plugins": items}


@router.post("/custom", status_code=201, dependencies=[Depends(require_csrf)])
async def create_custom_plugin(
    body: CustomPluginCreate,
    user_id: Annotated[str, Depends(get_principal)],
    registry: Annotated[Any, Depends(get_plugin_registry)],
):
    config = _form_from_create(body)
    try:
        package = await create_user_plugin(
            user_id, config, builtin_names=set(registry.manifests),
        )
    except ManifestError as exc:
        raise ValidationFailed("; ".join(exc.errors)) from None
    await get_registry_for_user(user_id, refresh=True)
    return _custom_response(package)


@router.put("/custom/{plugin_id}", dependencies=[Depends(require_csrf)])
async def edit_custom_plugin(
    plugin_id: str,
    body: CustomPluginUpdate,
    user_id: Annotated[str, Depends(get_principal)],
    auth_store: Annotated[AuthStore, Depends(get_auth_store)],
):
    package = get_user_package(user_id, plugin_id)
    try:
        updated, auth_changed = await update_user_plugin(
            user_id, plugin_id, _form_from_update(package.config, body),
        )
    except ManifestError as exc:
        raise ValidationFailed("; ".join(exc.errors)) from None
    if auth_changed:
        await auth_store.delete_credentials(user_id, plugin_id)
    purge_plugin_state(user_id, plugin_id)
    await get_registry_for_user(user_id, refresh=True)
    return _custom_response(updated)


@router.delete("/custom/{plugin_id}", dependencies=[Depends(require_csrf)])
async def delete_custom_plugin(
    plugin_id: str,
    user_id: Annotated[str, Depends(get_principal)],
    auth_store: Annotated[AuthStore, Depends(get_auth_store)],
):
    await delete_user_plugin(user_id, plugin_id)
    await auth_store.delete_credentials(user_id, plugin_id)
    await auth_store.set_enabled(user_id, plugin_id, False)
    purge_plugin_state(user_id, plugin_id)
    await get_registry_for_user(user_id, refresh=True)
    return {"id": plugin_id, "deleted": True}


@router.post("/custom/{plugin_id}/test", dependencies=[Depends(require_csrf)])
async def test_custom_plugin(
    plugin_id: str,
    user_id: Annotated[str, Depends(get_principal)],
    auth_store: Annotated[AuthStore, Depends(get_auth_store)],
    body: ConnectionTestBody | None = None,
):
    package = get_user_package(user_id, plugin_id)
    registry = await get_registry_for_user(user_id)
    manifest = _plugin(registry, plugin_id)
    credentials = await _test_credentials(manifest, auth_store, user_id, body)
    tools: list[dict[str, Any]] = []
    try:
        for server in manifest.servers.values():
            if server.type != "streamable-http":
                raise PluginConnectionError("用户插件只能是远程 MCP")
            headers = {}
            if server.auth_type == "token":
                headers = _headers_for_credentials(manifest, credentials)
                if not headers:
                    raise PluginConnectionError("请先连接插件")
            remote = await list_remote_tools(
                str(server.config["url"]),
                headers=headers,
                attempt_timeout_s=server.attempt_timeout_s,
                total_timeout_s=server.total_timeout_s,
                stateless=server.stateless,
                hedge_interval_s=server.hedge_interval_s,
                hedge_max_in_flight=server.hedge_max_in_flight,
                hedge_total_s=server.hedge_total_s,
            )
            tools.extend({
                "name": tool.name,
                "description": tool.description or tool.name,
                "input_schema": sanitize_tool_schema(tool.input_schema),
            } for tool in remote)
    except PluginConnectionError:
        raise
    except RemoteURLRejected as exc:
        raise PluginConnectionError(str(exc)) from None
    except Exception as exc:  # noqa: BLE001
        logger.warning("[plugins] %s connection test failed: %s", plugin_id, type(exc).__name__)
        raise PluginConnectionError(_connection_failure_message(exc)) from None
    record_tool_contract(user_id, plugin_id, tools)
    await get_registry_for_user(user_id, refresh=True)
    return {
        "id": plugin_id,
        "version": package.version,
        "ok": True,
        "tools": tools,
    }


@router.get("/custom/{plugin_id}/export", dependencies=[Depends(require_csrf)])
async def export_custom_plugin(
    plugin_id: str,
    user_id: Annotated[str, Depends(get_principal)],
):
    filename, payload = export_user_plugin(user_id, plugin_id)
    return Response(
        content=payload,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.put("/{plugin_id}/enabled", dependencies=[Depends(require_csrf)])
async def set_plugin_enabled(
    plugin_id: str,
    body: EnabledBody,
    user_id: Annotated[str, Depends(get_principal)],
    auth_store: Annotated[AuthStore, Depends(get_auth_store)],
    registry: Annotated[Any, Depends(get_plugin_registry)],
):
    _plugin(registry, plugin_id)
    if is_required_plugin(plugin_id) and not body.enabled:
        raise RequiredPluginCannotDisable("旅行工作区是必需功能，不能停用")
    await auth_store.set_enabled(user_id, plugin_id, body.enabled)
    return {"id": plugin_id, "enabled": body.enabled}


@router.put("/{plugin_id}/auth", dependencies=[Depends(require_csrf)])
async def set_plugin_auth(
    plugin_id: str,
    body: AuthBody,
    user_id: Annotated[str, Depends(get_principal)],
    auth_store: Annotated[AuthStore, Depends(get_auth_store)],
    registry: Annotated[Any, Depends(get_plugin_registry)],
):
    manifest = _plugin(registry, plugin_id)
    if not _requires_auth(manifest):
        raise ValidationFailed("该插件不需要授权")
    supplied = body.credentials if body.credentials is not None else body.model_extra or {}
    allowed = set(manifest.token_fields)
    unknown = set(supplied) - allowed
    if unknown:
        raise ValidationFailed("授权字段不在 token-schema 中", details={"fields": sorted(unknown)})
    credentials = {
        key: value for key, value in supplied.items()
        if key in allowed and isinstance(value, str) and value.strip()
    }
    missing = [
        key for key, spec in manifest.token_fields.items()
        if spec.get("required", False) and not credentials.get(key)
    ]
    if missing:
        raise ValidationFailed("缺少必填授权字段", details={"fields": missing})
    await auth_store.save_credentials(user_id, plugin_id, credentials)
    purge_plugin_state(user_id, plugin_id)
    return {"id": plugin_id, "connected": True}


@router.delete("/{plugin_id}/auth", dependencies=[Depends(require_csrf)])
async def delete_plugin_auth(
    plugin_id: str,
    user_id: Annotated[str, Depends(get_principal)],
    auth_store: Annotated[AuthStore, Depends(get_auth_store)],
    registry: Annotated[Any, Depends(get_plugin_registry)],
):
    _plugin(registry, plugin_id)
    AuthStore._fernet()
    await auth_store.delete_credentials(user_id, plugin_id)
    purge_plugin_state(user_id, plugin_id)
    return {"id": plugin_id, "connected": False}


@router.post("/{plugin_id}/test", dependencies=[Depends(require_csrf)])
async def test_plugin(
    plugin_id: str,
    user_id: Annotated[str, Depends(get_principal)],
    auth_store: Annotated[AuthStore, Depends(get_auth_store)],
    registry: Annotated[Any, Depends(get_plugin_registry)],
    body: ConnectionTestBody | None = None,
):
    manifest = _plugin(registry, plugin_id)
    if not manifest.builtin:
        return await test_custom_plugin(plugin_id, user_id, auth_store, body)
    if manifest.name in registry.load_errors and not manifest.servers:
        raise PluginConnectionError("插件未成功加载")
    credentials = await _test_credentials(manifest, auth_store, user_id, body)
    tools = []
    try:
        for server in manifest.servers.values():
            if server.type == "streamable-http":
                headers = {}
                if server.auth_type == "token":
                    headers = _headers_for_credentials(manifest, credentials)
                    if not headers:
                        raise PluginConnectionError("请先连接插件")
                remote = await list_remote_tools(
                    str(server.config["url"]),
                    headers=headers,
                    attempt_timeout_s=server.attempt_timeout_s,
                    total_timeout_s=server.total_timeout_s,
                    stateless=server.stateless,
                    hedge_interval_s=server.hedge_interval_s,
                    hedge_max_in_flight=server.hedge_max_in_flight,
                    hedge_total_s=server.hedge_total_s,
                )
                tools.extend({
                    "name": tool.name,
                    "description": tool.description or tool.name,
                    "input_schema": sanitize_tool_schema(tool.input_schema),
                } for tool in remote)
            else:
                tools.extend(
                    {
                        "name": entry.tool,
                        "description": entry.description,
                        "input_schema": sanitize_tool_schema(entry.input_schema),
                    }
                    for entry in registry.entries.values() if entry.plugin == plugin_id
                )
    except PluginConnectionError:
        raise
    except RemoteURLRejected as exc:
        raise PluginConnectionError(str(exc)) from None
    except Exception as exc:  # noqa: BLE001
        logger.warning("[plugins] %s connection test failed: %s", plugin_id, type(exc).__name__)
        raise PluginConnectionError(_connection_failure_message(exc)) from None
    return {"id": plugin_id, "ok": True, "tools": tools}
