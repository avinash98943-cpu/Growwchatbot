"""Tiny exact-cosine vector store (numpy) backed by data/processed.

Replaces ChromaDB at *query time*. With 57 unit-norm vectors a brute-force dot
product is exact, instant, and needs nothing but numpy — no grpc / opentelemetry
native DLLs (blocked by Windows Application Control on managed machines) and a
deploy bundle small enough for Vercel serverless.

Files
    data/processed/vectors.npy   float32 (n, 384), L2-normalised, row i <-> chunks.jsonl line i
    data/processed/chunks.jsonl  chunk metadata (unchanged)
"""
from __future__ import annotations

import json
from functools import lru_cache

import numpy as np

import config

VECTORS_PATH = config.PROCESSED_DIR / "vectors.npy"


class VectorStore:
    def __init__(self) -> None:
        if not VECTORS_PATH.exists() or not config.CHUNKS_PATH.exists():
            raise FileNotFoundError("vectors.npy / chunks.jsonl missing")
        text = config.CHUNKS_PATH.read_text(encoding="utf-8-sig")
        self.rows = [json.loads(line) for line in text.splitlines() if line.strip()]
        self.vectors = np.load(VECTORS_PATH).astype("float32")
        if len(self.rows) != len(self.vectors):
            raise ValueError(
                f"vectors.npy has {len(self.vectors)} rows but chunks.jsonl has {len(self.rows)}"
            )

    def count(self) -> int:
        return len(self.rows)

    def query(self, embedding, n_results: int, scheme_id: str | None = None) -> list[tuple[dict, float]]:
        """Return [(metadata, cosine_distance)] best-first, optionally scheme-filtered."""
        q = np.asarray(embedding, dtype="float32").reshape(-1)
        q = q / (np.linalg.norm(q) or 1.0)
        sims = self.vectors @ q
        order = np.argsort(-sims)
        out: list[tuple[dict, float]] = []
        for i in order:
            meta = self.rows[int(i)]["metadata"]
            if scheme_id and meta["scheme_id"] != scheme_id:
                continue
            out.append((meta, float(1.0 - sims[int(i)])))
            if len(out) >= n_results:
                break
        return out


@lru_cache(maxsize=1)
def get_store() -> VectorStore:
    return VectorStore()
