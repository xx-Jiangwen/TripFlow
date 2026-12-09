#!/usr/bin/env python3
"""Minimal MCP server over stdio: newline-delimited JSON-RPC 2.0."""
import json
import sys
from datetime import datetime, timezone

PROTOCOL_VERSION = "2025-06-18"

TOOLS = [
    {
        "name": "echo",
        "description": "Return a greeting for the supplied text.",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string", "description": "Text to greet"}},
            "required": ["text"],
        },
    },
    {
        "name": "now",
        "description": "Return the current UTC time in ISO 8601 format.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def ok(msg_id, result):
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def fail(msg_id, code, message):
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def handle(msg):
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        return ok(msg_id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "hello-toolkit", "version": "1.0.0"},
        })
    if method == "ping":
        return ok(msg_id, {})
    if method == "tools/list":
        return ok(msg_id, {"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "echo":
            text = str(args.get("text", ""))
            return ok(msg_id, {"content": [{"type": "text", "text": "Hello, " + text}],
                               "isError": False})
        if name == "now":
            stamp = datetime.now(timezone.utc).isoformat()
            return ok(msg_id, {"content": [{"type": "text", "text": stamp}],
                               "isError": False})
        return fail(msg_id, -32602, "Unknown tool: " + str(name))
    if msg_id is None:
        return None
    return fail(msg_id, -32601, "Method not found: " + str(method))


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        reply = handle(msg)
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
