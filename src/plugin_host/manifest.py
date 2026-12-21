"""Plugin package parsing and validation (design §4).

A package is a WorkBuddy desktop "A-type" plugin directory plus an optional
``ai.TripFlow/plugin.json`` with TripFlow-only extensions.  The WB part is
validated against the same strict whitelists as WB's ``validate_plugin.py``
(spec §3 / §7.1), so a package accepted here is also loadable by WB; the
TripFlow extension lives in its own directory because WB rejects unknown keys
inside ``plugin.json``.

All problems are collected and raised together in one ``ManifestError`` so a
broken package reports every reason at once instead of one per reload.
"""

from __future__ import annotations

import hashlib
import json
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

PLUGIN_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
MCP_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json"
MANIFEST_DIRS = (".codebuddy-plugin", ".workbuddy-plugin", ".claude-plugin")

RENDERERS = frozenset({
    "markdown", "flight-list", "hotel-list", "poi-list", "itinerary", "route-compare",
})
MOUNTS = frozenset({"main", "transport", "research"})
SUMMARY_STRATEGIES = frozenset({"count", "text"})
DEFAULT_TIMEOUT_S = 30.0
MAX_TIMEOUT_S = 120.0
DEFAULT_ATTEMPT_TIMEOUT_S = 12.0
DEFAULT_TOTAL_TIMEOUT_S = 45.0
MAX_ATTEMPT_TIMEOUT_S = 120.0
MAX_TOTAL_TIMEOUT_S = 300.0
DEFAULT_HEDGE_INTERVAL_S = 9.0
DEFAULT_HEDGE_MAX_IN_FLIGHT = 4
DEFAULT_HEDGE_TOTAL_S = 45.0
MAX_HEDGE_TOTAL_S = 300.0
SKILL_RESOURCE_SUFFIXES = frozenset({
    ".md", ".txt", ".json", ".yaml", ".yml", ".csv", ".py", ".sh", ".sql",
})
SKILL_RESOURCE_MAX_BYTES = 256 * 1024
SKILL_RESOURCE_MAX_FILES = 50

_NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,62}[a-z0-9])?$")
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+([-+][0-9A-Za-z.-]+)?$")
_SERVER_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_FIELD_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_TOP_KEYS = {"$schema", "name", "version", "description", "author", "homepage",
             "repository", "license", "keywords", "extensions"}
_WB_KEYS = {"schemaVersion", "display", "auth", "setup", "policy", "connectors"}
_DISPLAY_KEYS = {"displayName", "description"}
# WB §3.9: the previous generation of display fields. Read for the display name
# only (design §4.3) and reported as a warning, never as an error.
_LEGACY_DISPLAY_KEYS = {"name_zh", "name_en", "description_zh", "description_en", "examples"}
_CONNECTOR_KEYS = {"id", "name", "displayName", "description", "provider", "auth",
                   "minWorkbuddyVersion", "maxWorkbuddyVersion"}
_SETUP_SERVER_KEYS = {"auth", "preAuth", "needsInjectPOI"}
_POLICY_KEYS = {"minWorkbuddyVersion", "maxWorkbuddyVersion", "visible_in"}
_PLUGIN_AUTH_KEYS = {"mode", "provider_id"}
_STDIO_KEYS = {"type", "command", "args", "env", "cwd"}
_REMOTE_KEYS = {"type", "url", "headers"}
_SENSITIVE_HEADERS = {"authorization", "x-api-key", "cookie", "proxy-authorization", "api-key"}
_FORBIDDEN_INJECT_HEADERS = {"host", "content-length", "connection"}
_TOKEN_SCHEMA_KEYS = {"title", "title_en", "description", "description_en", "docUrl",
                      "docLabel", "fields"}
_TOKEN_FIELD_KEYS = {"key", "label", "label_en", "type", "required", "placeholder",
                     "placeholder_en", "description", "description_en", "defaultValue"}
_TF_KEYS = {"schemaVersion", "mount", "dataClass", "inProcess", "servers", "tools"}
_TF_SERVER_KEYS = {
    "timeoutS", "attemptTimeoutS", "totalTimeoutS", "stateless", "hedge",
}
_TF_HEDGE_KEYS = {"intervalS", "maxInFlight", "totalS"}
_TF_TOOL_KEYS = {
    "renderer", "extract", "confirm", "summary", "displayName", "idempotent",
    "cache", "inputSchema", "description",
}
_TF_CACHE_KEYS = {"ttlS"}


