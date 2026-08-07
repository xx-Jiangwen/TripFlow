"""Redis 短期记忆 — 对话缓存 + Session State + 临时缓存"""
import json
from src.memory.models import SessionState


class RedisStore:
    def __init__(self, client_pool=None, dialogue_ttl: int = 1800,
                 dialogue_turns: int = 5, temp_cache_ttl: int = 300):
        if client_pool is None:
            import redis.asyncio as aioredis
            client_pool = aioredis.from_url("redis://localhost:6379/0")
        self.redis = client_pool
        self.dialogue_ttl = dialogue_ttl
        self.dialogue_turns = dialogue_turns
        self.temp_cache_ttl = temp_cache_ttl

    # --- 对话缓存 ---
    async def push_dialogue(self, session_id: str, role: str, content: str):
        key = f"session:{session_id}:dialogue"
        await self.redis.lpush(key, json.dumps({"role": role, "content": content}))
        await self.redis.expire(key, self.dialogue_ttl)

    async def get_dialogue(self, session_id: str, limit: int | None = None) -> list[dict]:
        key = f"session:{session_id}:dialogue"
        limit = limit or self.dialogue_turns * 2
        raw = await self.redis.lrange(key, 0, limit - 1)
        return [json.loads(r) for r in reversed(raw)]  # 还原时间顺序

    # --- Session State ---
    async def set_state(self, session_id: str, state: SessionState):
        key = f"session:{session_id}:state"
        await self.redis.hset(key, mapping=state.model_dump())

    async def get_state(self, session_id: str) -> SessionState | None:
        key = f"session:{session_id}:state"
        raw = await self.redis.hgetall(key)
        if not raw:
            return None
        return SessionState(**raw)

    # --- 临时缓存（一致性兜底） ---
    async def set_temp_cache(self, user_id: str, data: dict, ttl: int | None = None):
        key = f"user:{user_id}:temp"
        await self.redis.set(key, json.dumps(data),
                             ex=ttl or self.temp_cache_ttl)

    async def get_temp_cache(self, user_id: str) -> dict | None:
        key = f"user:{user_id}:temp"
        raw = await self.redis.get(key)
        return json.loads(raw) if raw else None

    async def delete_temp_cache(self, user_id: str):
        await self.redis.delete(f"user:{user_id}:temp")