"""Shared fakes for the agent / plugin-host tests: scripted LLM, plugin package builder,
in-memory conversation store, SSE parsing."""

from __future__ import annotations

import copy
import json
import textwrap
import uuid
from datetime import date
from pathlib import Path
from typing import Any

from src.llm import LLMResponse, ToolCall
from src.trips.errors import NotFound

PLUGIN_JSON = {
    "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
    "name": "PLACEHOLDER",
    "version": "1.0.0",
    "description": "测试插件",
    "extensions": {"ai.workbuddy": {
        "schemaVersion": "1.0.0",
        "display": {"displayName": {"zh": "测试插件", "en": "Test"}, "description": {"zh": "测试", "en": "test"}},
        "connectors": [{"id": "PLACEHOLDER.svc", "name": "svc", "displayName": {"zh": "服务", "en": "svc"},
                        "provider": "test"}],
    }},
}
MCP_JSON = {"$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
            "mcpServers": {"svc": {"type": "stdio", "command": "python3", "args": ["./server.py"]}}}


def write_plugin(root: Path, name: str, *, server_code: str | None = None, tripflow: dict | None = None,
                 plugin_json: dict | None = None, mcp_json: dict | None = None,
                 extra_files: dict[str, str] | None = None) -> Path:
    """Write a WB-format package ``root/name``. ``server_code`` becomes ./server.py."""
    folder = root / name
    (folder / ".codebuddy-plugin").mkdir(parents=True, exist_ok=True)
    pj = copy.deepcopy(plugin_json or PLUGIN_JSON)
    if pj.get("name") == "PLACEHOLDER":
        pj["name"] = name
    for conn in pj.get("extensions", {}).get("ai.workbuddy", {}).get("connectors", []):
        if isinstance(conn.get("id"), str):
            conn["id"] = conn["id"].replace("PLACEHOLDER", name)
    (folder / ".codebuddy-plugin" / "plugin.json").write_text(json.dumps(pj, ensure_ascii=False))
    (folder / "mcp.json").write_text(json.dumps(mcp_json or MCP_JSON))
    if server_code is not None:
        (folder / "server.py").write_text(textwrap.dedent(server_code))
    if tripflow is not None:
        (folder / "ai.TripFlow").mkdir(exist_ok=True)
        (folder / "ai.TripFlow" / "plugin.json").write_text(json.dumps(tripflow, ensure_ascii=False))
    for rel, content in (extra_files or {}).items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return folder