class ManifestError(ValueError):
    """The package is invalid. ``errors`` lists every problem found."""

    def __init__(self, plugin: str, errors: list[str]):
        self.plugin = plugin
        self.errors = errors
        super().__init__(f"{plugin}: " + "; ".join(errors))


@dataclass(frozen=True)
class ToolSpec:
    renderer: str = "markdown"
    summary: str = "text"
    extract: str | None = None
    confirm: bool = False
    display_name: str | None = None
    idempotent: bool = False
    cache_ttl_s: float | None = None
    input_schema: dict[str, Any] = field(default_factory=dict)
    description: str = ""


@dataclass(frozen=True)
class ServerSpec:
    name: str
    type: str
    config: dict[str, Any]
    timeout_s: float = DEFAULT_TIMEOUT_S
    attempt_timeout_s: float = DEFAULT_ATTEMPT_TIMEOUT_S
    total_timeout_s: float = DEFAULT_TOTAL_TIMEOUT_S
    stateless: bool = False
    hedge_interval_s: float = DEFAULT_HEDGE_INTERVAL_S
    hedge_max_in_flight: int = DEFAULT_HEDGE_MAX_IN_FLIGHT
    hedge_total_s: float = DEFAULT_HEDGE_TOTAL_S
    in_process: str | None = None      # "module:attr" or "./file.py:attr"
    auth_type: str | None = None       # None | "token"


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    body: str
    root: Path | None = None
    resources: tuple[str, ...] = ()


@dataclass
class PluginManifest:
    name: str
    version: str
    root: Path
    display_name: str
    description: str
    mounts: tuple[str, ...]
    data_class: str
    servers: dict[str, ServerSpec]
    tools: dict[str, ToolSpec]
    skills: list[Skill]
    builtin: bool
    token_fields: dict[str, dict[str, Any]] = field(default_factory=dict)
    auth_headers: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def demo(self) -> bool:
        return self.data_class == "demo"

    def tool_spec(self, tool: str) -> ToolSpec:
        return self.tools.get(tool, ToolSpec())


def tool_name(plugin: str, tool: str) -> str:
    """Model-facing tool name ``<plugin>__<tool>`` (design §5.3).

    Characters outside ``[A-Za-z0-9_]`` become ``_``; names longer than the
    OpenAI limit of 64 are cut to 59 chars plus ``_`` and a 4-hex hash of the
    *unsanitised* pair so two long names differing only in the tail stay distinct.
    """
    raw = re.sub(r"[^A-Za-z0-9_]", "_", f"{plugin}__{tool}")
    if len(raw) <= 64:
        return raw
    digest = hashlib.sha1(f"{plugin}\x00{tool}".encode()).hexdigest()[:4]
    return f"{raw[:59]}_{digest}"


def find_manifest_file(root: Path) -> Path | None:
    for alias in MANIFEST_DIRS:
        candidate = root / alias / "plugin.json"
        if candidate.is_file():
            return candidate
    return None


def _read_json(path: Path, errors: list[str]) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        errors.append(f"缺少 {path.name}")
    except (ValueError, UnicodeDecodeError) as exc:
        errors.append(f"{path.name} 不是合法 JSON: {exc}")
    return None


def _check_keys(obj: Any, allowed: set[str], where: str, errors: list[str]) -> bool:
    if not isinstance(obj, dict):
        errors.append(f"{where} 必须是对象")
        return False
    extra = sorted(set(obj) - allowed)
    if extra:
        errors.append(f"{where} 不允许字段 {extra}")
    return True


def _check_i18n(obj: Any, where: str, errors: list[str], required: bool = False) -> None:
    if obj is None:
        if required:
            errors.append(f"{where} 必填")
        return
    if not isinstance(obj, dict):
        errors.append(f"{where} 必须是 {{zh,en}} 对象")
        return
    extra = sorted(set(obj) - {"zh", "en"})
    if extra:
        errors.append(f"{where} 只允许 zh/en，出现 {extra}")
    if required and not any(isinstance(obj.get(k), str) and obj.get(k).strip() for k in ("zh", "en")):
        errors.append(f"{where} 缺少有效的 zh/en")


def _validate_url(url: Any, where: str, errors: list[str]) -> None:
    from urllib.parse import urlparse

    if not isinstance(url, str) or not url:
        errors.append(f"{where}.url 必填")
        return
    if any(ch in url for ch in (" ", "\\", "#")):
        errors.append(f"{where}.url 不得包含空格、反斜杠或 #")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        errors.append(f"{where}.url 必须是 http(s)")
    if parsed.username or parsed.password:
        errors.append(f"{where}.url 不得包含账号密码")
    host = parsed.hostname or ""
    if parsed.scheme == "http" and not (host == "localhost" or host.startswith("127.")):
        errors.append(f"{where}.url 非 localhost 必须使用 HTTPS")


