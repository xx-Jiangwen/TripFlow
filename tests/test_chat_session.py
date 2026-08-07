"""测试 ChatSession（Redis 存储）"""
import pytest
from src.chat_session import ChatSession, get_or_create_session


class FakeRedisStore:
    """内存版 Redis 存储，模拟 RedisStore 接口"""
    def __init__(self):
        self.sessions = {}

    async def push_dialogue(self, session_id, role, content):
        self.sessions.setdefault(session_id, []).append((role, content))

    async def get_dialogue(self, session_id, limit=10):
        msgs = [{"role": r, "content": c}
                for r, c in self.sessions.get(session_id, [])]
        return msgs[-limit:]

    async def set_state(self, session_id, state):
        pass

    async def get_state(self, session_id):
        return None

    async def set_temp_cache(self, user_id, data, ttl=None):
        pass

    async def get_temp_cache(self, user_id):
        return None

    async def delete_temp_cache(self, user_id):
        pass


@pytest.fixture
def fake_redis_store(monkeypatch):
    from src import chat_session
    store = FakeRedisStore()
    monkeypatch.setattr(chat_session, "_get_redis_store", lambda: store)
    return store


@pytest.mark.asyncio
async def test_new_session_has_id(fake_redis_store):
    session = await get_or_create_session()
    assert session.session_id.startswith("sess_")
    assert session.user_id.startswith("user_")


@pytest.mark.asyncio
async def test_get_existing_session(fake_redis_store):
    session = await get_or_create_session()
    same = await get_or_create_session(session.session_id)
    assert same.session_id == session.session_id


@pytest.mark.asyncio
async def test_add_message(fake_redis_store):
    session = await get_or_create_session()
    await session.add_message("user", "hello")
    await session.add_message("assistant", "hi")
    msgs = await session.get_messages()
    assert len(msgs) == 2
    assert msgs[0].role == "user"
    assert msgs[0].content == "hello"


@pytest.mark.asyncio
async def test_get_context_empty(fake_redis_store):
    session = await get_or_create_session()
    ctx = await session.get_context()
    assert ctx == ""


@pytest.mark.asyncio
async def test_get_context_with_messages(fake_redis_store):
    session = await get_or_create_session()
    for i in range(6):
        await session.add_message("user", f"query_{i}")
        await session.add_message("assistant", f"answer_{i}")
    ctx = await session.get_context()
    # 应该只包含最近5轮（10条消息）
    assert "query_0" not in ctx
    assert "query_1" in ctx