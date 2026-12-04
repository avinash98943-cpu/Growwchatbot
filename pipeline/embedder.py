"""Embedding backends — all-MiniLM-L6-v2.

Two interchangeable backends producing the same vectors (mean pooling over the
attention mask, then L2 normalisation):

* `Embedder`       transformers + torch. Used locally when torch loads.
* `NumpyEmbedder`  pure numpy forward pass + `tokenizers`. Used on Vercel (torch is far
                   over the function-size limit) and on machines whose application-control
                   policy blocks torch / native DLLs.

We deliberately avoid the `sentence-transformers` wrapper: it pulls in
scikit-learn -> scipy, whose native DLL is blocked by application-control policy
on some managed Windows machines.
"""
from __future__ import annotations

import os

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

from functools import lru_cache

import numpy as np

import config


class Embedder:
    def __init__(self, model_name: str = config.EMBEDDING_MODEL_ID, max_length: int = 256):
        import torch
        from transformers import AutoModel, AutoTokenizer

        self._torch = torch
        # Offline-first: if the weights are cached, never wait on the Hugging Face
        # hub (corporate proxies can stall the update check for minutes).
        try:
            self.tokenizer = AutoTokenizer.from_pretrained(model_name, local_files_only=True)
            self.model = AutoModel.from_pretrained(model_name, local_files_only=True)
        except Exception:
            self.tokenizer = AutoTokenizer.from_pretrained(model_name)
            self.model = AutoModel.from_pretrained(model_name)
        self.model.eval()
        self.max_length = max_length
        self.dim = int(self.model.config.hidden_size)

    def encode(self, texts: list[str], batch_size: int = 32, show_progress: bool = False) -> np.ndarray:
        torch = self._torch
        vectors: list[np.ndarray] = []
        total = len(texts)
        for start in range(0, total, batch_size):
            batch = texts[start : start + batch_size]
            encoded = self.tokenizer(
                batch,
                padding=True,
                truncation=True,
                max_length=self.max_length,
                return_tensors="pt",
            )
            with torch.no_grad():
                output = self.model(**encoded)
            mask = encoded["attention_mask"].unsqueeze(-1).float()
            summed = (output.last_hidden_state * mask).sum(dim=1)
            pooled = summed / mask.sum(dim=1).clamp(min=1e-9)
            normalised = torch.nn.functional.normalize(pooled, p=2, dim=1)
            vectors.append(normalised.cpu().numpy())
            if show_progress:
                print(f"  encoded  {min(start + batch_size, total):>4}/{total}", end="\r")
        if show_progress:
            print()
        return np.vstack(vectors) if vectors else np.zeros((0, self.dim), dtype=np.float32)


NUMPY_DIR = config.ROOT / "models" / "minilm"


def _erf(x: np.ndarray) -> np.ndarray:
    # Abramowitz & Stegun 7.1.26 (|error| < 1.5e-7) — avoids scipy, whose DLL is policy-blocked.
    sign = np.sign(x)
    x = np.abs(x)
    t = 1.0 / (1.0 + 0.3275911 * x)
    poly = ((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592
    return sign * (1.0 - poly * t * np.exp(-x * x))


def _layer_norm(x: np.ndarray, w: np.ndarray, b: np.ndarray, eps: float = 1e-12) -> np.ndarray:
    mu = x.mean(-1, keepdims=True)
    var = ((x - mu) ** 2).mean(-1, keepdims=True)
    return (x - mu) / np.sqrt(var + eps) * w + b


class NumpyEmbedder:
    """all-MiniLM-L6-v2 forward pass in numpy (+ `tokenizers`): no torch, no onnx.

    Weights live in models/minilm/ (fp16 npz + tokenizer.json), written once by
    scripts/export_numpy_model.py from the cached Hugging Face snapshot.
    """

    HEADS = 12

    def __init__(self, directory=NUMPY_DIR, max_length: int = 256):
        from tokenizers import Tokenizer

        self.tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=max_length)
        self.tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
        with np.load(directory / "weights.npz") as z:
            self.w = {k: z[k].astype("float32") for k in z.files}
        self.layers = 1 + max(int(k.split(".")[2]) for k in self.w if k.startswith("encoder.layer."))
        self.dim = config.EMBED_DIM

    def _forward(self, ids: np.ndarray, mask: np.ndarray) -> np.ndarray:
        w = self.w
        n, seq = ids.shape
        h = self.HEADS
        x = (
            w["embeddings.word_embeddings.weight"][ids]
            + w["embeddings.position_embeddings.weight"][np.arange(seq)][None]
            + w["embeddings.token_type_embeddings.weight"][0][None, None]
        )
        x = _layer_norm(x, w["embeddings.LayerNorm.weight"], w["embeddings.LayerNorm.bias"])
        bias = (1.0 - mask[:, None, None, :].astype("float32")) * -1e9
        d = x.shape[-1]
        dh = d // h
        for i in range(self.layers):
            p = f"encoder.layer.{i}."

            def lin(t, name):
                return t @ w[p + name + ".weight"].T + w[p + name + ".bias"]

            def split(t):
                return t.reshape(n, seq, h, dh).transpose(0, 2, 1, 3)

            q, k, v = (split(lin(x, f"attention.self.{s}")) for s in ("query", "key", "value"))
            scores = q @ k.transpose(0, 1, 3, 2) / np.sqrt(dh) + bias
            scores = scores - scores.max(-1, keepdims=True)
            probs = np.exp(scores)
            probs /= probs.sum(-1, keepdims=True)
            ctx = (probs @ v).transpose(0, 2, 1, 3).reshape(n, seq, d)
            x = _layer_norm(
                lin(ctx, "attention.output.dense") + x,
                w[p + "attention.output.LayerNorm.weight"],
                w[p + "attention.output.LayerNorm.bias"],
            )
            inter = lin(x, "intermediate.dense")
            inter = 0.5 * inter * (1.0 + _erf(inter / np.sqrt(2.0)))
            x = _layer_norm(
                lin(inter, "output.dense") + x,
                w[p + "output.LayerNorm.weight"],
                w[p + "output.LayerNorm.bias"],
            )
        return x

    def encode(self, texts: list[str], batch_size: int = 32, show_progress: bool = False) -> np.ndarray:
        vectors: list[np.ndarray] = []
        for start in range(0, len(texts), batch_size):
            enc = self.tokenizer.encode_batch(texts[start : start + batch_size])
            ids = np.array([e.ids for e in enc], dtype=np.int64)
            mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
            hidden = self._forward(ids, mask)
            m = mask[..., None].astype("float32")
            pooled = (hidden * m).sum(axis=1) / np.clip(m.sum(axis=1), 1e-9, None)
            pooled = pooled / np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12, None)
            vectors.append(pooled.astype("float32"))
        return np.vstack(vectors) if vectors else np.zeros((0, self.dim), dtype=np.float32)


@lru_cache(maxsize=1)
def get_embedder():
    """torch backend when available; numpy backend if EMBEDDER=numpy or torch can't load."""
    if os.environ.get("EMBEDDER", "").lower() == "numpy":
        return NumpyEmbedder()
    try:
        import torch  # noqa: F401
        import transformers  # noqa: F401
    except Exception:
        return NumpyEmbedder()
    return Embedder()