def _parse_frontmatter(text: str) -> tuple[dict, str] | None:
    if not text.startswith("---"):
        return None
    parts = text.split("---", 2)
    if len(parts) < 3:
        return None
    try:
        meta = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError:
        return None
    return (meta if isinstance(meta, dict) else {}), parts[2].strip()


def _load_skill_resources(folder: Path) -> tuple[str, ...]:
    try:
        paths = list(folder.rglob("*"))
    except OSError:
        return ()
    resources: list[str] = []
    for path in sorted(
        paths, key=lambda item: item.relative_to(folder).as_posix(),
    ):
        relative = path.relative_to(folder)
        if relative.as_posix() == "SKILL.md":
            continue
        if any(part.startswith(".") for part in relative.parts):
            continue
        if path.suffix.lower() not in SKILL_RESOURCE_SUFFIXES:
            continue
        try:
            info = path.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_size > SKILL_RESOURCE_MAX_BYTES
            ):
                continue
            path.read_bytes()
        except OSError:
            continue
        resources.append(relative.as_posix())
        if len(resources) == SKILL_RESOURCE_MAX_FILES:
            break
    return tuple(resources)


def _load_skills(root: Path, errors: list[str], warnings: list[str]) -> list[Skill]:
    skills: list[Skill] = []
    base = root / "skills"
    if not base.is_dir():
        return skills
    for folder in sorted(p for p in base.iterdir() if p.is_dir()):
        path = folder / "SKILL.md"
        if not path.is_file():
            errors.append(f"skills/{folder.name} 缺少 SKILL.md")
            continue
        parsed = _parse_frontmatter(path.read_text(encoding="utf-8"))
        if parsed is None:
            errors.append(f"skills/{folder.name}/SKILL.md 缺少 YAML frontmatter")
            continue
        meta, body = parsed
        name, desc = meta.get("name"), meta.get("description")
        if not isinstance(name, str) or not name.strip():
            errors.append(f"skills/{folder.name}/SKILL.md 缺少 name")
            continue
        if not isinstance(desc, str) or not desc.strip():
            errors.append(f"skills/{folder.name}/SKILL.md 的 description 为空")
            continue
        if name != folder.name:
            warnings.append(f"技能 name {name!r} 与目录名 {folder.name!r} 不一致")
        if "[TODO" in body or "[TODO" in desc:
            errors.append(f"skills/{folder.name}/SKILL.md 残留 [TODO]")
        skills.append(Skill(
            name=name,
            description=desc.strip(),
            body=body,
            root=folder,
            resources=_load_skill_resources(folder),
        ))
    return skills


def _validate_token_schema(root: Path, errors: list[str]) -> dict[str, dict] | None:
    path = root / "ai.workbuddy" / "token-schema.json"
    if not path.is_file():
        errors.append("token 授权缺少 ai.workbuddy/token-schema.json")
        return None
    schema = _read_json(path, errors)
    if not _check_keys(schema, _TOKEN_SCHEMA_KEYS, "token-schema.json", errors):
        return None
    fields = schema.get("fields")
    if not isinstance(fields, list) or not fields:
        errors.append("token-schema.json 的 fields 必须是非空数组")
        return None
    out: dict[str, dict] = {}
    for i, item in enumerate(fields):
        where = f"token-schema.fields[{i}]"
        if not _check_keys(item, _TOKEN_FIELD_KEYS, where, errors):
            continue
        key = item.get("key")
        if not isinstance(key, str) or not _FIELD_KEY_RE.match(key):
            errors.append(f"{where}.key 非法")
            continue
        if key in out:
            errors.append(f"{where}.key 重复: {key}")
        if not item.get("label"):
            errors.append(f"{where} 缺少 label")
        if item.get("type") not in ("text", "password"):
            errors.append(f"{where}.type 只能是 text/password")
        if item.get("type") == "password" and "defaultValue" in item:
            errors.append(f"{where} password 字段不能有 defaultValue")
        out[key] = item
    return out


