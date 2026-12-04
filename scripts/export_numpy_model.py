"""One-off: package all-MiniLM-L6-v2 for the numpy embedder and write data/processed/vectors.npy.

Reads the cached Hugging Face snapshot (no network, no extra packages) and the existing
data/processed/chunks.jsonl. The corpus is NOT refreshed.

    .\\.venv\\Scripts\\python.exe scripts\\export_numpy_model.py
"""
from __future__ import annotations

import json
import shutil
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

import config  # noqa: E402
from pipeline.embedder import NUMPY_DIR, Embedder, NumpyEmbedder  # noqa: E402

DTYPES = {"F32": np.float32, "F16": np.float16}


def snapshot() -> Path:
    from huggingface_hub import snapshot_download

    return Path(snapshot_download(config.EMBEDDING_MODEL_ID, local_files_only=True))


def read_safetensors(path: Path) -> dict[str, np.ndarray]:
    raw = path.read_bytes()
    (hlen,) = struct.unpack("<Q", raw[:8])
    header = json.loads(raw[8 : 8 + hlen])
    base = 8 + hlen
    out = {}
    for name, info in header.items():
        if name == "__metadata__" or info["dtype"] not in DTYPES:
            continue
        a, b = info["data_offsets"]
        out[name] = np.frombuffer(raw[base + a : base + b], dtype=DTYPES[info["dtype"]]).reshape(info["shape"])
    return out


def main() -> None:
    snap = snapshot()
    NUMPY_DIR.mkdir(parents=True, exist_ok=True)
    tensors = read_safetensors(snap / "model.safetensors")
    keep = {
        k.removeprefix("model."): v.astype("float16")
        for k, v in tensors.items()
        if "position_ids" not in k and not k.startswith("pooler")
    }
    np.savez_compressed(NUMPY_DIR / "weights.npz", **keep)
    shutil.copy(snap / "tokenizer.json", NUMPY_DIR / "tokenizer.json")
    print("weights.npz", round((NUMPY_DIR / "weights.npz").stat().st_size / 1e6, 1), "MB,", len(keep), "tensors")

    rows = [json.loads(l) for l in config.CHUNKS_PATH.read_text(encoding="utf-8-sig").splitlines() if l.strip()]
    texts = [r["embed_text"] for r in rows]
    vectors = Embedder().encode(texts).astype("float32")
    np.save(config.PROCESSED_DIR / "vectors.npy", vectors)
    print("vectors.npy", vectors.shape)

    alt = NumpyEmbedder().encode(texts)
    cos = (alt * vectors).sum(axis=1)
    print("min cosine torch vs numpy:", float(cos.min()))
    assert cos.min() > 0.999, "numpy embeddings diverge from torch"


if __name__ == "__main__":
    main()
