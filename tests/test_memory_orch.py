"""测试 Memory Orchestrator"""
import pytest
from src.memory.models import SessionState, UserProfile
from src.memory.memory_orch import MemoryOrch


class FakeRedis:
    async def get_state(self, sid):
        return SessionState(dest="东京", dietary=["不吃海鲜"])

    async def get_dialogue(self, sid):
        return [{"role": "user", "content": "hi"}]

    async def set_state(self, sid, st):
        pass

    async def set_temp_cache(self, uid, d):
        pass

    async def get_temp_cache(self, uid):
        return None

    async def delete_temp_cache(self, uid):
        pass


class FakeRedisEmpty:
    """模拟 Redis 无数据（新会话）"""
    async def get_state(self, sid):
        return None

    async def get_dialogue(self, sid):
        return []

    async def set_state(self, sid, st):
        pass

    async def set_temp_cache(self, uid, d):
        pass

    async def get_temp_cache(self, uid):
        return None

    async def delete_temp_cache(self, uid):
        pass


class FakeMySQL:
    async def get_profile(self, uid):
        return UserProfile(user_id=uid, dietary_restrictions=["不吃海鲜"])

    async def upsert_profile(self, p):
        return True


class FakeMySQLEmpty:
    async def get_profile(self, uid):
        return None

    async def upsert_profile(self, p):
        return True


class FakeES:
    async def hybrid_search(self, uid, q, emb, top_k=10, doc_type=None):
        return []


class FakeMQ:
    def __init__(self):
        self.published = []

    async def publish(self, ev):
        self.published.append(ev)


class FakeEmbed:
    async def embed(self, texts):
        return [[0.1] * 768]


@pytest.mark.asyncio
async def test_assemble_memory():
    orch = MemoryOrch(
        redis_store=FakeRedis(), mysql_store=FakeMySQL(),
        es_store=FakeES(), mq=FakeMQ(), embedder=FakeEmbed(),
    )
    ctx = await orch.assemble_memory("u1", "s1", "东京海鲜")
    assert ctx.profile is not None
    assert ctx.profile.dietary_restrictions == ["不吃海鲜"]
    assert ctx.state is not None
    assert ctx.state.dietary == ["不吃海鲜"]
    assert ctx.dialogue == "用户: hi"


@pytest.mark.asyncio
async def test_assemble_memory_new_session():
    """新会话无记忆，返回空上下文"""
    orch = MemoryOrch(
        redis_store=FakeRedisEmpty(), mysql_store=FakeMySQLEmpty(),
        es_store=FakeES(), mq=FakeMQ(), embedder=FakeEmbed(),
    )
    ctx = await orch.assemble_memory("u1", "s1", "东京")
    assert ctx.profile is None
    assert ctx.state is None
    assert ctx.dialogue == ""


@pytest.mark.asyncio
async def test_update_memory_async_publishes():
    mq = FakeMQ()
    orch = MemoryOrch(
        redis_store=FakeRedis(), mysql_store=FakeMySQL(),
        es_store=FakeES(), mq=mq, embedder=FakeEmbed(),
    )
    await orch.update_memory_async("u1", "s1", "我不吃海鲜", "已生成")
    assert len(mq.published) == 1
    assert mq.published[0].query == "我不吃海鲜"


@pytest.mark.asyncio
async def test_sync_update_profile():
    mysql = FakeMySQL()
    orch = MemoryOrch(
        redis_store=FakeRedis(), mysql_store=mysql,
        es_store=FakeES(), mq=FakeMQ(), embedder=FakeEmbed(),
    )
    profile = UserProfile(user_id="u1", dietary_restrictions=["不吃海鲜"])
    result = await orch.sync_update_profile(profile)
    assert result is True


@pytest.mark.asyncio
async def test_assemble_memory_es_empty():
    """ES 无结果时 es_docs 为空列表"""
    orch = MemoryOrch(
        redis_store=FakeRedis(), mysql_store=FakeMySQL(),
        es_store=FakeES(), mq=FakeMQ(), embedder=FakeEmbed(),
    )
    ctx = await orch.assemble_memory("u1", "s1", "东京")
    assert ctx.es_docs == []