def _validate_wb(root: Path, base: Any, errors: list[str], warnings: list[str]) -> tuple[str, str, dict, dict]:
    """Validate plugin.json; return (display_name, description, connectors_by_name, setup)."""
    display_name, description = root.name, ""
    if not _check_keys(base, _TOP_KEYS, "plugin.json", errors):
        return display_name, description, {}, {}
    if base.get("$schema") != PLUGIN_SCHEMA:
        errors.append("plugin.json 的 $schema 不匹配")
    name = base.get("name")
    if not isinstance(name, str) or not _NAME_RE.match(name):
        errors.append("plugin.json 的 name 非法")
    elif name != root.name:
        errors.append(f"plugin.json 的 name {name!r} 必须等于目录名 {root.name!r}")
    if not isinstance(base.get("version"), str) or not _SEMVER_RE.match(base["version"]):
        errors.append("plugin.json 的 version 不是语义化版本")
    description = base.get("description") if isinstance(base.get("description"), str) else ""
    if not description.strip():
        errors.append("plugin.json 的 description 不能为空")
    author = base.get("author")
    if author is not None and (not isinstance(author, dict) or set(author) - {"name", "email", "url"}
                               or not all(isinstance(v, str) for v in author.values())):
        errors.append("plugin.json 的 author 格式错误")
    kw = base.get("keywords")
    if kw is not None and (not isinstance(kw, list) or not all(isinstance(k, str) for k in kw)):
        errors.append("plugin.json 的 keywords 必须是字符串数组")
    for key in ("homepage", "repository", "license"):
        if key in base and not isinstance(base[key], str):
            errors.append(f"plugin.json 的 {key} 必须是字符串")
    if "[TODO" in json.dumps(base, ensure_ascii=False):
        errors.append("plugin.json 残留 [TODO")

    ext = base.get("extensions")
    if not isinstance(ext, dict) or "ai.workbuddy" not in ext:
        errors.append('缺少 extensions["ai.workbuddy"]')
        return display_name, description, {}, {}
    _check_keys(ext, {"ai.workbuddy"}, "extensions", errors)
    wb = ext["ai.workbuddy"]
    if not _check_keys(wb, _WB_KEYS, "ai.workbuddy", errors):
        return display_name, description, {}, {}
    if wb.get("schemaVersion") != "1.0.0":
        errors.append("ai.workbuddy.schemaVersion 必须是 1.0.0")

    display = wb.get("display")
    if not isinstance(display, dict):
        errors.append("ai.workbuddy.display 必填")
    else:
        legacy = set(display) & _LEGACY_DISPLAY_KEYS
        if legacy:
            warnings.append(f"display 使用旧版字段 {sorted(legacy)}，仅读取展示名")
        _check_keys(display, _DISPLAY_KEYS | _LEGACY_DISPLAY_KEYS, "display", errors)
        if "displayName" in display or not legacy:
            _check_i18n(display.get("displayName"), "display.displayName", errors, required=True)
        _check_i18n(display.get("description"), "display.description", errors)
        dn = display.get("displayName") if isinstance(display.get("displayName"), dict) else {}
        display_name = dn.get("zh") or dn.get("en") or display.get("name_zh") or display.get("name_en") or display_name

    if "policy" in wb:
        _check_keys(wb["policy"], _POLICY_KEYS, "policy", errors)
    if "auth" in wb:
        _check_keys(wb["auth"], _PLUGIN_AUTH_KEYS, "ai.workbuddy.auth", errors)

    connectors: dict[str, dict] = {}
    seen_ids: set[str] = set()
    raw_connectors = wb.get("connectors", [])
    if not isinstance(raw_connectors, list):
        errors.append("connectors 必须是数组")
        raw_connectors = []
    for i, conn in enumerate(raw_connectors):
        where = f"connectors[{i}]"
        if not _check_keys(conn, _CONNECTOR_KEYS, where, errors):
            continue
        cid, cname = conn.get("id"), conn.get("name")
        for label, value, seen in (("id", cid, seen_ids), ("name", cname, connectors)):
            if not isinstance(value, str) or not value or value != value.strip():
                errors.append(f"{where}.{label} 为空或含首尾空白")
            elif value in seen:
                errors.append(f"{where}.{label} 重复: {value}")
        if isinstance(cid, str):
            seen_ids.add(cid)
        _check_i18n(conn.get("displayName"), f"{where}.displayName", errors)
        _check_i18n(conn.get("description"), f"{where}.description", errors)
        if "displayName" not in conn or "provider" not in conn:
            warnings.append(f"{where} 缺少 displayName 或 provider")
        auth = conn.get("auth")
        if auth is not None:
            if not _check_keys(auth, {"type"}, f"{where}.auth", errors):
                pass
            elif auth.get("type") == "server-side":
                errors.append(f"{where}: 不支持 server-side 授权")
            elif auth.get("type") != "token":
                errors.append(f"{where}.auth.type 只能是 token")
        if isinstance(cname, str):
            connectors[cname] = conn

    setup = wb.get("setup", {})
    if setup:
        _check_keys(setup, {"mcpServers"}, "setup", errors)
    return display_name, description, connectors, (setup.get("mcpServers") or {}) if isinstance(setup, dict) else {}


