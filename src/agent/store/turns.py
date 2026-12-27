"""MySQL conversation-store turns operations."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from src.plugin_host.outcome import Artifact
from src.memory.store import MemoryStore
from src.errors import Conflict, NotFound
from src.state.updates import add_lock
from src.agent.travel_state import AgentTravelState, ensure_day_fields

from ..provenance import artifact_is_stale
from ..events import normalize_need_input
from ..tianyi_artifact import tianyi_flight_rows, tianyi_hotel_rows
from .base import (
    ConversationNotFound,
    HISTORY_TURNS,
    TurnHandle,
    _dumps,
    _json_value,
)

logger = logging.getLogger("tripflow")


class TurnQueries:
    """Turns persistence methods."""

    async def begin_turn(self, user_id: str, conversation_id: str | None, text: str) -> TurnHandle:
        """Create/lock the conversation, append the user row, load recent history."""
        created = conversation_id is None
        cid = conversation_id or str(uuid.uuid4())
        async with self._tx() as cur:
            if created:
                await cur.execute('INSERT INTO conversations (id, user_id, title) VALUES (%s, %s, %s)', (cid, user_id, text.strip()[:60]))
            else:
                await cur.execute('SELECT id FROM conversations WHERE id=%s AND user_id=%s FOR UPDATE', (cid, user_id))
                if not await cur.fetchone():
                    raise ConversationNotFound('会话不存在')
            await cur.execute('SELECT COALESCE(MAX(turn_index), 0) AS t FROM conversation_messages WHERE conversation_id=%s AND user_id=%s', (cid, user_id))
            last = int((await cur.fetchone())['t'])
            turn = last + 1
            history: list[dict[str, Any]] = []
            if last:
                await cur.execute('SELECT turn_index, seq, role, content, tool_calls, summary, topic_id, trip_id, intent FROM conversation_messages WHERE conversation_id=%s AND user_id=%s AND turn_index > %s ORDER BY turn_index, seq', (cid, user_id, max(0, last - HISTORY_TURNS)))
                history = list(await cur.fetchall())
            await cur.execute("INSERT INTO conversation_messages (conversation_id, user_id, role, content, turn_index, seq) VALUES (%s, %s, 'user', %s, %s, 0)", (cid, user_id, text, turn))
            message_id = cur.lastrowid
            await MemoryStore.enqueue(cur, 'conv_messages', str(message_id), 'upsert', {'reason': 'begin_turn'})
            await cur.execute('UPDATE conversations SET fence_turn=%s, pending_confirm=NULL WHERE id=%s AND user_id=%s', (turn, cid, user_id))
        return TurnHandle(conversation_id=cid, turn_index=turn, history=history, created=created)

    async def save_artifact(self, user_id: str, conversation_id: str, turn_index: int, tool_call_id: str, artifact: Artifact) -> None:
        async with self._tx() as cur:
            await self._fence(cur, user_id, conversation_id, turn_index)
            await cur.execute('INSERT INTO artifacts (id, conversation_id, user_id, turn_index, tool_call_id, renderer, title, data, provenance) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON DUPLICATE KEY UPDATE data=VALUES(data), title=VALUES(title), renderer=VALUES(renderer), provenance=VALUES(provenance), tool_call_id=VALUES(tool_call_id)', (artifact.id, conversation_id, user_id, turn_index, tool_call_id, artifact.renderer, artifact.title[:255], _dumps(artifact.data), _dumps(artifact.provenance)))

    async def update_artifact_data(self, user_id: str, conversation_id: str, artifact_id: str, data: dict[str, Any], *, turn_index: int | None=None) -> None:
        """Replace the data of an existing owned artifact in place (same id)."""
        async with self._tx() as cur:
            if turn_index is not None:
                await self._fence(cur, user_id, conversation_id, turn_index)
            else:
                await cur.execute('SELECT id FROM conversations WHERE id=%s AND user_id=%s FOR UPDATE', (conversation_id, user_id))
                if not await cur.fetchone():
                    raise ConversationNotFound('会话不存在')
            await cur.execute('UPDATE artifacts SET data=%s WHERE id=%s AND user_id=%s AND conversation_id=%s', (_dumps(data), artifact_id, user_id, conversation_id))
            if cur.rowcount != 1:
                raise NotFound('结果卡片不存在')

    async def finish_turn(self, user_id: str, conversation_id: str, turn_index: int, rows: list[dict[str, Any]], *, topic_id: str | None=None, trip_id: str | None=None) -> None:
        async with self._tx() as cur:
            await cur.execute('SELECT id FROM conversations WHERE id=%s AND user_id=%s FOR UPDATE', (conversation_id, user_id))
            if not await cur.fetchone():
                raise ConversationNotFound('会话不存在')
            for seq, row in enumerate(rows, start=1):
                await cur.execute('INSERT INTO conversation_messages (conversation_id, user_id, role, content, tool_calls, summary, turn_index, seq, topic_id, trip_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)', (conversation_id, user_id, row['role'], row.get('content'), _dumps(row.get('tool_calls')), row.get('summary'), turn_index, seq, topic_id, trip_id))
                await MemoryStore.enqueue(cur, 'conv_messages', str(cur.lastrowid), 'upsert', {'reason': 'finish_turn'})
            await cur.execute('UPDATE conversations SET updated_at=CURRENT_TIMESTAMP(3) WHERE id=%s AND user_id=%s', (conversation_id, user_id))

    async def get_artifact(self, user_id: str, artifact_id: str) -> dict[str, Any]:
        async with self._tx() as cur:
            await cur.execute('SELECT id, conversation_id, renderer, title, data, provenance FROM artifacts WHERE id=%s AND user_id=%s', (artifact_id, user_id))
            row = await cur.fetchone()
        if not row:
            raise NotFound('结果卡片不存在')
        return {**row, 'data': json.loads(row['data']), 'provenance': json.loads(row['provenance'])}

    async def get_artifact_for_conversation(self, user_id: str, conversation_id: str, artifact_id: str) -> dict[str, Any]:
        async with self._tx() as cur:
            await cur.execute('SELECT id, conversation_id, renderer, title, data, provenance FROM artifacts WHERE id=%s AND user_id=%s AND conversation_id=%s', (artifact_id, user_id, conversation_id))
            row = await cur.fetchone()
            if not row:
                raise NotFound('结果卡片不存在')
            await cur.execute('SELECT c.current_trip_id, t.travel_state FROM conversations c LEFT JOIN trips t ON t.trip_id=c.current_trip_id WHERE c.id=%s AND c.user_id=%s', (conversation_id, user_id))
            context = await cur.fetchone()
        if not row:
            raise NotFound('结果卡片不存在')
        provenance = _json_value(row.get('provenance')) or {}
        state = _json_value((context or {}).get('travel_state'))
        trip_id = (context or {}).get('current_trip_id')
        return {**row, 'data': _json_value(row.get('data')), 'provenance': provenance, 'stale': artifact_is_stale(row['renderer'], provenance, trip_id, state)}

    async def set_pending_confirm(self, user_id: str, conversation_id: str, pending: dict[str, Any], *, turn_index: int | None=None) -> None:
        await self._set_pending(user_id, conversation_id, 'pending_confirm', pending, turn_index=turn_index)

    async def set_pending_need_input(self, user_id: str, conversation_id: str, pending: dict[str, Any], *, turn_index: int | None=None) -> None:
        await self._set_pending(user_id, conversation_id, 'pending_need_input', pending, turn_index=turn_index)

    async def set_pending_memory_question(self, user_id: str, conversation_id: str, pending: dict[str, Any]) -> bool:
        """Store a memory question only when no resolver question occupies the slot."""
        async with self._tx() as cur:
            await cur.execute('SELECT pending_need_input FROM conversations WHERE id=%s AND user_id=%s FOR UPDATE', (conversation_id, user_id))
            row = await cur.fetchone()
            if not row:
                raise ConversationNotFound('会话不存在')
            existing = row.get('pending_need_input')
            if isinstance(existing, (str, bytes, bytearray)):
                try:
                    existing = json.loads(existing)
                except (TypeError, ValueError):
                    existing = None
            if isinstance(existing, dict) and existing:
                return False
            payload = normalize_need_input(pending)
            payload['kind'] = 'memory'
            await cur.execute('UPDATE conversations SET pending_need_input=%s WHERE id=%s AND user_id=%s', (_dumps(payload), conversation_id, user_id))
            if cur.rowcount != 1:
                raise ConversationNotFound('会话不存在')
        return True

    async def get_pending_memory_question(self, user_id: str, conversation_id: str) -> dict[str, Any] | None:
        pending = await self.get_pending_need_input(user_id, conversation_id)
        if isinstance(pending, dict) and pending.get('kind') == 'memory':
            return pending
        return None

    async def take_pending_memory_question(self, user_id: str, conversation_id: str) -> dict[str, Any] | None:
        """Consume a memory question: it is asked once and closes on next message."""
        async with self._tx() as cur:
            await cur.execute('SELECT pending_need_input FROM conversations WHERE id=%s AND user_id=%s FOR UPDATE', (conversation_id, user_id))
            row = await cur.fetchone()
            if not row:
                raise ConversationNotFound('会话不存在')
            pending = row.get('pending_need_input')
            if isinstance(pending, (str, bytes, bytearray)):
                try:
                    pending = json.loads(pending)
                except (TypeError, ValueError):
                    pending = None
            if not (isinstance(pending, dict) and pending.get('kind') == 'memory'):
                return None
            await cur.execute('UPDATE conversations SET pending_need_input=NULL WHERE id=%s AND user_id=%s', (conversation_id, user_id))
        return pending

    async def get_pending_need_input(self, user_id: str, conversation_id: str) -> dict[str, Any] | None:
        async with self._tx() as cur:
            await cur.execute('SELECT pending_need_input FROM conversations WHERE id=%s AND user_id=%s', (conversation_id, user_id))
            row = await cur.fetchone()
        if not row:
            raise ConversationNotFound('会话不存在')
        pending = row.get('pending_need_input')
        if isinstance(pending, (str, bytes, bytearray)):
            try:
                pending = json.loads(pending)
            except (TypeError, ValueError):
                pending = None
        return pending if isinstance(pending, dict) else None

    async def dismiss_pending_need_input(self, user_id: str, conversation_id: str) -> bool:
        """Clear one user-owned pending question without a turn fence."""
        async with self._tx() as cur:
            await cur.execute('SELECT pending_need_input FROM conversations WHERE id=%s AND user_id=%s FOR UPDATE', (conversation_id, user_id))
            row = await cur.fetchone()
            if not row:
                raise ConversationNotFound('会话不存在')
            if _json_value(row.get('pending_need_input')) is None:
                return False
            await cur.execute('UPDATE conversations SET pending_need_input=NULL WHERE id=%s AND user_id=%s', (conversation_id, user_id))
            if cur.rowcount != 1:
                raise ConversationNotFound('会话不存在')
        return True

    async def clear_pending_need_input(self, user_id: str, conversation_id: str, *, turn_index: int | None=None) -> None:
        async with self._tx() as cur:
            await self._fence(cur, user_id, conversation_id, turn_index)
            await cur.execute('UPDATE conversations SET pending_need_input=NULL WHERE id=%s AND user_id=%s', (conversation_id, user_id))
            # Clearing an already-empty slot is an idempotent no-op; the
            # conversation row was proven to exist and locked by _fence.

    async def _set_pending(self, user_id: str, conversation_id: str, column: str, pending: dict[str, Any], *, turn_index: int | None=None) -> None:
        if column not in ('pending_confirm', 'pending_need_input'):
            raise ValueError(column)
        async with self._tx() as cur:
            await self._fence(cur, user_id, conversation_id, turn_index)
            if column == 'pending_need_input':
                await cur.execute('SELECT pending_need_input FROM conversations WHERE id=%s AND user_id=%s FOR UPDATE', (conversation_id, user_id))
                row = await cur.fetchone()
                if not row:
                    raise ConversationNotFound('会话不存在')
                existing = row.get('pending_need_input')
                if isinstance(existing, (str, bytes, bytearray)):
                    try:
                        existing = json.loads(existing)
                    except (TypeError, ValueError):
                        existing = None
                if isinstance(existing, dict) and existing.get('kind') == 'memory':
                    return
            await cur.execute(f'UPDATE conversations SET {column}=%s WHERE id=%s AND user_id=%s', (_dumps(pending), conversation_id, user_id))
            # MySQL reports changed rows, so writing the same pending payload
            # twice legitimately yields rowcount 0. The locked row was already
            # checked above (and by _fence), so this is an idempotent no-op.

    async def take_pending_confirm(self, user_id: str, call_id: str, conversation_id: str | None=None) -> tuple[str, dict[str, Any]]:
        async with self._tx() as cur:
            if conversation_id:
                await cur.execute('SELECT id, pending_confirm FROM conversations WHERE id=%s AND user_id=%s FOR UPDATE', (conversation_id, user_id))
            else:
                await cur.execute("SELECT id, pending_confirm FROM conversations WHERE user_id=%s AND JSON_UNQUOTE(JSON_EXTRACT(pending_confirm, '$.call_id'))=%s FOR UPDATE", (user_id, call_id))
            row = await cur.fetchone()
            if not row:
                raise ConversationNotFound('会话或待确认操作不存在')
            pending = row['pending_confirm']
            if isinstance(pending, (str, bytes, bytearray)):
                try:
                    pending = json.loads(pending)
                except (ValueError, TypeError):
                    pending = None
            if not isinstance(pending, dict) or pending.get('call_id') != call_id:
                raise Conflict('确认请求已失效，请重新发起操作')
            await cur.execute('UPDATE conversations SET pending_confirm=NULL WHERE id=%s AND user_id=%s', (row['id'], user_id))
        return (row['id'], pending)

    async def get_pending_confirm(self, user_id: str, call_id: str, conversation_id: str | None=None) -> tuple[str, dict[str, Any]]:
        """Read a matching pending confirmation without consuming it."""
        async with self._tx() as cur:
            if conversation_id:
                await cur.execute('SELECT id, pending_confirm FROM conversations WHERE id=%s AND user_id=%s', (conversation_id, user_id))
            else:
                await cur.execute("SELECT id, pending_confirm FROM conversations WHERE user_id=%s AND JSON_UNQUOTE(JSON_EXTRACT(pending_confirm, '$.call_id'))=%s", (user_id, call_id))
            row = await cur.fetchone()
        if not row:
            raise ConversationNotFound('会话或待确认操作不存在')
        pending = row['pending_confirm']
        if isinstance(pending, (str, bytes, bytearray)):
            try:
                pending = json.loads(pending)
            except (ValueError, TypeError):
                pending = None
        if not isinstance(pending, dict) or pending.get('call_id') != call_id:
            raise Conflict('确认请求已失效，请重新发起操作')
        return (row['id'], pending)

    async def replace_tool_result(self, user_id: str, conversation_id: str, call_id: str, *, content: str, summary: str, status: str, duration_ms: int) -> None:
        """Update the placeholder row left by a confirmation pause."""
        async with self._tx() as cur:
            await cur.execute("SELECT id, tool_calls FROM conversation_messages WHERE conversation_id=%s AND user_id=%s AND role='tool' ORDER BY turn_index DESC, seq DESC", (conversation_id, user_id))
            rows = list(await cur.fetchall())
            target = None
            for row in rows:
                meta = row['tool_calls']
                if isinstance(meta, (str, bytes, bytearray)):
                    try:
                        meta = json.loads(meta)
                    except (ValueError, TypeError):
                        meta = {}
                if isinstance(meta, dict) and meta.get('call_id') == call_id:
                    target = (row, meta)
                    break
            if target is None:
                return
            row, meta = target
            meta.update({'status': status, 'duration_ms': duration_ms})
            await cur.execute('UPDATE conversation_messages SET content=%s, summary=%s, tool_calls=%s WHERE id=%s AND user_id=%s', (content, summary, _dumps(meta), row['id'], user_id))
            await MemoryStore.enqueue(cur, 'conv_messages', str(row['id']), 'upsert', {'reason': 'replace_tool_result'})

    async def lock_artifact(self, user_id: str, conversation_id: str, artifact_id: str, item_index: int) -> dict[str, Any]:
        """Atomically derive one lock from an owned artifact and bump state_version."""
        async with self._tx() as cur:
            await cur.execute('SELECT id, current_trip_id FROM conversations WHERE id=%s AND user_id=%s FOR UPDATE', (conversation_id, user_id))
            conversation = await cur.fetchone()
            if not conversation:
                raise ConversationNotFound('会话不存在')
            current_trip_id = conversation.get('current_trip_id')
            current_state = None
            if current_trip_id:
                await cur.execute('SELECT travel_state FROM trips WHERE trip_id=%s AND user_id=%s AND archived_at IS NULL', (current_trip_id, user_id))
                current_trip = await cur.fetchone()
                current_state = _json_value((current_trip or {}).get('travel_state'))
            await cur.execute('SELECT renderer, title, data, provenance FROM artifacts WHERE id=%s AND user_id=%s AND conversation_id=%s', (artifact_id, user_id, conversation_id))
            artifact = await cur.fetchone()
            if not artifact:
                raise NotFound('结果卡片不存在')
            data = artifact['data']
            provenance = artifact['provenance']
            if isinstance(data, (str, bytes, bytearray)):
                data = json.loads(data)
            if isinstance(provenance, (str, bytes, bytearray)):
                provenance = json.loads(provenance)
            renderer = artifact['renderer']
            if not isinstance(provenance, dict) or not provenance.get('constraints'):
                raise Conflict('该结果卡片缺少需求标记，无法确认是否仍适用，请重新查询')
            if artifact_is_stale(renderer, provenance, current_trip_id, current_state):
                raise Conflict('该结果卡片基于旧需求，已失效，请重新查询')
            rows_key, kind = {'flight-list': ('flights', 'flight'), 'hotel-list': ('hotels', 'hotel'), 'poi-list': ('pois', 'poi')}.get(renderer, (None, None))
            rows = data.get(rows_key) if rows_key else None
            if rows is None and renderer == 'markdown' and (provenance.get('plugin') == 'tianyi-travel'):
                artifact_view = {'data': data, 'provenance': provenance}
                flights = tianyi_flight_rows(artifact_view)
                if flights:
                    rows, kind = (flights, 'flight')
                else:
                    hotels = tianyi_hotel_rows(artifact_view)
                    if hotels:
                        rows, kind = (hotels, 'hotel')
            if not isinstance(rows, list) or not 0 <= item_index < len(rows):
                raise Conflict('结果卡片中没有这个候选项目')
            item = rows[item_index]
            if not isinstance(item, dict):
                raise Conflict('候选项目格式不正确')
            name = str(item.get('airline') or item.get('name') or f"{artifact['title']} #{item_index + 1}")[:200]
            detail = {**item, 'artifact_id': artifact_id, 'item_index': item_index, 'dataClass': 'demo' if provenance.get('demo') else 'real'}
            trip_id = current_trip_id
            if not trip_id:
                trip_id = str(uuid.uuid4())
                await cur.execute('INSERT IGNORE INTO users (user_id) VALUES (%s)', (user_id,))
                await cur.execute("INSERT INTO trips (trip_id, user_id, title, destinations, origin, version, travel_state, state_version) VALUES (%s,%s,%s,%s,'topic',1,%s,0)", (trip_id, user_id, (artifact['title'] or '旅行计划')[:160], _dumps([]), _dumps(None)))
                await cur.execute('UPDATE conversations SET current_trip_id=%s WHERE id=%s AND user_id=%s', (trip_id, conversation_id, user_id))
            await cur.execute('SELECT travel_state, state_version FROM trips WHERE trip_id=%s AND user_id=%s AND archived_at IS NULL FOR UPDATE', (trip_id, user_id))
            trip = await cur.fetchone()
            if not trip:
                raise NotFound('当前行程不存在')
            raw_state = trip['travel_state']
            if isinstance(raw_state, (str, bytes, bytearray)):
                state = AgentTravelState.model_validate_json(raw_state)
            elif isinstance(raw_state, dict):
                state = AgentTravelState.model_validate(raw_state)
            else:
                state = AgentTravelState()
            ensure_day_fields(state)
            add_lock(state, kind, name, detail=detail, source=f'artifact:{artifact_id}')
            next_version = int(trip['state_version']) + 1
            await cur.execute('UPDATE trips SET travel_state=%s, state_version=%s, version=version+1 WHERE trip_id=%s AND user_id=%s', (_dumps(state.model_dump(mode='json')), next_version, trip_id, user_id))
        return {'trip_id': trip_id, 'state_version': next_version, 'kind': kind, 'name': name, 'dataClass': detail['dataClass']}
