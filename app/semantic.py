"""轻量语义层：离线哈希向量 + 内存余弦检索 + 可插拔 SemanticRanker。

设计约束（见 docs/RAG_DESIGN.md）：
- 零新增依赖：只用标准库（hashlib / math / re），不用 numpy/sklearn；
- 确定性：必须用 hashlib.blake2b 而非内置 hash()（后者进程间随机化，破坏测试与缓存）；
- 可插拔：EmbeddingProvider / VectorIndex 以协议描述，默认实现可离线运行；
- 语义只在候选内重排，不参与目的地/预算等硬过滤（过滤型约束先于打分）。

哈希向量是"词面/字符相似"而非真正的语义理解，必须与规则分融合，不能单独排序。
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol

from app.models import Feedback, Listing, UserPreference
from app.recommender import ScoreBreakdown

DIM = 256
_SEED = 0x484f4d45  # "HOME"，固定盐，保证跨进程稳定


class EmbeddingProvider(Protocol):
    """把文本映射为定长向量；name/dim 用于缓存键与版本隔离。"""

    name: str
    dim: int

    def embed(self, text: str) -> list[float]:
        ...


class HashEmbedding:
    """字符 n-gram + blake2b 分桶 + L2 归一化。

    中文以单字 + 相邻双字为 token，避免引入分词依赖；英文/数字按 \\w+ 切分。
    同一 token 可落多个桶（blake2b 不同摘要字节），降低哈希碰撞带来的噪声。
    """

    name = "hash-ngram-v1"
    dim = DIM

    def _tokens(self, text: str) -> list[str]:
        text = (text or "").strip().lower()
        if not text:
            return []
        tokens: list[str] = []
        # 连续中文按字与双字切分
        for run in re.findall(r"[\u4e00-\u9fff]+", text):
            tokens.extend(run)
            tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
        # 英文 / 数字整词
        tokens.extend(re.findall(r"[a-z0-9]+", text))
        return tokens

    def embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        tokens = self._tokens(text)
        if not tokens:
            return vec
        for token in tokens:
            digest = hashlib.blake2b(
                token.encode("utf-8"), digest_size=8, key=_SEED.to_bytes(4, "big")
            ).digest()
            # 两个独立桶，token 重复出现时加权（词频）
            for byte in (digest[0], digest[4]):
                vec[byte % self.dim] += 1.0
        norm = math.sqrt(sum(value * value for value in vec))
        if norm > 0:
            vec = [value / norm for value in vec]
        return vec


def cosine(a: list[float], b: list[float]) -> float:
    """余弦相似度；哈希向量已归一化时等价于点积，但保留范数计算以兼容其他 provider。"""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class VectorIndex(Protocol):
    """向量检索接口；默认内存实现，未来可替换为 pgvector 而不动上层。"""

    def search(self, query: str, limit: int = 5) -> list[tuple[int, float]]:
        ...


class InMemoryIndex:
    """房源向量常驻内存，暴力余弦 Top-K（40 条微秒级）。"""

    def __init__(self, listings: list[Listing], provider: EmbeddingProvider | None = None):
        self.provider = provider or HashEmbedding()
        self._vecs: dict[int, list[float]] = {}
        for item in listings:
            self._vecs[item.id] = self.provider.embed(self.document_text(item))
        self._ids = sorted(self._vecs)

    @staticmethod
    def document_text(listing: Listing) -> str:
        """房源文档串：标题权重最高（重复一次），其次位置与标签、描述。"""
        return " ".join([
            listing.title, listing.title,
            listing.location,
            " ".join(listing.tags),
            listing.description,
        ])

    def search(self, query: str, limit: int = 5) -> list[tuple[int, float]]:
        if limit <= 0:
            return []
        q = self.provider.embed(query)
        scored = [(lid, cosine(q, vec)) for lid, vec in self._vecs.items()]
        scored.sort(key=lambda pair: (-pair[1], pair[0]))
        return [(lid, round(score, 6)) for lid, score in scored[:limit]]


def query_text(pref: UserPreference) -> str:
    """把结构化偏好拼成检索串：目的地 + 标签 + 预算档位。"""
    parts: list[str] = []
    if pref.destination:
        parts.append(pref.destination)
    parts.extend(pref.tags)
    return " ".join(parts)


class SemanticRanker:
    """实现 Ranker 协议：返回 0-1 的查询-房源相似度，供 blend() 融合。"""

    name = "semantic-hash"

    def __init__(self, index: VectorIndex | None = None, provider: EmbeddingProvider | None = None):
        self.provider = provider or HashEmbedding()
        self._index = index
        self._listings: list[Listing] = []

    def fit(self, listings: list[Listing]) -> "SemanticRanker":
        """用当前房源集合建立索引；房源变更（上下架/编辑）后需重新 fit。"""
        self._listings = list(listings)
        self._index = InMemoryIndex(self._listings, self.provider)
        return self

    def score(
        self,
        listing: Listing,
        pref: UserPreference,
        feedback: list[Feedback],
        base: ScoreBreakdown,
    ) -> float:
        if self._index is None:
            self.fit(self._listings or [listing])
        q = self.provider.embed(query_text(pref))
        doc = self.provider.embed(InMemoryIndex.document_text(listing))
        return max(0.0, min(1.0, cosine(q, doc)))


def semantic_search(
    query: str, listings: list[Listing], limit: int = 5,
    provider: EmbeddingProvider | None = None,
) -> list[dict]:
    """供 Agent/客服工具调用：Top-K 命中 + 可读片段 + 相似度。"""
    if not (query or "").strip():
        return []   # 空查询无语义，返回空而非任意 Top-K
    index = InMemoryIndex(listings, provider)
    by_id = {item.id: item for item in listings}
    rows: list[dict] = []
    for lid, score in index.search(query, limit):
        item = by_id.get(lid)
        if item is None:
            continue
        rows.append({
            "id": lid,
            "title": item.title,
            "location": item.location,
            "tags": item.tags,
            "price_per_night": item.price_per_night,
            "snippet": (item.description or item.title)[:120],
            "semantic_score": score,
        })
    return rows
