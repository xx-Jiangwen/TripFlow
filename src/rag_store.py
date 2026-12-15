"""RAG 知识库 — Chroma 向量检索

两个知识来源：

- ``data/guides/*.md``：早期手写的城市攻略（东京、大阪）。
- ``data/xhs_travel_dataset/``：采集的小红书笔记，32 个国内城市，
  由 ``src/knowledge/`` 解析。原始快照只读，本模块只建派生索引。

**为什么必须按城市过滤**：此前 ``search("成都")`` 会在全部 chunk 上做
纯向量相似度检索。库里只有东京/大阪两篇时，任何查询都必然返回它们——
用户问成都，系统答东京，而且看起来"检索成功"（返回了非空结果）。
这是个安静的严重错误：**返回不相关结果比返回空结果更有害**，因为
下游 planner 会把它当真实依据写进行程。
"""

import os
import chromadb
from pathlib import Path
from src.knowledge.paths import xhs_dir as configured_xhs_dir
from src.models import KnowledgeChunk

# 无城市归属的 chunk 会被排除在按城市检索之外；此处保留常量便于排查。
_UNKNOWN_CITY = ""
_DEFAULT_XHS_DIR = object()


def _city_from_guide_name(filename: str) -> str:
    """从攻略文件名推断城市，如 ``东京攻略.md`` → ``东京``。

    早期攻略以文件名为唯一城市标识。这里只做"去掉后缀"的保守推断：
    推断不出的城市留空，那条 chunk 将不参与按城市检索，而不会张冠李戴。
    """
    stem = Path(filename).stem
    for suffix in ("攻略", "指南", "游记"):
        if stem.endswith(suffix):
            return stem[: -len(suffix)].strip()
    return stem.strip() if len(stem) <= 4 else ""


