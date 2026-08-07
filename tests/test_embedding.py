"""测试 Embedding 抽象层"""
import pytest
from src.memory.embedding import Embedder


class FakeEmbeddingData:
    """模拟 OpenAI SDK 的 EmbeddingData 对象"""
    def __init__(self, index, embedding):
        self.index = index
        self.embedding = embedding


class FakeResponse:
    def __init__(self, n, dim):
        self.data = [
            FakeEmbeddingData(index=i, embedding=[0.1] * dim) for i in range(n)
        ]


class MockEmbeddings:
    def __init__(self, dim):
        self._dim = dim
        self.calls = []

    async def create(self, model, input, dimensions=None):
        self.calls.append((model, input, dimensions))
        assert dimensions == 768
        n = len(input) if isinstance(input, list) else 1
        return FakeResponse(n, self._dim)


class MockClient:
    def __init__(self, dim):
        self.embeddings = MockEmbeddings(dim)


class MockOpenAI:
    def __init__(self, **kwargs):
        self._dim = kwargs.get("_dim", 768)
        self.embeddings = MockEmbeddings(self._dim)


@pytest.mark.asyncio
async def test_embedder_single(monkeypatch):
    import src.memory.embedding as emb

    def fake_openai(**kw):
        return MockOpenAI(**kw)

    monkeypatch.setattr(emb, "AsyncOpenAI", fake_openai)
    e = Embedder(model="text-embedding-3-small", dim=768)
    vec = await e.embed(["东京攻略"])
    assert len(vec) == 1
    assert len(vec[0]) == 768


@pytest.mark.asyncio
async def test_embedder_multiple(monkeypatch):
    import src.memory.embedding as emb

    def fake_openai(**kw):
        return MockOpenAI(**kw)

    monkeypatch.setattr(emb, "AsyncOpenAI", fake_openai)
    e = Embedder(model="text-embedding-3-small", dim=768)
    vec = await e.embed(["东京攻略", "大阪美食"])
    assert len(vec) == 2
    assert len(vec[0]) == 768
    assert len(vec[1]) == 768