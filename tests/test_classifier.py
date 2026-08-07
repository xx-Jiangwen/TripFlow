"""测试轻量分类器"""
import pytest
from src.memory.classifier import Classifier, ActionType, make_default_callback
from src.memory.models import MemoryEvent, UserProfile


def make_event(query, user_id="u1"):
    return MemoryEvent(
        event_id="e1", user_id=user_id, session_id="s1",
        query=query, response="", timestamp=1.0,
    )


def test_should_remember_dietary():
    clf = Classifier()
    assert clf.should_remember(make_event("我不吃海鲜")) is True
    assert clf.should_remember(make_event("我素食")) is True
    assert clf.should_remember(make_event("我对花生过敏")) is True


def test_should_not_remember_unrelated():
    clf = Classifier()
    assert clf.should_remember(make_event("今天天气不错")) is False
    assert clf.should_remember(make_event("帮我查一下东京天气")) is False


def test_parse_dietary():
    clf = Classifier()
    cmds = clf.parse(make_event("我不吃海鲜"))
    assert len(cmds) >= 1
    assert cmds[0].action == ActionType.UPDATE_DIETARY
    assert cmds[0].value["dietary_restrictions"] == ["海鲜"]


def test_parse_budget():
    clf = Classifier()
    cmds = clf.parse(make_event("预算5000以内"))
    assert any(c.action == ActionType.UPDATE_BUDGET for c in cmds)


def test_parse_budget_value():
    clf = Classifier()
    cmds = clf.parse(make_event("预算6000"))
    budget_cmds = [c for c in cmds if c.action == ActionType.UPDATE_BUDGET]
    assert budget_cmds
    assert budget_cmds[0].value["budget_pref_cny"] == 6000


def test_parse_no_match():
    clf = Classifier()
    cmds = clf.parse(make_event("今天天气不错"))
    assert cmds == []


class FakeRedis:
    def __init__(self):
        self.deleted = []
    async def get_state(self, sid): return None
    async def get_dialogue(self, sid): return []
    async def set_state(self, sid, st): pass
    async def set_temp_cache(self, uid, d): pass
    async def get_temp_cache(self, uid): return None
    async def delete_temp_cache(self, uid):
        self.deleted.append(uid)


class FakeMySQL:
    def __init__(self):
        self.profiles = {}
    async def get_profile(self, uid):
        return self.profiles.get(uid)
    async def upsert_profile(self, p):
        self.profiles[p.user_id] = p
        return True


class FakeES:
    async def hybrid_search(self, uid, q, emb, top_k=10, doc_type=None):
        return []
    async def index_document(self, doc, doc_id=None):
        return {}


class FakeEmbed:
    async def embed(self, texts):
        return [[0.1] * 768]


@pytest.mark.asyncio
async def test_default_callback_updates_dietary():
    redis_store = FakeRedis()
    mysql_store = FakeMySQL()
    mysql_store.profiles["u1"] = UserProfile(user_id="u1")
    es_store = FakeES()
    embedder = FakeEmbed()

    callback = make_default_callback(redis_store, mysql_store, es_store, embedder)
    await callback(make_event("我不吃海鲜"))

    updated = await mysql_store.get_profile("u1")
    assert updated is not None
    assert "海鲜" in updated.dietary_restrictions


@pytest.mark.asyncio
async def test_default_callback_ignores_unrelated():
    redis_store = FakeRedis()
    mysql_store = FakeMySQL()
    mysql_store.profiles["u1"] = UserProfile(user_id="u1")
    es_store = FakeES()
    embedder = FakeEmbed()

    callback = make_default_callback(redis_store, mysql_store, es_store, embedder)
    await callback(make_event("今天天气不错"))

    updated = await mysql_store.get_profile("u1")
    assert updated.dietary_restrictions == []