def _validate_mcp(root: Path, connectors: dict, setup: dict, errors: list[str],
                  builtin: bool) -> dict[str, dict]:
    path = root / "mcp.json"
    if not path.exists():
        if (root / ".mcp.json").exists():
            errors.append("Rename .mcp.json to mcp.json")
        if connectors:
            errors.append("connectors 声明了服务但缺少 mcp.json")
        return {}
    mcp = _read_json(path, errors)
    if not _check_keys(mcp, {"$schema", "mcpServers"}, "mcp.json", errors):
        return {}
    if mcp.get("$schema") != MCP_SCHEMA:
        errors.append("mcp.json 的 $schema 不匹配")
    servers = mcp.get("mcpServers")
    if not isinstance(servers, dict):
        errors.append("mcp.json 的 mcpServers 必须是对象")
        return {}
    good: dict[str, dict] = {}
    for sname, cfg in servers.items():
        where = f"mcpServers.{sname}"
        if not _SERVER_RE.match(sname):
            errors.append(f"{where}: 服务名非法")
        if not isinstance(cfg, dict):
            errors.append(f"{where} 必须是对象")
            continue
        stype = cfg.get("type")
        if stype == "stdio":
            _check_keys(cfg, _STDIO_KEYS, where, errors)
            if not builtin:
                errors.append(f"{where}: 用户插件不允许 stdio 服务")
            cmd = cfg.get("command")
            if not isinstance(cmd, str) or not cmd or " " in cmd or cmd.startswith("/") or ".." in cmd:
                errors.append(f"{where}.command 必须是单个可执行文件名或包内 ./ 路径")
            args = cfg.get("args", [])
            if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
                errors.append(f"{where}.args 必须是字符串数组")
            env = cfg.get("env", {})
            if not isinstance(env, dict) or set(env) & {"PLUGIN_ROOT", "PLUGIN_DATA"}:
                errors.append(f"{where}.env 不能使用保留名 PLUGIN_ROOT/PLUGIN_DATA")
            cwd = cfg.get("cwd")
            if cwd is not None and (not isinstance(cwd, str) or ".." in cwd or not cwd.startswith(("./", "${PLUGIN_ROOT}", "${PLUGIN_DATA}"))):
                errors.append(f"{where}.cwd 前缀非法或越界")
        elif stype in ("streamable-http", "sse"):
            _check_keys(cfg, _REMOTE_KEYS, where, errors)
            _validate_url(cfg.get("url"), where, errors)
            headers = cfg.get("headers", {})
            if not isinstance(headers, dict):
                errors.append(f"{where}.headers 必须是对象")
                headers = {}
            for hname, hval in headers.items():
                if hname.lower() in _SENSITIVE_HEADERS and hval:
                    errors.append(f"{where}.headers 不得包含非空敏感头 {hname}")
        elif stype == "http":
            errors.append(f'{where}.type 不能是 "http"，应为 streamable-http')
            continue
        else:
            errors.append(f"{where}.type 缺失或非法")
            continue
        good[sname] = cfg

    # Bidirectional connector binding (WB §3.3).
    for sname in servers:
        if sname not in connectors:
            errors.append(f"mcp 服务 {sname} 未在 connectors[] 声明")
    for cname in connectors:
        if cname not in servers:
            errors.append(f"connectors[].name={cname} 没有对应的 mcp 服务（不支持引用开放平台连接器）")
    for sname in setup:
        if sname not in servers:
            errors.append(f"setup.mcpServers.{sname} 不是 mcp.json 中的服务")
        else:
            _check_keys(setup[sname], _SETUP_SERVER_KEYS, f"setup.mcpServers.{sname}", errors)

    token_fields: dict[str, dict] | None = None
    for sname, cfg in good.items():
        conn = connectors.get(sname) or {}
        if (conn.get("auth") or {}).get("type") != "token":
            continue
        if token_fields is None:
            token_fields = _validate_token_schema(root, errors) or {}
        if cfg["type"] == "stdio":
            env = cfg.get("env") or {}
            for key, spec in token_fields.items():
                if key not in env:
                    errors.append(f"mcpServers.{sname}.env 缺少 token 字段 {key} 的同名占位")
                elif spec.get("type") == "password" and env[key]:
                    errors.append(f"mcpServers.{sname}.env 的 password 占位 {key} 必须为空")
        else:
            auth = (setup.get(sname) or {}).get("auth")
            if not isinstance(auth, dict):
                errors.append(f"远程 token 服务 {sname} 缺少 setup.mcpServers.{sname}.auth")
                continue
            if auth.get("type") != "token" or auth.get("schema") != "./ai.workbuddy/token-schema.json":
                errors.append(f"setup.mcpServers.{sname}.auth 的 type/schema 不符")
            mcp_headers = {h.lower() for h in (cfg.get("headers") or {})}
            for hname, bind in (auth.get("headers") or {}).items():
                if hname.lower() in _FORBIDDEN_INJECT_HEADERS:
                    errors.append(f"setup.mcpServers.{sname}.auth.headers 禁用头名 {hname}")
                if hname.lower() in mcp_headers:
                    errors.append(f"setup.mcpServers.{sname}.auth.headers 与 mcp.json headers 重名 {hname}")
                if not isinstance(bind, dict) or bind.get("field") not in token_fields:
                    errors.append(f"setup.mcpServers.{sname}.auth.headers.{hname}.field 不在表单中")
    return good


