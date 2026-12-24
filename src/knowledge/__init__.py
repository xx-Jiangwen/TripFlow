"""小红书攻略快照的解析与只读检索。

本包只读采集文件，不启动向量库，也不提供写接口；planner 与 guide-search
插件共用同一份快照与解析逻辑。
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
