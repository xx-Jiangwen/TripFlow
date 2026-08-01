"""RAG 知识库 — Chroma 向量检索"""

import os
import chromadb
from pathlib import Path
from src.models import KnowledgeChunk


class RAGStore:
    """封装 Chroma 向量库的检索"""

    def __init__(self, guide_dir: str = "data/guides", top_k: int = 5):
        self.guide_dir = Path(guide_dir)
        self.top_k = top_k
        # 使用 Chroma 内存模式（无需服务器）
        self.client = chromadb.Client()
        self.collection = self.client.get_or_create_collection(
            name="travel_guides",
            metadata={"hnsw:space": "cosine"},
        )
        self._indexed = False

    def _chunk_md(self, text: str, src: str) -> list[dict]:
        """按标题/段落切分 Markdown 文件"""
        chunks = []
        current_title = "概述"
        current_lines = []

        for line in text.split("\n"):
            if line.startswith("## "):
                if current_lines:
                    content = "\n".join(current_lines).strip()
                    # 跳过纯 Markdown 标题（无实质内容）
                    if content and not content.startswith("# "):
                        chunks.append({
                            "content": content,
                            "metadata": {"title": current_title, "src": src},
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
                    "metadata": {"title": current_title, "src": src},
                })
        return chunks

    def index_all(self):
        """索引所有攻略文件"""
        if self._indexed:
            return
        chunks = []
        for md_path in self.guide_dir.glob("*.md"):
            text = md_path.read_text(encoding="utf-8")
            chunks.extend(self._chunk_md(text, md_path.name))

        if not chunks:
            return

        # Chroma 需要字符串 ID
        ids = [f"chunk_{i}" for i in range(len(chunks))]
        documents = [c["content"] for c in chunks]
        metadatas = [c["metadata"] for c in chunks]

        self.collection.add(
            ids=ids,
            documents=documents,
            metadatas=metadatas,
        )
        self._indexed = True

    def search(self, city: str, topic: str | None = None) -> list[KnowledgeChunk]:
        """检索相关攻略"""
        self.index_all()
        query = f"{city} {topic}" if topic else city

        results = self.collection.query(
            query_texts=[query],
            n_results=min(self.top_k, self.collection.count()),
        )

        chunks = []
        for i in range(len(results["ids"][0])):
            chunks.append(KnowledgeChunk(
                content=results["documents"][0][i],
                src=results["metadatas"][0][i].get("src", ""),
                score=results["distances"][0][i] if results.get("distances") else 0.0,
                metadata=results["metadatas"][0][i],
            ))
        return chunks