class RAGStore:
    """封装 Chroma 向量库的检索。

    索引结果在进程内按数据指纹缓存共享。原因：嵌入 154 篇笔记约 1.8s，
    而 ``rag_node`` 每次请求都新建 ``RAGStore()``——不共享的话**每个用户
    请求都要重付一次全量嵌入成本**。实测未优化时单场景耗时从 0.51s
    涨到 3.24s。

    缓存键含数据指纹而非仅路径：采集快照被替换（重跑或换版本）时
    自动重建，不会拿旧索引回答新数据。
    """

    _CACHE: dict[tuple, "RAGStore"] = {}

    def __init__(
        self,
        guide_dir: str = "data/guides",
        top_k: int = 5,
        xhs_dir: str | Path | None | object = _DEFAULT_XHS_DIR,
    ):
        self.guide_dir = Path(guide_dir)
        self.top_k = top_k
        # None 表示不接入采集数据（测试可关掉，避免依赖大目录）
        self.xhs_dir = (
            configured_xhs_dir()
            if xhs_dir is _DEFAULT_XHS_DIR
            else Path(xhs_dir) if xhs_dir else None
        )
        # 使用 Chroma 内存模式（无需服务器）
        self.client = chromadb.Client()
        self.collection = self.client.get_or_create_collection(
            name="travel_guides",
            metadata={"hnsw:space": "cosine"},
        )
        self._indexed = False

    def _fingerprint(self) -> tuple:
        """索引共享键：目录 + 数据指纹（文件大小与修改时间）。

        用文件指纹而不是"索引版本号常量"：常量需要人工记得在数据变更时
        递增，忘了就会静默返回旧索引。指纹由文件系统保证，不需要纪律。
        """
        marks: list[tuple] = []
        posts = (self.xhs_dir / "posts.csv") if self.xhs_dir else None
        if posts and posts.exists():
            st = posts.stat()
            marks.append(("xhs", st.st_size, int(st.st_mtime)))
        if self.guide_dir.exists():
            for p in sorted(self.guide_dir.glob("*.md")):
                st = p.stat()
                marks.append((p.name, st.st_size, int(st.st_mtime)))
        return (str(self.guide_dir), str(self.xhs_dir), tuple(marks))

    def _shared(self) -> "RAGStore | None":
        """命中缓存则返回已建索引的实例。

        只共享"已完成索引"的实例：未建索引的实例共享没有收益，
        反而会让不同调用方看到彼此的中途状态。
        """
        cached = RAGStore._CACHE.get(self._fingerprint())
        if cached is not None and cached._indexed:
            return cached
        return None

    def _chunk_md(self, text: str, src: str) -> list[dict]:
        """按标题/段落切分 Markdown 文件"""
        chunks = []
        current_title = "概述"
        current_lines = []
        city = _city_from_guide_name(src)

        for line in text.split("\n"):
            if line.startswith("## "):
                if current_lines:
                    content = "\n".join(current_lines).strip()
                    # 跳过纯 Markdown 标题（无实质内容）
                    if content and not content.startswith("# "):
                        chunks.append({
                            "content": content,
                            "metadata": {"title": current_title, "src": src, "city": city},
                        })
                current_title = line[3:].strip()
                current_lines = []
            elif line.strip():
                current_lines.append(line)
            else:
                if current_lines:
                    current_lines.append(line)

        if current_lines:
            content = "\n".join(current_lines).strip()
            # 跳过纯 Markdown 标题（无实质内容）
            if content and not content.startswith("# "):
                chunks.append({
                    "content": content,
                    "metadata": {"title": current_title, "src": src, "city": city},
                })
        return chunks

    def index_all(self):
        """建立索引。同一份数据在进程内只嵌入一次（见 ``_CACHE``）。"""
        if self._indexed:
            return
        shared = self._shared()
        if shared is not None:
            # 直接复用已建好的 collection，跳过全部解析与嵌入。
            self.collection = shared.collection
            self._indexed = True
            return

        chunks: list[dict] = []
        for md_path in self.guide_dir.glob("*.md"):
            text = md_path.read_text(encoding="utf-8")
            chunks.extend(self._chunk_md(text, md_path.name))

        chunks.extend(self._load_xhs_chunks())

        if not chunks:
            return

        # Chroma 需要字符串 ID。XHS 文档自带稳定 ID（doc_id），
        # 单条笔记一个 chunk（不再切分）——切分会把一篇连贯攻略拆散，
        # 且笔记本就是围绕一个主题写的，比长文件更适合整体检索。
        ids = [c.get("id") or f"chunk_{i}" for i, c in enumerate(chunks)]
        documents = [c["content"] for c in chunks]
        metadatas = [c["metadata"] for c in chunks]

        self.collection.add(
            ids=ids,
            documents=documents,
            metadatas=metadatas,
        )
        self._indexed = True
        RAGStore._CACHE[self._fingerprint()] = self

    def _load_xhs_chunks(self) -> list[dict]:
        """加载采集的小红书笔记为 chunk。

        只收录"可作为建议引用"的笔记（``is_usable_advice``）：正文过薄或
        仅图片的笔记不作为攻略依据。它们**不是被丢弃**——原始快照仍在
        磁盘上，只是不进检索索引，避免把"相信我，就这么玩"这类口号
        当成规划依据。图片型笔记在首版不做 OCR（路线文档明确不假设）。
        """
        if not self.xhs_dir:
            return []
        from src.knowledge import load_xhs_docs

        try:
            docs = load_xhs_docs(self.xhs_dir)
        except FileNotFoundError:
            # 采集快照缺失时降级为"只有手写攻略"，不让整个检索不可用。
            return []

        return [
            {
                "id": d.doc_id,
                "content": d.searchable_text(),
                "metadata": {
                    **d.to_metadata(),
                    # src 是给人看的来源标识；city 用于检索过滤（必须与
                    # 查询侧的城市字符串完全一致才能命中）
                    "src": d.display_src,
                },
            }
            for d in docs
            if d.is_usable_advice
        ]

    def search(self, city: str, topic: str | None = None) -> list[KnowledgeChunk]:
        """按城市与主题检索攻略。

        **城市作为硬过滤条件**，不是排序偏好。理由：相似度检索在
        "库里没有该城市"时会返回其他城市的结果，且返回非空，下游无法
        分辨"找到了"与"没找到却硬凑"。用 ``where`` 过滤后，无该城市
        数据时如实返回空列表，由上层告诉用户"暂无该城市攻略"。

        刻意**不做"过滤失败就退回无过滤检索"的兜底**：那等于把刚修好的
        缺陷重新打开，而且更隐蔽——正常情况下精确，异常时静默返回
        错城市的结果。宁可直接报错，也不要悄悄答错。
        """
        self.index_all()
        if self.collection.count() == 0:
            return []

        query = f"{city} {topic}" if topic else city

        results = self.collection.query(
            query_texts=[query],
            n_results=min(self.top_k, self.collection.count()),
            where={"city": city} if city else None,
        )

        chunks = []
        ids = results.get("ids") or [[]]
        for i in range(len(ids[0])):
            meta = results["metadatas"][0][i] or {}
            chunks.append(KnowledgeChunk(
                content=results["documents"][0][i],
                src=meta.get("src", ""),
                score=results["distances"][0][i] if results.get("distances") else 0.0,
                metadata=meta,
            ))
        return chunks