class ScriptedLLM:
    """Returns scripted responses in order. A ``str`` item is a text reply streamed
    through ``on_delta`` in two chunks; an ``LLMResponse`` is returned as is; a
    callable gets ``(messages, tools)`` and returns either."""

    def __init__(self, script: list[Any]):
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []

    async def chat_messages(self, messages, tools=None, stream=False, disable_thinking=False,
                            on_delta=None, response_format=None):
        self.calls.append({"messages": copy.deepcopy(messages), "tools": tools,
                           "disable_thinking": disable_thinking,
                           "response_format": response_format})
        item = self.script.pop(0)
        if callable(item):
            item = await item(messages, tools)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, str):
            if on_delta is not None and item:
                half = max(1, len(item) // 2)
                for chunk in (item[:half], item[half:]):
                    if chunk:
                        await on_delta(chunk)
            return LLMResponse(content=item)
        return item


def call(name: str, args: dict | str, call_id: str = "call_1") -> LLMResponse:
    arguments = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
    return LLMResponse(tool_calls=[ToolCall(id=call_id, name=name, arguments=arguments)])


class MemoryStore:
    """In-memory stand-in for MySQLConversationStore (same ownership semantics)."""

    def __init__(self):
        self.conversations: dict[str, str] = {}
        self.pending_confirm: dict[str, dict[str, Any]] = {}
        self.pending_need_input: dict[str, dict[str, Any]] = {}
        self.route_drafts: dict[str, dict[str, Any]] = {}
        self.current_trip_id: dict[str, str] = {}
        self.rows: list[dict[str, Any]] = []
        self.artifacts: list[dict[str, Any]] = []
        self.fail_on: str | None = None

    async def begin_turn(self, user_id, conversation_id, text):
        from src.agent.store import TurnHandle

        created = conversation_id is None
        cid = conversation_id or str(uuid.uuid4())
        if created:
            self.conversations[cid] = user_id
        elif self.conversations.get(cid) != user_id:
            raise NotFound("会话不存在")
        else:
            self.pending_confirm.pop(cid, None)
        mine = [r for r in self.rows if r["conversation_id"] == cid]
        turn = max((r["turn_index"] for r in mine), default=0) + 1
        history = copy.deepcopy(mine)
        self.rows.append({"conversation_id": cid, "user_id": user_id, "turn_index": turn, "seq": 0,
                          "role": "user", "content": text, "tool_calls": None, "summary": None})
        return TurnHandle(cid, turn, history, created)

    async def current_context(self, user_id, conversation_id):
        if self.conversations.get(conversation_id) != user_id:
            raise NotFound("会话不存在")
        itineraries = [
            a for a in self.artifacts
            if a["conversation_id"] == conversation_id and a["user_id"] == user_id
            and a["renderer"] == "itinerary"
        ]
        return {"current_trip_id": self.current_trip_id.get(conversation_id),
                "travel_state": None, "trip_title": None,
                "previous_itinerary": itineraries[-1]["data"].get("itinerary") if itineraries else None}

    async def resolver_context(self, user_id, conversation_id):
        from src.agent.store import ResolverContext

        if self.conversations.get(conversation_id) != user_id:
            raise NotFound("会话不存在")
        return ResolverContext(
            current_topic=None,
            topics=[],
            conversation_date=date.today(),
        )

    async def get_pending_need_input(self, user_id, conversation_id):
        if self.conversations.get(conversation_id) != user_id:
            raise NotFound("会话不存在")
        return copy.deepcopy(self.pending_need_input.get(conversation_id))

    async def clear_pending_need_input(self, user_id, conversation_id, *, turn_index=None):
        if self.conversations.get(conversation_id) != user_id:
            raise NotFound("会话不存在")
        self.pending_need_input.pop(conversation_id, None)

    async def record_turn_intent(self, *args, **kwargs):
        return None

    async def set_pending_confirm(self, user_id, conversation_id, pending):
        if self.conversations.get(conversation_id) != user_id:
            raise NotFound("会话不存在")
        self.pending_confirm[conversation_id] = copy.deepcopy(pending)

    async def set_pending_need_input(self, user_id, conversation_id, pending):
        if self.conversations.get(conversation_id) != user_id:
            raise NotFound("会话不存在")
        self.pending_need_input[conversation_id] = copy.deepcopy(pending)

    async def dismiss_pending_need_input(self, user_id, conversation_id):
        if self.conversations.get(conversation_id) != user_id:
            raise NotFound("会话不存在")
        return self.pending_need_input.pop(conversation_id, None) is not None

    async def get_route_draft(self, user_id, conversation_id):
        if self.conversations.get(conversation_id) != user_id:
            raise NotFound("会话不存在")
        return copy.deepcopy(self.route_drafts.get(conversation_id))

    async def set_route_draft(
        self, user_id, conversation_id, draft, *, turn_index=None,
    ):
        if self.conversations.get(conversation_id) != user_id:
            raise NotFound("会话不存在")
        self.route_drafts[conversation_id] = copy.deepcopy(draft)

    async def clear_route_draft(
        self, user_id, conversation_id, *, turn_index=None,
    ):
        if self.conversations.get(conversation_id) != user_id:
            raise NotFound("会话不存在")
        self.route_drafts.pop(conversation_id, None)

    async def take_pending_confirm(self, user_id, call_id, conversation_id=None):
        candidates = [conversation_id] if conversation_id else list(self.conversations)
        for cid in candidates:
            if self.conversations.get(cid) != user_id:
                continue
            pending = self.pending_confirm.get(cid)
            if pending and pending.get("call_id") == call_id:
                self.pending_confirm.pop(cid, None)
                return cid, copy.deepcopy(pending)
        raise NotFound("会话或待确认操作不存在")

    async def get_pending_confirm(self, user_id, call_id, conversation_id=None):
        candidates = [conversation_id] if conversation_id else list(self.conversations)
        for cid in candidates:
            if self.conversations.get(cid) != user_id:
                continue
            pending = self.pending_confirm.get(cid)
            if pending and pending.get("call_id") == call_id:
                return cid, copy.deepcopy(pending)
        raise NotFound("会话或待确认操作不存在")

    async def replace_tool_result(self, user_id, conversation_id, call_id, *, content, summary,
                                  status, duration_ms):
        for row in reversed(self.rows):
            if row["conversation_id"] != conversation_id or row["user_id"] != user_id:
                continue
            if row["role"] == "tool" and row.get("tool_calls", {}).get("call_id") == call_id:
                row["content"] = content
                row["summary"] = summary
                row["tool_calls"]["status"] = status
                row["tool_calls"]["duration_ms"] = duration_ms
                return

    async def save_artifact(self, user_id, conversation_id, turn_index, tool_call_id, artifact):
        if self.fail_on == "artifact":
            from src.agent.store import SessionStoreUnavailable
            raise SessionStoreUnavailable("会话存储暂不可用，请稍后重试")
        row = {"id": artifact.id, "conversation_id": conversation_id, "user_id": user_id,
               "turn_index": turn_index, "tool_call_id": tool_call_id,
               "renderer": artifact.renderer, "title": artifact.title,
               "data": artifact.data, "provenance": artifact.provenance}
        for index, existing in enumerate(self.artifacts):
            if existing.get("id") == artifact.id:
                self.artifacts[index] = row
                return
        self.artifacts.append(row)

    async def get_artifact_for_conversation(self, user_id, conversation_id, artifact_id):
        if self.conversations.get(conversation_id) != user_id:
            raise NotFound("会话不存在")
        for artifact in self.artifacts:
            if (
                artifact.get("id") == artifact_id
                and artifact.get("conversation_id") == conversation_id
                and artifact.get("user_id") == user_id
            ):
                out = copy.deepcopy(artifact)
                out["provenance"] = out.get("provenance") or {}
                out["title"] = out.get("title") or "多城市路线参考价"
                out["stale"] = False
                return out
        raise NotFound("结果卡片不存在")

    async def update_artifact_data(
        self, user_id, conversation_id, artifact_id, data, *, turn_index=None,
    ):
        if self.conversations.get(conversation_id) != user_id:
            raise NotFound("会话不存在")
        for artifact in self.artifacts:
            if (
                artifact.get("id") == artifact_id
                and artifact.get("conversation_id") == conversation_id
                and artifact.get("user_id") == user_id
            ):
                artifact["data"] = copy.deepcopy(data)
                return
        raise NotFound("结果卡片不存在")

    async def finish_turn(self, user_id, conversation_id, turn_index, rows):
        if self.fail_on == "finish":
            from src.agent.store import SessionStoreUnavailable
            raise SessionStoreUnavailable("会话存储暂不可用，请稍后重试")
        for seq, row in enumerate(rows, start=1):
            self.rows.append({"conversation_id": conversation_id, "user_id": user_id, "turn_index": turn_index,
                              "seq": seq, **copy.deepcopy(row)})

    async def get_conversation(self, user_id, conversation_id):
        if self.conversations.get(conversation_id) != user_id:
            raise NotFound("会话不存在")
        rows = [
            copy.deepcopy(row) for row in self.rows
            if row.get("conversation_id") == conversation_id
            and row.get("user_id") == user_id
        ]
        for index, row in enumerate(rows, start=1):
            row.setdefault("id", index)
            row.setdefault("intent", None)
            row.setdefault("summary", None)
            row.setdefault("topic_id", None)
            row.setdefault("trip_id", None)
            row.setdefault("created_at", None)
        artifacts = [
            copy.deepcopy(artifact) for artifact in self.artifacts
            if artifact.get("conversation_id") == conversation_id
            and artifact.get("user_id") == user_id
        ]
        for artifact in artifacts:
            artifact.setdefault("created_at", None)
        return {
            "id": conversation_id,
            "title": "对话",
            "created_at": None,
            "updated_at": None,
            "messages": rows,
            "artifacts": artifacts,
            "topics": [],
            "locks": [],
            "pending_need_input": copy.deepcopy(self.pending_need_input.get(conversation_id)),
            "pending_confirm": copy.deepcopy(self.pending_confirm.get(conversation_id)),
            "paused_task": None,
        }

    async def rollback_turn(self, user_id, conversation_id, turn_index):
        if self.conversations.get(conversation_id) != user_id:
            raise NotFound("会话不存在")
        self.rows = [
            row for row in self.rows
            if not (
                row.get("conversation_id") == conversation_id
                and row.get("user_id") == user_id
                and int(row.get("turn_index") or 0) >= turn_index
            )
        ]
        self.artifacts = [
            artifact for artifact in self.artifacts
            if not (
                artifact.get("conversation_id") == conversation_id
                and artifact.get("user_id") == user_id
                and int(artifact.get("turn_index") or 0) >= turn_index
            )
        ]
        self.pending_confirm.pop(conversation_id, None)
        self.pending_need_input.pop(conversation_id, None)
        self.route_drafts.pop(conversation_id, None)


def parse_sse(text: str) -> list[tuple[str, dict]]:
    out = []
    for frame in text.split("\n\n"):
        if not frame.strip():
            continue
        event, data = "message", ""
        for line in frame.splitlines():
            if line.startswith("event: "):
                event = line[len("event: "):]
            elif line.startswith("data: "):
                data += line[len("data: "):]
        out.append((event, json.loads(data) if data else {}))
    return out