def _validate_tripflow(root: Path, servers: dict[str, dict], errors: list[str], builtin: bool) -> dict:
    path = root / "ai.TripFlow" / "plugin.json"
    if not path.exists():
        return {"mount": ["main"], "dataClass": "real"}
    ext = _read_json(path, errors)
    if not _check_keys(ext, _TF_KEYS, "ai.TripFlow/plugin.json", errors):
        return {"mount": ["main"], "dataClass": "real"}
    if ext.get("schemaVersion", "1.0.0") != "1.0.0":
        errors.append("ai.TripFlow.schemaVersion 必须是 1.0.0")
    mount = ext.get("mount")
    if not isinstance(mount, list) or not mount or not all(isinstance(m, str) for m in mount):
        errors.append("ai.TripFlow.mount 必填且为非空字符串数组")
    elif set(mount) - MOUNTS:
        errors.append(f"ai.TripFlow.mount 含未知 Agent {sorted(set(mount) - MOUNTS)}")
    data_class = ext.get("dataClass", "real")
    if data_class not in ("real", "demo"):
        errors.append("ai.TripFlow.dataClass 只能是 real/demo")
    elif not builtin and data_class != "real":
        errors.append("用户插件的 dataClass 只能由宿主固定为 real")
    in_process = ext.get("inProcess", {})
    if in_process:
        if not builtin:
            errors.append("ai.TripFlow.inProcess 仅内置插件可用")
        if not isinstance(in_process, dict):
            errors.append("ai.TripFlow.inProcess 必须是对象")
        else:
            for sname, ref in in_process.items():
                if sname not in servers:
                    errors.append(f"ai.TripFlow.inProcess.{sname} 不是 mcp.json 中的服务")
                if not isinstance(ref, str) or ref.count(":") != 1 or not all(ref.split(":")):
                    errors.append(f"ai.TripFlow.inProcess.{sname} 必须是 module:attr 或 ./file.py:attr")
                elif ref.startswith("./"):
                    target = (root / ref.split(":")[0]).resolve()
                    if root.resolve() not in target.parents:
                        errors.append(f"ai.TripFlow.inProcess.{sname} 越出插件目录")
    for sname, cfg in (ext.get("servers") or {}).items():
        where = f"ai.TripFlow.servers.{sname}"
        if sname not in servers:
            errors.append(f"{where} 不是 mcp.json 中的服务")
        if not _check_keys(cfg, _TF_SERVER_KEYS, where, errors):
            continue
        t = cfg.get("timeoutS", DEFAULT_TIMEOUT_S)
        if isinstance(t, bool) or not isinstance(t, (int, float)) or not 0 < t <= MAX_TIMEOUT_S:
            errors.append(f"{where}.timeoutS 必须在 (0, {MAX_TIMEOUT_S:g}] 内")
        attempt = cfg.get("attemptTimeoutS", DEFAULT_ATTEMPT_TIMEOUT_S)
        total = cfg.get("totalTimeoutS", DEFAULT_TOTAL_TIMEOUT_S)
        if (isinstance(attempt, bool) or not isinstance(attempt, (int, float))
                or not 0 < attempt <= MAX_ATTEMPT_TIMEOUT_S):
            errors.append(
                f"{where}.attemptTimeoutS 必须在 (0, {MAX_ATTEMPT_TIMEOUT_S:g}] 内"
            )
        if (isinstance(total, bool) or not isinstance(total, (int, float))
                or not 0 < total <= MAX_TOTAL_TIMEOUT_S):
            errors.append(
                f"{where}.totalTimeoutS 必须在 (0, {MAX_TOTAL_TIMEOUT_S:g}] 内"
            )
        if (not isinstance(attempt, bool) and isinstance(attempt, (int, float))
                and not isinstance(total, bool) and isinstance(total, (int, float))
                and total < attempt):
            errors.append(f"{where}.totalTimeoutS 不能小于 attemptTimeoutS")
        stateless = cfg.get("stateless", False)
        if not isinstance(stateless, bool):
            errors.append(f"{where}.stateless 必须是布尔")
        hedge = cfg.get("hedge")
        if hedge is not None:
            hedge_where = f"{where}.hedge"
            if not stateless:
                errors.append(f"{hedge_where} 只在 stateless=true 时可用")
            if not _check_keys(hedge, _TF_HEDGE_KEYS, hedge_where, errors):
                continue
            interval = hedge.get("intervalS", DEFAULT_HEDGE_INTERVAL_S)
            max_in_flight = hedge.get("maxInFlight", DEFAULT_HEDGE_MAX_IN_FLIGHT)
            hedge_total = hedge.get("totalS", DEFAULT_HEDGE_TOTAL_S)
            if (isinstance(interval, bool) or not isinstance(interval, (int, float))
                    or not 0 < interval <= MAX_HEDGE_TOTAL_S):
                errors.append(f"{hedge_where}.intervalS 必须在 (0, {MAX_HEDGE_TOTAL_S:g}] 内")
            if (isinstance(max_in_flight, bool) or not isinstance(max_in_flight, int)
                    or not 1 <= max_in_flight <= DEFAULT_HEDGE_MAX_IN_FLIGHT):
                errors.append(f"{hedge_where}.maxInFlight 必须在 1–4 内")
            if (isinstance(hedge_total, bool) or not isinstance(hedge_total, (int, float))
                    or not 0 < hedge_total <= MAX_HEDGE_TOTAL_S):
                errors.append(f"{hedge_where}.totalS 必须在 (0, {MAX_HEDGE_TOTAL_S:g}] 内")
            if (not isinstance(interval, bool) and isinstance(interval, (int, float))
                    and not isinstance(hedge_total, bool)
                    and isinstance(hedge_total, (int, float))
                    and hedge_total < interval):
                errors.append(f"{hedge_where}.totalS 不能小于 intervalS")
    for tname, spec in (ext.get("tools") or {}).items():
        where = f"ai.TripFlow.tools.{tname}"
        if not _check_keys(spec, _TF_TOOL_KEYS, where, errors):
            continue
        renderer = spec.get("renderer", "markdown")
        if renderer not in RENDERERS:
            errors.append(f"{where}.renderer 不在内置 renderer 表内")
        elif not builtin and renderer != "markdown":
            errors.append(f"{where}.renderer 用户插件只能使用 markdown")
        if spec.get("summary", "text") not in SUMMARY_STRATEGIES:
            errors.append(f"{where}.summary 只能是 count/text")
        if not isinstance(spec.get("confirm", False), bool):
            errors.append(f"{where}.confirm 必须是布尔")
        if not isinstance(spec.get("idempotent", False), bool):
            errors.append(f"{where}.idempotent 必须是布尔")
        cache = spec.get("cache")
        if cache is not None:
            cache_where = f"{where}.cache"
            if not spec.get("idempotent", False):
                errors.append(f"{cache_where} 只允许 idempotent=true 的工具")
            if not _check_keys(cache, _TF_CACHE_KEYS, cache_where, errors):
                continue
            ttl = cache.get("ttlS")
            if (isinstance(ttl, bool) or not isinstance(ttl, (int, float))
                    or not 0 < ttl <= 7 * 24 * 3600):
                errors.append(f"{cache_where}.ttlS 必须在 (0, 604800] 内")
        if "extract" in spec and not isinstance(spec["extract"], str):
            errors.append(f"{where}.extract 必须是字符串")
        if "description" in spec and not isinstance(spec["description"], str):
            errors.append(f"{where}.description 必须是字符串")
        input_schema = spec.get("inputSchema")
        if input_schema is not None:
            if not isinstance(input_schema, dict):
                errors.append(f"{where}.inputSchema 必须是 JSON Schema 对象")
            else:
                if input_schema.get("type", "object") != "object":
                    errors.append(f"{where}.inputSchema.type 必须是 object")
                properties = input_schema.get("properties", {})
                if not isinstance(properties, dict):
                    errors.append(f"{where}.inputSchema.properties 必须是对象")
                required = input_schema.get("required", [])
                if (not isinstance(required, list)
                        or not all(isinstance(item, str) for item in required)):
                    errors.append(f"{where}.inputSchema.required 必须是字符串数组")
    return ext


