# hello-toolkit

WorkBuddy 桌面端插件的最小可运行示例，配套文档见 `docs/WorkBuddy插件开发技术规范.md`。

## 包含什么

| 组件 | 路径 | 说明 |
|---|---|---|
| Skill | `skills/hello-guide/SKILL.md` | 教模型何时使用示例工具、失败时如何兜底 |
| Connector | `mcp.json` + `connectors[]` | 本地 stdio MCP 服务 `hello`，提供 `echo` 与 `now` 两个工具 |
| MCP Server | `server/hello_mcp.py` | 纯 Python 标准库实现的 JSON-RPC 2.0 over stdio |
| 图标 | `ai.workbuddy/assets/icon.svg` | 插件市场展示图 |

## 运行前提

- 本机已安装 **Python 3**（`mcp.json` 的 `command` 是 `python3`）。WorkBuddy 桌面端不提供托管运行时，本地进程依赖用户机器上的解释器。
- 本示例**无需授权**（`connectors[]` 未声明 `auth`），首次使用不会弹出连接表单。需要 token 授权的改法见文档 6.9 节。

## 不装进宿主也能测 MCP Server

```bash
cd examples/hello-toolkit
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"echo","arguments":{"text":"WorkBuddy"}}}' \
  '{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"now","arguments":{}}}' \
  | python3 server/hello_mcp.py
```

## 校验、注册、安装

```bash
export SKILL_DIR="/Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/resources/plugins/workbuddy-builtin/skills/plugin-creator/scripts"
export LOCAL_MKT="$HOME/.workbuddy/plugins/marketplaces/workbuddy-plugins-local"

mkdir -p "$LOCAL_MKT"
cp -R examples/hello-toolkit "$LOCAL_MKT/"
python3 "$SKILL_DIR/validate_plugin.py" "$LOCAL_MKT/hello-toolkit"
python3 "$SKILL_DIR/register_plugin.py"   "$LOCAL_MKT/hello-toolkit"
```

然后在 WorkBuddy 客户端的插件管理页安装并启用。说一句「测试一下示例插件」即可验证技能是否被触发。

## 版本

`1.0.0`。任何修改后必须提升 `plugin.json` 的 `version` 并重新执行校验与注册，否则更新不会生效。
