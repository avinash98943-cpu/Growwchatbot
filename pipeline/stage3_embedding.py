"""STAGE 3 — EMBEDDING.

Encodes every chunk with all-MiniLM-L6-v2 (384-d) and persists the vectors in
ChromaDB using cosine distance.

Run:
    python -m pipeline.stage3_embedding
    python -m pipeline.stage3_embedding --verify
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from functools import lru_cache

import config
from pipeline.embedder import get_embedder


@lru_cache(maxsize=1)
def get_client():
    import chromadb

    config.CHROMA_DIR.mkdir(parents=True, exist_ok=True)
    return chromadb.PersistentClient(path=str(config.CHROMA_DIR))


def _create_collection(client):
    """Create a cosine collection across Chroma API versions."""
    try:
        return client.create_collection(
            name=config.COLLECTION_NAME,
            configuration={"hnsw": {"space": "cosine"}},
        )
    except Exception:  # older/newer signature
        return client.create_collection(
            name=config.COLLECTION_NAME,
            metadata={"hnsw:space": "cosine"},
        )


def build() -> int:
    if not config.CHUNKS_PATH.exists():
        raise SystemExit("chunks.jsonl missing — run stage 2 first.")

    chunks = [json.loads(l) for l in config.CHUNKS_PATH.read_text(encoding="utf-8").splitlines() if l]
    if not chunks:
        raise SystemExit("No chunks to embed.")

    print(f"  model    {config.EMBEDDING_MODEL} (dim={config.EMBED_DIM})")
    started = time.perf_counter()
    embedder = get_embedder()
    texts = [c["embed_text"] for c in chunks]
    vectors = embedder.encode(texts, batch_size=32, show_progress=True)

    # Query-time store: exact numpy cosine over vectors.npy (see pipeline/vector_store.py).
    import numpy as np

    np.save(config.PROCESSED_DIR / "vectors.npy", vectors.astype("float32"))
    count = len(chunks)

    # ChromaDB copy is optional now (retrieval no longer needs it); skip if it can't load.
    try:
        client = get_client()
        try:
            client.delete_collection(config.COLLECTION_NAME)
        except Exception:
            pass
        collection = _create_collection(client)
        batch = 128
        for i in range(0, len(chunks), batch):
            window = chunks[i : i + batch]
            collection.add(
                ids=[c["chunk_id"] for c in window],
                documents=[c["embed_text"] for c in window],
                embeddings=vectors[i : i + batch].tolist(),
                metadatas=[c["metadata"] for c in window],
            )
            print(f"  embedded {min(i + batch, len(chunks)):>4}/{len(chunks)}", end="\r")
    except Exception as exc:  # noqa: BLE001
        print(f"  (ChromaDB skipped: {type(exc).__name__}) — vectors.npy written")

    elapsed = time.perf_counter() - started
    manifest = {
        "collection": config.COLLECTION_NAME,
        "embedding_model": config.EMBEDDING_MODEL,
        "dimension": int(vectors.shape[1]),
        "chunks": count,
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "seconds": round(elapsed, 1),
        "space": "cosine",
    }
    (config.PROCESSED_DIR / "index_manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    print(f"\n  wrote {count} vectors to chroma_db/ in {elapsed:.1f}s")
    return count


def verify() -> None:
    import numpy as np

    client = get_client()
    collection = client.get_collection(config.COLLECTION_NAME)
    count = collection.count()
    chunks = [json.loads(l) for l in config.CHUNKS_PATH.read_text(encoding="utf-8").splitlines() if l]
    print(f"STAGE 3 · EMBEDDING — collection '{config.COLLECTION_NAME}'")
    print(f"  vectors   {count}")
    print(f"  chunks    {len(chunks)}")
    print(f"  model     {config.EMBEDDING_MODEL} ({config.EMBED_DIM}-d)")
    assert count == len(chunks), "vector count does not match chunk count"

    payload = collection.get(include=["embeddings", "documents", "metadatas"])
    vectors = np.asarray(payload["embeddings"], dtype="float32")
    dim = int(vectors.shape[1])
    norms = np.linalg.norm(vectors, axis=1)
    print(f"  dimension {dim}")
    print(f"  norm      min={norms.min():.6f} max={norms.max():.6f}")
    assert dim == config.EMBED_DIM, f"dimension is {dim}, expected {config.EMBED_DIM}"
    assert np.allclose(norms, 1.0, atol=1e-3), "not every vector is L2-normalised"

    # The store must hold exactly what Phase 2 produced: the prefixed embed_text
    # and the full metadata block (citation, fact type, performance flag).
    by_id = {c["chunk_id"]: c for c in chunks}
    assert set(payload["ids"]) == set(by_id), "stored ids differ from chunks.jsonl"
    for chunk_id, document, metadata in zip(payload["ids"], payload["documents"], payload["metadatas"]):
        chunk = by_id[chunk_id]
        assert document == chunk["embed_text"], f"{chunk_id} stores the wrong document"
        for key, value in chunk["metadata"].items():
            assert metadata.get(key) == value, f"{chunk_id} metadata.{key} is stale"

    manifest_path = config.PROCESSED_DIR / "index_manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert manifest.get("chunks") == count, "index_manifest.json count is stale"
        assert manifest.get("dimension") == dim, "index_manifest.json dimension is stale"
        print(f"  manifest  {manifest.get('built_at')} · {manifest.get('seconds')}s")

    sample = payload["documents"][0] if payload["documents"] else ""
    print(f"  sample    {sample[:120]}...")
    print("OK: every chunk has exactly one unit-norm vector with matching metadata.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage 3 — embed chunks into ChromaDB")
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args(argv)
    if args.verify:
        verify()
    else:
        build()
    return 0


if __name__ == "__main__":
    sys.exit(main())
