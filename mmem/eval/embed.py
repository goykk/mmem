"""向量化。

两种实现：
- HashingEmbedder：离线、确定性、不依赖任何外部服务。用于跑通链路与回归，
  不用于任何效果结论。
- OpenAIEmbedder：兼容 OpenAI /v1/embeddings 的真实向量化，配置了才启用。
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol

import httpx

from ..config import settings

_WORD = re.compile(r"[a-zA-Z0-9_]+")
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")


class Embedder(Protocol):
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


def _features(text: str) -> list[str]:
    """中文字符 bigram + 拉丁词。中文按字符切分，避免依赖分词器。"""
    lowered = text.lower()
    feats = _WORD.findall(lowered)
    for run in _CJK_RUN.findall(lowered):
        if len(run) == 1:
            feats.append(run)
        else:
            feats.extend(run[i : i + 2] for i in range(len(run) - 1))
    return feats


class HashingEmbedder:
    """带符号的哈希词袋（sublinear tf + L2 归一化）。

    稳定、无状态、跨机器可复现，代价是语义泛化能力弱：它只对字面重合敏感。
    """

    def __init__(self, dim: int | None = None) -> None:
        self.dim = dim or settings.embed_dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._one(t) for t in texts]

    def _one(self, text: str) -> list[float]:
        counts: dict[int, float] = {}
        for feat in _features(text):
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "big") % self.dim
            sign = 1.0 if digest[4] & 1 else -1.0
            counts[idx] = counts.get(idx, 0.0) + sign

        vec = [0.0] * self.dim
        for idx, raw in counts.items():
            magnitude = abs(raw)
            if magnitude == 0:
                continue
            vec[idx] = math.copysign(1.0 + math.log(magnitude), raw)

        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0:
            return vec
        return [v / norm for v in vec]


class OpenAIEmbedder:
    def __init__(self, model: str = "text-embedding-3-small", dim: int | None = None) -> None:
        if not settings.llm_base_url or not settings.llm_api_key:
            raise RuntimeError("未配置 MMEM_LLM_BASE_URL / MMEM_LLM_API_KEY，无法使用真实向量化")
        self.model = model
        self.dim = dim or settings.embed_dim
        self._base = settings.llm_base_url.rstrip("/")

    def embed(self, texts: list[str]) -> list[list[float]]:
        resp = httpx.post(
            f"{self._base}/embeddings",
            headers={"Authorization": f"Bearer {settings.llm_api_key}"},
            json={"model": self.model, "input": texts, "dimensions": self.dim},
            timeout=60,
        )
        resp.raise_for_status()
        data = resp.json()["data"]
        return [row["embedding"] for row in sorted(data, key=lambda r: r["index"])]


def default_embedder() -> Embedder:
    if settings.llm_base_url and settings.llm_api_key:
        return OpenAIEmbedder()
    return HashingEmbedder()


def to_pg_vector(vec: list[float]) -> str:
    """pgvector 接受字符串形式的向量字面量，省掉 numpy 依赖。"""
    return "[" + ",".join(f"{v:.6f}" for v in vec) + "]"