def load_manifest(path: str | Path, *, builtin: bool = False) -> PluginManifest:
    """Parse and validate one package directory. Raises ``ManifestError``."""
    root = Path(path)
    errors: list[str] = []
    warnings: list[str] = []
    file = find_manifest_file(root)
    if file is None:
        raise ManifestError(root.name, ["找不到 .codebuddy-plugin/.workbuddy-plugin/.claude-plugin 下的 plugin.json"])
    base = _read_json(file, errors)
    if base is None:
        raise ManifestError(root.name, errors)
    display_name, description, connectors, setup = _validate_wb(root, base, errors, warnings)
    servers = _validate_mcp(root, connectors, setup, errors, builtin)
    skills = _load_skills(root, errors, warnings)
    ext = _validate_tripflow(root, servers, errors, builtin)
    if not skills and not servers and not (root / "ai.workbuddy" / "cli.json").exists():
        errors.append("技能 + 连接器 + CLI 总数为 0")
    if not (root / "ai.workbuddy" / "assets" / "icon.svg").exists() and not (root / "ai.workbuddy" / "assets" / "icon.png").exists():
        warnings.append("缺少 ai.workbuddy/assets/icon.svg|png")
    if errors:
        raise ManifestError(root.name, errors)

    tf_servers = ext.get("servers") or {}
    in_process = ext.get("inProcess") or {}
    server_specs = {
        sname: _server_spec(sname, cfg, tf_servers.get(sname) or {}, in_process,
                            connectors)
        for sname, cfg in servers.items()
    }
    tools = {
        tname: ToolSpec(renderer=spec.get("renderer", "markdown"), summary=spec.get("summary", "text"),
                        extract=spec.get("extract"), confirm=bool(spec.get("confirm", False)),
                        display_name=spec.get("displayName"),
                        idempotent=bool(spec.get("idempotent", False)),
                        cache_ttl_s=(
                            float(spec["cache"]["ttlS"])
                            if isinstance(spec.get("cache"), dict)
                            and "ttlS" in spec["cache"] else None
                        ),
                        input_schema=dict(spec.get("inputSchema") or {}),
                        description=spec.get("description", ""))
        for tname, spec in (ext.get("tools") or {}).items()
    }
    return PluginManifest(
        name=base["name"], version=base["version"], root=root, display_name=display_name,
        description=description, mounts=tuple(ext.get("mount") or ["main"]),
        data_class=ext.get("dataClass", "real"), servers=server_specs, tools=tools,
        skills=skills, builtin=builtin,
        token_fields=_validate_token_schema(root, []) or {},
        auth_headers={
            sname: dict((((bindings or {}).get("auth") or {}).get("headers")) or {})
            for sname, bindings in setup.items()
            if isinstance(bindings, dict)
        },
        warnings=warnings,
    )


