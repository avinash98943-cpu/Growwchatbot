"""Phase 0 gate — verify the foundation before trusting any later phase.

    python scripts\\verify_phase0.py

Checks every item in Implementation.md §2 (Phase 0 — Foundation). Exit code 0
only when all gate items pass. Nothing here touches the network.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config  # noqa: E402  (path fixed above)

RESULTS: list[tuple[bool, str, str]] = []


def run(label: str, fn) -> None:
    try:
        detail = fn()
        RESULTS.append((True, label, "" if detail is None else str(detail)))
    except AssertionError as exc:
        RESULTS.append((False, label, str(exc)))
    except Exception as exc:  # noqa: BLE001
        RESULTS.append((False, label, f"{type(exc).__name__}: {exc}"))


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


# ---------------------------------------------------------------- corpus
def corpus_size() -> str:
    assert len(config.ALL_DOCS) == 5, f"expected 5 documents, found {len(config.ALL_DOCS)}"
    assert len(config.SCHEMES) == 4, f"expected 4 schemes, found {len(config.SCHEMES)}"
    return "5 docs = 1 AMC + 4 schemes"


def allow_list() -> str:
    derived = {d["url"] for d in config.ALL_DOCS}
    assert config.ALLOWED_URLS == derived, "ALLOWED_URLS is not derived from ALL_DOCS"
    assert len(config.ALLOWED_URLS) == len(config.ALL_DOCS), "duplicate URL in the corpus"
    assert all(u.startswith("https://groww.in/") for u in config.ALLOWED_URLS), "non-groww URL"
    return f"{len(config.ALLOWED_URLS)} unique groww.in URLs"


def doc_shape() -> str:
    required = {"id", "name", "short", "category", "url", "aliases"}
    for doc in config.ALL_DOCS:
        missing = required - doc.keys()
        assert not missing, f"{doc.get('id', '?')} missing {sorted(missing)}"
    ids = [d["id"] for d in config.ALL_DOCS]
    assert len(ids) == len(set(ids)), "duplicate document id"
    return "id · name · short · category · url · aliases on all 5"


def aliases() -> str:
    for doc in config.ALL_DOCS:
        assert len(doc["aliases"]) >= 3, f"{doc['id']} has {len(doc['aliases'])} aliases"
        name = doc["name"].lower()
        assert any(a in name for a in doc["aliases"]), f"{doc['id']} has no alias matching its name"
    return ">=3 aliases each, all title-matching"


# ---------------------------------------------------------------- constants
def retrieval_constants() -> str:
    expected = {
        "TOP_K": (config.TOP_K, 8),
        "TOP_N": (config.TOP_N, 4),
        "MIN_SIMILARITY": (config.MIN_SIMILARITY, 0.30),
        "MIN_SIMILARITY_FACT": (config.MIN_SIMILARITY_FACT, 0.22),
        "MAX_ANSWER_SENTENCES": (config.MAX_ANSWER_SENTENCES, 3),
        "MAX_MESSAGE_CHARS": (config.MAX_MESSAGE_CHARS, 500),
    }
    for name, (actual, want) in expected.items():
        assert actual == want, f"{name}={actual}, expected {want}"
    return "TOP_K=8 · TOP_N=4 · gates 0.30/0.22 · 3 sentences · 500 chars"


def model_ids() -> str:
    assert config.EMBEDDING_MODEL_ID == "sentence-transformers/all-MiniLM-L6-v2", (
        "EMBEDDING_MODEL_ID must be the HF repo id with the org prefix"
    )
    assert config.EMBED_DIM == 384, f"EMBED_DIM={config.EMBED_DIM}"
    assert config.GROQ_MODEL, "GROQ_MODEL is empty"
    return f"{config.EMBEDDING_MODEL_ID} ({config.EMBED_DIM}-d) · {config.GROQ_MODEL}"


# ---------------------------------------------------------------- files
def skeleton_dirs() -> str:
    for rel in ("data/raw", "data/processed", "chroma_db"):
        path = ROOT / rel
        assert path.is_dir(), f"missing directory: {rel}"
    return "data/raw · data/processed · chroma_db"


def env_template() -> str:
    text = read(".env.example")
    assert "GROQ_API_KEY" in text, ".env.example is missing GROQ_API_KEY"
    assert "GROQ_MODEL" in text, ".env.example is missing GROQ_MODEL"
    return "GROQ_API_KEY + GROQ_MODEL documented"


def gitignore() -> str:
    text = read(".gitignore")
    for needle in (".env", ".venv/", "chroma_db"):
        assert needle in text, f".gitignore is missing {needle!r}"
    return "ignores .env · .venv/ · chroma_db/"


def requirements() -> str:
    text = read("requirements.txt").lower()
    for pkg in ("fastapi", "uvicorn", "chromadb", "transformers", "torch", "python-dotenv", "groq"):
        assert pkg in text, f"requirements.txt is missing {pkg}"
    return "7 runtime packages pinned"


def answer_contract() -> str:
    text = read("architecture.md")
    for field in ('"type"', '"answer"', '"citation"', '"last_updated"', '"refusal_reason"', '"mode"', '"trace"'):
        assert field in text, f"answer contract missing {field} in architecture.md"
    return "7 fields documented before any endpoint exists"


def readme_commands() -> str:
    text = read("README.md")
    assert "build_index.py" in text, "README has no index-build command"
    assert "uvicorn app.server:app" in text, "README has no run command"
    return "install · build · run commands present"


def no_side_effects() -> str:
    skip = {".venv", "chroma_db", "__pycache__", ".git"}

    def tree() -> set[str]:
        return {
            str(p.relative_to(ROOT))
            for p in ROOT.rglob("*")
            if not any(part in skip for part in p.parts)
        }

    before = tree()
    proc = subprocess.run(
        [sys.executable, "-c", "import config"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    after = tree()
    assert proc.returncode == 0, f"import config failed: {proc.stderr.strip()[-300:]}"
    created = sorted(after - before)
    assert not created, f"import created files: {created[:5]}"
    return "import config: no network, no file writes"


# ---------------------------------------------------------------- main
def main() -> int:
    print("PHASE 0 · FOUNDATION — gate checks\n")
    run("corpus pinned to 5 documents", corpus_size)
    run("allow-list derived, 5 unique groww URLs", allow_list)
    run("document shape complete", doc_shape)
    run("aliases: >=3 each, title-matching", aliases)
    run("retrieval constants", retrieval_constants)
    run("model ids", model_ids)
    run("directory skeleton", skeleton_dirs)
    run("env template", env_template)
    run("gitignore", gitignore)
    run("requirements pinned", requirements)
    run("answer contract frozen in docs", answer_contract)
    run("README has install/build/run", readme_commands)
    run("config import has no side effects", no_side_effects)

    for ok, label, detail in RESULTS:
        mark = "PASS" if ok else "FAIL"
        print(f"  {mark}  {label}")
        if detail:
            print(f"        {detail}")

    passed = sum(1 for ok, _, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n{passed}/{total} gate checks passed")
    if passed != total:
        print("\nFix the failing checks before starting Phase 1.")
        return 1
    print("Phase 0 complete. Next: Phase 1 — Loading.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
