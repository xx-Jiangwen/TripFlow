"""测试 Redis 短期记忆存储"""
import pytest
from src.memory.models import SessionState
from src.memory.redis_store import RedisStore


class FakeRedis:
    """内存版 redis 客户端，模拟 redis-py 异步常用命令"""
    def __init__(self):
        self.lists = {}
        self.hashes = {}
        self.strings = {}

    async def lpush(self, key, *values):
        self.lists.setdefault(key, [])
        for v in values:
            self.lists[key].insert(0, v)
        return len(self.lists[key])

    async def lrange(self, key, start, stop):
        """Redis lrange 是闭区间 [start, stop]，模拟闭区间行为"""
        lst = self.lists.get(key, [])
        if stop == -1:
            return lst[start:]
        return lst[start:stop + 1]

    async def expire(self, key, seconds):
        return True

    async def hset(self, key, mapping, **kw):
        self.hashes.setdefault(key, {}).update(mapping)
        return len(self.hashes[key])

    async def hgetall(self, key):
        return self.hashes.get(key, {})

    async def set(self, key, value, ex=None):
        self.strings[key] = value
        return True

    async def get(self, key):
        return self.strings.get(key)

    async def delete(self, key):
        self.strings.pop(key, None)
        self.lists.pop(key, None)
        self.hashes.pop(key, None)
        return True


@pytest.fixture
def store():
    return RedisStore(client_pool=FakeRedis(), dialogue_ttl=1800,
                      dialogue_turns=5, temp_cache_ttl=300)


@pytest.mark.asyncio
async def test_dialogue_push_get(store):
    await store.push_dialogue("s1", "user", "东京玩3天")
    await store.push_dialogue("s1", "assistant", "已生成行程")
    msgs = await store.get_dialogue("s1")
    assert len(msgs) == 2
    assert msgs[0]["role"] == "user"
    assert msgs[0]["content"] == "东京玩3天"
    assert msgs[1]["role"] == "assistant"


@pytest.mark.asyncio
async def test_dialogue_limit(store):
    for i in range(10):
        await store.push_dialogue("s1", "user", f"msg{i}")
    msgs = await store.get_dialogue("s1", limit=4)
    assert len(msgs) == 4


@pytest.mark.asyncio
async def test_state_roundtrip(store):
    st = SessionState(dest="东京", days=3, dietary=["不吃海鲜"])
    await store.set_state("s1", st)
    got = await store.get_state("s1")
    assert got is not None
    assert got.dest == "东京"
    assert got.days == 3
    assert got.dietary == ["不吃海鲜"]


@pytest.mark.asyncio
async def test_state_empty(store):
    got = await store.get_state("nonexistent")
    assert got is None


@pytest.mark.asyncio
async def test_temp_cache(store):
    await store.set_temp_cache("u1", {"dietary": []})
    got = await store.get_temp_cache("u1")
    assert got == {"dietary": []}


@pytest.mark.asyncio
async def test_temp_cache_none(store):
    got = await store.get_temp_cache("nonexistent")
    assert got is None


@pytest.mark.asyncio
async def test_temp_cache_delete(store):
    await store.set_temp_cache("u1", {"dietary": []})
    assert await store.get_temp_cache("u1") is not None
    await store.delete_temp_cache("u1")
    assert await store.get_temp_cache("u1") is None