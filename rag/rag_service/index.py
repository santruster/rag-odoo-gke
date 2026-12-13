"""In-memory vector index: L2-normalized float32 embeddings in a numpy matrix.

~430 chunks x 1024 dims is ~1.7 MB: a brute-force dot product takes well under 1 ms,
so a vector database would add an operational piece without any measurable gain.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np

from . import artifacts
from .textutil import Chunk


@dataclass
class Hit:
    rank: int
    score: float
    chunk: Chunk


def l2_normalize(matrix: np.ndarray) -> np.ndarray:
    matrix = np.asarray(matrix, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return matrix / norms


class VectorIndex:
    def __init__(self, chunks: list[Chunk], vectors: np.ndarray):
        if len(chunks) != len(vectors):
            raise ValueError(f"index mismatch: {len(chunks)} chunks vs {len(vectors)} vectors")
        self.chunks = chunks
        self.vectors = l2_normalize(vectors)

    def __len__(self) -> int:
        return len(self.chunks)

    def search(self, query_vector: np.ndarray, k: int) -> list[Hit]:
        if not self.chunks:
            return []
        query = l2_normalize(np.asarray(query_vector).reshape(1, -1))[0]
        scores = self.vectors @ query
        order = np.argsort(-scores)[:k]
        return [Hit(rank, float(scores[i]), self.chunks[i]) for rank, i in enumerate(order, start=1)]

    def save(self, folder_uri: str) -> None:
        artifacts.write_npy(artifacts.join(folder_uri, "index.npy"), self.vectors)
        artifacts.write_jsonl(artifacts.join(folder_uri, "chunks.jsonl"), [asdict(c) for c in self.chunks])

    @classmethod
    def load(cls, folder_uri: str) -> VectorIndex:
        chunks = [Chunk(**row) for row in artifacts.read_jsonl(artifacts.join(folder_uri, "chunks.jsonl"))]
        vectors = artifacts.read_npy(artifacts.join(folder_uri, "index.npy"))
        return cls(chunks, vectors)
