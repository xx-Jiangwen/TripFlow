"""RAG 知识 Agent — 检索攻略库并摘要回答"""

from src.rag_store import RAGStore
from src.models import ParsedConstraint, KnowledgeChunk

SYSTEM_PROMPT = """你是旅行攻略检索器。

给定 (city, topic)，从向量库检索相关攻略，然后用 1-2 句中文摘要回答。

输出 JSON 格式：
{"answer": "摘要内容", "chunks": [{"content": "...", "src": "文件名", "score": 0.0}]}

禁止编造攻略。无相关 chunk 时回答"暂无可靠攻略"。

规则：
- 严格标注来源文件名
- 每个 chunk 保留原始内容便于下游使用"""


def retrieve_guides(
    store: RAGStore, parsed: ParsedConstraint, limit: int | None = None
) -> list[KnowledgeChunk]:
    """按主题检索攻略并去重。``limit=None`` 表示不截断。

    拆出这个函数是为了让编排层能单独调用攻略检索（Agent 2 并行分支），
    同时保持与 ``rag_agent`` 完全一致的检索语义——去重与截断规则只写一处。
    """
    topics = list(parsed.interests) + ["注意事项", "签证", "交通"]
    all_chunks: list[KnowledgeChunk] = []

    for topic in topics:
        all_chunks.extend(store.search(parsed.dest, topic))

    # 去重（按内容去重，保留首次出现的顺序）
    seen = set()
    deduped: list[KnowledgeChunk] = []
    for c in all_chunks:
        if c.content not in seen:
            seen.add(c.content)
            deduped.append(c)

    return deduped[:limit] if limit is not None else deduped


async def rag_agent(llm, store: RAGStore, parsed: ParsedConstraint) -> list[KnowledgeChunk]:
    """检索攻略知识（兼容入口，最多返回 5 条）。"""
    return retrieve_guides(store, parsed, limit=5)
