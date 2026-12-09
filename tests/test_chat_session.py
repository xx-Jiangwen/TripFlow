from src.chat_session import ChatSession, get_or_create_session


"""Legacy chat sessions use the process-local compatibility cache."""
import pytest


@pytest.mark.asyncio
async def test_new_session_has_id():
    session = await get_or_create_session()
    assert session.session_id.startswith("sess_")
    assert session.user_id.startswith("user_")


@pytest.mark.asyncio
async def test_get_existing_session():
    session = await get_or_create_session()
    same = await get_or_create_session(session.session_id)
    assert same.session_id == session.session_id


@pytest.mark.asyncio
async def test_add_message():
    session = await get_or_create_session()
    await session.add_message("user", "hello")
    await session.add_message("assistant", "hi")
    msgs = await session.get_messages()
    assert len(msgs) == 2
    assert msgs[0].role == "user"
    assert msgs[0].content == "hello"


@pytest.mark.asyncio
async def test_get_context_empty():
    session = await get_or_create_session()
    ctx = await session.get_context()
    assert ctx == ""


@pytest.mark.asyncio
async def test_get_context_with_messages():
    session = await get_or_create_session()
    for i in range(6):
        await session.add_message("user", f"query_{i}")
        await session.add_message("assistant", f"answer_{i}")
    ctx = await session.get_context()
    # 应该只包含最近5轮（10条消息）
    assert "query_0" not in ctx
    assert "query_1" in ctx
