"""Phase 3 gate — verify the Embedding stage before trusting retrieval.

    python scripts\\verify_phase3.py

Checks every item in Implementation.md §5 (Phase 3 — Embedding):

* vector count equals chunk count exactly
* dimension is 384 and every vector is L2-normalised
* the store holds the exact `embed_text` and metadata Phase 2 produced
* a rebuild is idempotent (same count, same vectors)
* the recorded build time is inside the 3-minute budget
* a warm start needs no network (encodes with HF_HUB_OFFLINE=1)

The last two checks load the model, so this gate takes ~20–40 s.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from pipeline.stage3_embedding import build, get_client  # noqa: E402

RESULTS: list[tuple[bool, str, str]] = []
BUILD_BUDGET_SECONDS = 180


def run(label: str, fn) -> None:
    try:
        detail = fn()
        RESULTS.append((True, label, "" if detail is None else str(detail)))
    except AssertionError as exc:
        RESULTS.append((False, label, str(exc)))
    except Exception as exc:  # noqa: BLE001
        RESULTS.append((False, label, f"{type(exc).__name__}: {exc}"))


def chunks() -> list[dict]:
    assert config.CHUNKS_PATH.exists(), "chunks.jsonl missing — run Phase 2 first"
    return [json.loads(line) for line in config.CHUNKS_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]


def manifest() -> dict:
    path = config.PROCESSED_DIR / "index_manifest.json"
    assert path.exists(), "index_manifest.json missing — run stage3_embedding first"
    return json.loads(path.read_text(encoding="utf-8"))


def collection():
    return get_client().get_collection(config.COLLECTION_NAME)


# ---------------------------------------------------------------- checks
def artifact() -> str:
    col = collection()
    count = col.count()
    assert count == len(chunks()), f"collection has {count} vectors, chunks.jsonl has {len(chunks())}"
    return f"{count} vectors == {count} chunks"


def manifest_fields() -> str:
    data = manifest()
    assert data.get("collection") == config.COLLECTION_NAME, "manifest collection name drifted"
    assert data.get("embedding_model") == config.EMBEDDING_MODEL, "manifest model id drifted"
    assert data.get("dimension") == config.EMBED_DIM, f"manifest dimension is {data.get('dimension')}"
    assert data.get("chunks") == len(chunks()), "manifest chunk count is stale"
    datetime.strptime(data["built_at"], "%Y-%m-%d %H:%M:%S")  # raises if malformed
    assert data.get("seconds", 0) > 0, "manifest build time missing"
    return f"{data['chunks']} vectors · {data['dimension']}-d · built {data['built_at']}"


def vectors() -> str:
    payload = collection().get(include=["embeddings"])
    matrix = np.asarray(payload["embeddings"], dtype="float32")
    assert matrix.ndim == 2, "embeddings are not a matrix"
    assert matrix.shape[1] == config.EMBED_DIM, f"dimension {matrix.shape[1]} != {config.EMBED_DIM}"
    assert np.isfinite(matrix).all(), "embeddings contain NaN or inf"
    norms = np.linalg.norm(matrix, axis=1)
    worst = float(np.abs(norms - 1.0).max())
    assert worst <= 1e-3, f"worst |‖v‖-1| = {worst:.6f}"
    return f"{matrix.shape[0]} × {matrix.shape[1]} · unit norm within {worst:.1e}"


def cosine_space() -> str:
    col = collection()
    space = None
    try:
        space = col.configuration["hnsw"]["space"]
    except Exception:  # noqa: BLE001 - older Chroma exposes metadata instead
        space = (col.metadata or {}).get("hnsw:space")
    assert space == "cosine", f"collection space is {space!r}, expected 'cosine'"
    return "hnsw space = cosine"


def documents_match() -> str:
    rows = chunks()
    payload = collection().get(include=["documents"])
    stored = dict(zip(payload["ids"], payload["documents"]))
    assert set(stored) == {c["chunk_id"] for c in rows}, "stored ids differ from chunks.jsonl"
    for chunk in rows:
        assert stored[chunk["chunk_id"]] == chunk["embed_text"], (
            f"{chunk['chunk_id']} stores a different document than embed_text"
        )
    return "every stored document is the chunk's embed_text"


def metadata_sync() -> str:
    rows = chunks()
    payload = collection().get(include=["metadatas"])
    stored = dict(zip(payload["ids"], payload["metadatas"]))
    for chunk in rows:
        meta = stored[chunk["chunk_id"]]
        for key, value in chunk["metadata"].items():
            assert meta.get(key) == value, f"{chunk['chunk_id']} metadata.{key} is stale"
    return f"{len(rows)} metadata blocks match chunks.jsonl"


def idempotent() -> str:
    col = collection()
    before_count = col.count()
    sample_id = chunks()[0]["chunk_id"]
    before = np.asarray(col.get(ids=[sample_id], include=["embeddings"])["embeddings"])[0]

    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        build()

    col = collection()
    after_count = col.count()
    after = np.asarray(col.get(ids=[sample_id], include=["embeddings"])["embeddings"])[0]
    assert after_count == before_count, f"rebuild changed the count: {before_count} -> {after_count}"
    assert np.allclose(before, after, atol=1e-6), "rebuild changed a vector"
    return f"rebuild kept {after_count} vectors and identical values"


def build_budget() -> str:
    seconds = float(manifest().get("seconds", 0))
    assert seconds <= BUILD_BUDGET_SECONDS, f"build took {seconds:.1f}s, budget {BUILD_BUDGET_SECONDS}s"
    return f"{seconds:.1f}s ≤ {BUILD_BUDGET_SECONDS}s"


def warm_start_offline() -> str:
    code = (
        "import numpy as np\n"
        "from pipeline.embedder import get_embedder\n"
        "v = get_embedder().encode(['exit load for HDFC ELSS'])\n"
        "print(v.shape[1], round(float(np.linalg.norm(v[0])), 6))\n"
    )
    env = {
        **os.environ,
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "PYTHONPATH": str(ROOT),
    }
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=BUILD_BUDGET_SECONDS,
    )
    assert proc.returncode == 0, (
        "offline encode failed — the model is not cached locally: "
        + (proc.stderr.strip().splitlines() or ["unknown error"])[-1]
    )
    parts = proc.stdout.strip().split()
    assert parts and parts[0] == str(config.EMBED_DIM), f"offline encode printed {proc.stdout!r}"
    return f"encoded offline · {parts[0]}-d · norm {parts[1]}"


# ---------------------------------------------------------------- main
def main() -> int:
    print("PHASE 3 · EMBEDDING — gate checks\n")
    run("collection count == chunk count", artifact)
    run("index manifest complete", manifest_fields)
    run("dimension and unit norm", vectors)
    run("cosine space", cosine_space)
    run("stored documents == embed_text", documents_match)
    run("metadata in sync", metadata_sync)
    run("rebuild is idempotent", idempotent)
    run("build time within budget", build_budget)
    run("warm start needs no network", warm_start_offline)

    for ok, label, detail in RESULTS:
        print(f"  {'PASS' if ok else 'FAIL'}  {label}")
        if detail:
            print(f"        {detail}")

    passed = sum(1 for ok, _, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n{passed}/{total} gate checks passed")
    if passed != total:
        print("\nFix the failing checks before starting Phase 4.")
        return 1
    print("Phase 3 complete. Next: Phase 4 — Retrieval.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
