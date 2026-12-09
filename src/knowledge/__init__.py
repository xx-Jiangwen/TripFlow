"""知识接入（Agent 3）——把采集的原始攻略解析成可检索、可追溯的文档。

与 `src/rag_store.py` 的分工：本包只做**解析与规范化**（纯函数、不依赖
Chroma、可离线断言），`RAGStore` 负责索引与检索。拆开的收益是导入逻辑
可以用普通单元测试验证，不必启动向量库。
"""

from src.knowledge.xhs_parser import (
    SNAPSHOT_DATE,
    KnowledgeDoc,
    load_xhs_docs,
    parse_post_row,
)

__all__ = [
    "KnowledgeDoc",
    "SNAPSHOT_DATE",
    "load_xhs_docs",
    "parse_post_row",
]
