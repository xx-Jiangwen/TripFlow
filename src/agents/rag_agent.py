"""RAG 知识 Agent — 检索攻略库并摘要回答"""

from src.rag_store import RAGStore
from src.models import ParsedConstraint

SYSTEM_PROMPT = """你是旅行攻略检索器。

给定 (city, topic)，从向量库检索相关攻略，然后用 1-2 句中文摘要回答。

输出 JSON 格式：
{"answer": "摘要内容", "chunks": [{"content": "...", "src": "文件名", "score": 0.0}]}

禁止编造攻略。无相关 chunk 时回答"暂无可靠攻略"。

规则：
- 严格标注来源文件名
- 每个 chunk 保留原始内容便于下游使用"""


async def rag_agent(llm, store: RAGStore, parsed: ParsedConstraint) -> list[dict]:
    """检索攻略知识"""
    topics = parsed.interests + ["注意事项", "签证", "交通"]
    all_chunks = []

    for topic in topics:
        chunks = store.search(parsed.dest, topic)
        all_chunks.extend([c.model_dump() for c in chunks])

    # 去重（按内容去重）
    seen = set()
    deduped = []
    for c in all_chunks:
        if c["content"] not in seen:
            seen.add(c["content"])
            deduped.append(c)

    return deduped[:10]  # 最多返回 10 条