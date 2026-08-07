"""记忆编排器 — 主链路同步组装 + 旁路异步更新"""
import logging
import time
import uuid
from src.memory.models import (
    UserProfile, MemoryContext, MemoryEvent,
)
from src.memory.redis_store import RedisStore
from src.memory.mysql_store import MySQLStore
from src.memory.es_store import ESStore
from src.memory.memory_mq import MemoryMQ
from src.memory.embedding import Embedder

logger = logging.getLogger("tripflow")


class MemoryOrch:
    def __init__(self, redis_store=None, mysql_store=None, es_store=None,
                 mq=None, embedder=None):
        self.redis = redis_store or RedisStore()
        self.mysql = mysql_store or MySQLStore()
        self.es = es_store or ESStore()
        self.mq = mq or MemoryMQ()
        self.embedder = embedder or Embedder()

    async def assemble_memory(self, user_id: str, session_id: str,
                              query: str) -> MemoryContext:
        """主链路：并发读取记忆，组装 MemoryContext（允许降级）"""
        ctx = MemoryContext()

        # Redis — 短期记忆（可降级）
        try:
            ctx.state = await self.redis.get_state(session_id)
            dialogue = await self.redis.get_dialogue(session_id)
            ctx.dialogue = "\n".join(
                f"{'用户' if m['role']=='user' else '系统'}: {m['content']}"
                for m in dialogue)
        except Exception as e:
            logger.warning("Redis 不可用，跳过短期记忆: %s", e)

        # MySQL — 强事实（可降级）
        try:
            ctx.profile = await self.mysql.get_profile(user_id)
        except Exception as e:
            logger.warning("MySQL 不可用，跳过强事实: %s", e)

        # ES — 经验检索（可降级）
        try:
            emb = await self.embedder.embed([query])
            ctx.es_docs = await self.es.hybrid_search(user_id, query, emb[0])
        except Exception as e:
            logger.warning("ES 不可用，跳过经验检索: %s", e)

        return ctx

    async def update_memory_async(self, user_id: str, session_id: str,
                                  query: str, response: str):
        """旁路：投递记忆更新事件到 MQ（不阻塞主链路）"""
        event = MemoryEvent(
            event_id=f"evt_{uuid.uuid4().hex[:8]}",
            user_id=user_id, session_id=session_id,
            query=query, response=response, timestamp=time.time(),
        )
        await self.mq.publish(event)

    async def sync_update_profile(self, profile: UserProfile):
        """关键数据同步写入 MySQL（不走 MQ）"""
        return await self.mysql.upsert_profile(profile)