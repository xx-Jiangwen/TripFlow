"""集成测试 — 端到端记忆系统流程

注意：这些测试需要 Docker 容器运行 (Redis + MySQL + ES)。
在部署基础设施之前，通过 @pytest.mark.skip 跳过。
"""
import pytest
import pytest_asyncio


@pytest.mark.skip(reason="需要 Docker 容器 (redis + mysql + es)，待部署后启用")
class TestMemoryIntegration:
    """端到端记忆系统集成测试"""

    @pytest.mark.asyncio
    async def test_memory_flow(self):
        """完整流程：新用户 → 对话 → 记忆落盘 → 跨会话召回"""
        from src.memory.memory_orch import MemoryOrch
        orch = MemoryOrch()

        # 第一轮：新用户，说"不吃海鲜"
        ctx = await orch.assemble_memory("u_test", "s_test", "东京玩3天")
        assert ctx.profile is None  # 新用户无画像

        # 模拟旁路更新
        from src.memory.models import UserProfile
        await orch.sync_update_profile(
            UserProfile(user_id="u_test", dietary_restrictions=["不吃海鲜"]))

        # 第二轮：跨会话，系统应记住
        ctx2 = await orch.assemble_memory("u_test", "s_test2", "大阪攻略")
        assert ctx2.profile is not None
        assert "不吃海鲜" in ctx2.profile.dietary_restrictions

    @pytest.mark.asyncio
    async def test_mq_flow(self):
        """MQ 消息发布 → 消费 → 记忆更新"""
        from src.memory.memory_mq import MemoryMQ
        from src.memory.models import MemoryEvent

        mq = MemoryMQ()
        received = []

        async def callback(ev):
            received.append(ev)

        await mq.publish(MemoryEvent(
            event_id="e1", user_id="u1", session_id="s1",
            query="我不吃海鲜", response="ok", timestamp=1.0,
        ))
        await mq.consume_once(callback)
        assert len(received) == 1