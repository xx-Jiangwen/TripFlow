"""测试记忆系统数据模型"""
import pytest
from src.memory.models import (
    UserProfile, MemoryDocument, SessionState, MemoryContext, MemoryEvent,
)


def test_user_profile_defaults():
    p = UserProfile(user_id="u1")
    assert p.user_id == "u1"
    assert p.dietary_restrictions == []
    assert p.travel_style is None
    assert p.budget_pref_cny is None
    assert p.interests == []
    assert p.travel_companions == []
    assert p.version == 0


def test_memory_document_default_user():
    d = MemoryDocument(content="东京攻略", doc_type="guide")
    assert d.user_id is None
    assert d.confidence == 1.0
    assert d.source is None


def test_memory_document_full():
    d = MemoryDocument(
        user_id="u1", content="不吃海鲜", doc_type="preference",
        city="东京", tags=["饮食"], confidence=0.9,
    )
    assert d.user_id == "u1"
    assert d.city == "东京"


def test_session_state_roundtrip():
    s = SessionState(dest="东京", days=3, dietary=["不吃海鲜"])
    assert s.dest == "东京"
    assert s.days == 3
    assert s.dietary == ["不吃海鲜"]
    assert s.updated_at == 0.0


def test_session_state_empty():
    s = SessionState()
    assert s.dest is None
    assert s.dietary == []


def test_memory_context_empty():
    ctx = MemoryContext()
    assert ctx.profile is None
    assert ctx.state is None
    assert ctx.es_docs == []
    assert ctx.dialogue == ""


def test_memory_context_full():
    from src.memory.models import MemoryDocument
    ctx = MemoryContext(
        profile=UserProfile(user_id="u1", dietary_restrictions=["不吃海鲜"]),
        state=SessionState(dest="东京"),
        es_docs=[MemoryDocument(content="东京攻略", doc_type="guide")],
        dialogue="用户: 东京玩3天",
    )
    assert ctx.profile.dietary_restrictions == ["不吃海鲜"]
    assert ctx.state.dest == "东京"


def test_memory_event_required_fields():
    """验证 MemoryEvent 必填字段"""
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        MemoryEvent(user_id="u1")  # 缺 event_id / query / response / session_id / timestamp


def test_memory_event_full():
    ev = MemoryEvent(
        event_id="evt_001", user_id="u1", session_id="s1",
        query="东京玩3天", response="已生成", timestamp=1000.0,
    )
    assert ev.event_id == "evt_001"
    assert ev.timestamp == 1000.0