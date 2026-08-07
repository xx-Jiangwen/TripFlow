"""测试 Memory MQ (Redis Streams)"""
import pytest
from src.memory.models import MemoryEvent
from src.memory.memory_mq import MemoryMQ


class FakeStream:
    """模拟 Redis Streams xadd / xreadgroup / xgroup_create / xack"""
    def __init__(self):
        self.msgs = []
        self.acks = []
        self.create_calls = []
        self.read_calls = []

    async def xadd(self, name, fields, id="*"):
        self.msgs.append(fields)
        return "id-1"

    async def xreadgroup(self, group, consumer, streams, count=1, **kw):
        self.read_calls.append((group, consumer, streams))
        stream_name = list(streams.keys())[0] if isinstance(streams, dict) else streams
        if self.msgs:
            m = self.msgs.pop(0)
            return {stream_name: [("id-1", m)]}
        return {stream_name: []}

    async def xgroup_create(self, name, group, id="0", mkstream=False):
        self.create_calls.append((name, group))
        return True

    async def xack(self, name, group, id):
        self.acks.append((name, group, id))
        return True


@pytest.mark.asyncio
async def test_publish():
    stream = FakeStream()
    mq = MemoryMQ(stream_client=stream)
    ev = MemoryEvent(
        event_id="e1", user_id="u1", session_id="s1",
        query="不吃海鲜", response="ok", timestamp=1.0,
    )
    await mq.publish(ev)
    assert len(stream.msgs) == 1
    assert stream.msgs[0]["user_id"] == "u1"
    assert stream.msgs[0]["event_id"] == "e1"


@pytest.mark.asyncio
async def test_ensure_group():
    stream = FakeStream()
    mq = MemoryMQ(stream_client=stream)
    await mq.ensure_group()
    assert len(stream.create_calls) == 1


@pytest.mark.asyncio
async def test_consume_once_receives_message():
    stream = FakeStream()
    mq = MemoryMQ(stream_client=stream)
    received = []

    async def cb(ev):
        received.append(ev)

    # 先塞一条消息
    await mq.publish(MemoryEvent(
        event_id="e1", user_id="u1", session_id="s1",
        query="q", response="r", timestamp=1.0,
    ))
    await mq.consume_once(cb)
    assert len(received) == 1
    assert received[0].event_id == "e1"
    # 确认消息已被 ACK
    assert len(stream.acks) == 1


@pytest.mark.asyncio
async def test_consume_empty():
    stream = FakeStream()
    mq = MemoryMQ(stream_client=stream)
    received = []

    async def cb(ev):
        received.append(ev)

    await mq.consume_once(cb)
    assert len(received) == 0