def _server_spec(name: str, cfg: dict[str, Any], tripflow: dict[str, Any],
                 in_process: dict[str, Any], connectors: dict[str, Any]) -> ServerSpec:
    hedge = tripflow.get("hedge") or {}
    return ServerSpec(
        name=name,
        type=cfg["type"],
        config=cfg,
        timeout_s=float(tripflow.get("timeoutS", DEFAULT_TIMEOUT_S)),
        attempt_timeout_s=float(
            tripflow.get("attemptTimeoutS", DEFAULT_ATTEMPT_TIMEOUT_S)
        ),
        total_timeout_s=float(
            tripflow.get("totalTimeoutS", DEFAULT_TOTAL_TIMEOUT_S)
        ),
        stateless=bool(tripflow.get("stateless", False)),
        hedge_interval_s=float(
            hedge.get("intervalS", DEFAULT_HEDGE_INTERVAL_S)
        ),
        hedge_max_in_flight=int(
            hedge.get("maxInFlight", DEFAULT_HEDGE_MAX_IN_FLIGHT)
        ),
        hedge_total_s=float(
            hedge.get("totalS", DEFAULT_HEDGE_TOTAL_S)
        ),
        in_process=in_process.get(name),
        auth_type=((connectors.get(name) or {}).get("auth") or {}).get("type"),
    )
