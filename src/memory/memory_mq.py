"""Redis Streams 消息队列 — 异步记忆更新"""
from src.memory.models import MemoryEvent

STREAM = "stream:memory"
GROUP = "memory-consumers"


class MemoryMQ:
    def __init__(self, stream_client=None, redis_url: str = "redis://localhost:6379/0"):
        self.redis = stream_client
        if stream_client is None:
            import redis.asyncio as aioredis
            self.redis = aioredis.from_url(redis_url)

    async def publish(self, event: MemoryEvent):
        await self.redis.xadd(STREAM, event.model_dump())

    async def ensure_group(self):
        try:
            await self.redis.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
        except Exception:
            pass  # 组已存在

    async def consume_once(self, callback, consumer: str = "worker-1"):
        """消费一条消息并调用回调（测试/单步用）"""
        await self.ensure_group()
        resp = await self.redis.xreadgroup(
            GROUP, consumer, streams={STREAM: ">"}, count=1)
        for stream_name, messages in resp.items():
            for msg_id, fields in messages:
                event = MemoryEvent(**fields)
                await callback(event)
                await self.redis.xack(STREAM, GROUP, msg_id)

    async def consume_loop(self, callback, consumer: str = "worker-1"):
        """持续消费（后台任务）"""
        await self.ensure_group()
        while True:
            try:
                await self.consume_once(callback, consumer)
            except Exception:
                import logging
                import asyncio
                logging.getLogger("tripflow").exception("MQ consume error")
                await asyncio.sleep(1)