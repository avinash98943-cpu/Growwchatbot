"""Phase 2 gate — verify the Chunking stage before trusting embedding.

    python scripts\\verify_phase2.py

Checks every item in Implementation.md §4 (Phase 2 — Chunking). The final check
re-chunks documents.jsonl in-process and compares the result with chunks.jsonl,
so a stale artifact fails the gate instead of quietly reaching the vector store.

No network access and no embeddings: this verifier only reads Phase 1 and 2 files.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from pipeline.normalize import token_len  # noqa: E402
from pipeline.stage2_chunking import chunk_document  # noqa: E402

RESULTS: list[tuple[bool, str, str]] = []

CHUNK_ID_RE = re.compile(r"^[a-z0-9-]+::[a-z0-9-]+::\d{3}$")
NOISE_SECTIONS = {"Exit Load"}  # dated historical rows, superseded by the fact chunk


def run(label: str, fn) -> None:
    try:
        detail = fn()
        RESULTS.append((True, label, "" if detail is None else str(detail)))
    except AssertionError as exc:
        RESULTS.append((False, label, str(exc)))
    except Exception as exc:  # noqa: BLE001
        RESULTS.append((False, label, f"{type(exc).__name__}: {exc}"))


def load_jsonl(path: Path) -> list[dict]:
    assert path.exists(), f"{path.name} missing — run the earlier stage first"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def documents() -> list[dict]:
    return load_jsonl(config.DOCS_PATH)


def chunks() -> list[dict]:
    return load_jsonl(config.CHUNKS_PATH)


# ---------------------------------------------------------------- checks
def artifact() -> str:
    rows = chunks()
    assert 50 <= len(rows) <= 70, f"{len(rows)} chunks, expected ~57"
    ids = {c["metadata"]["scheme_id"] for c in rows}
    expected = {d["id"] for d in config.ALL_DOCS}
    assert ids == expected, f"chunk schemes differ from the corpus: {ids ^ expected}"
    facts = sum(1 for c in rows if c["metadata"]["chunk_type"] == "fact")
    assert facts >= 30, f"only {facts} fact chunks"
    return f"{len(rows)} chunks · {facts} facts · 5 documents"


def unique_ids() -> str:
    rows = chunks()
    ids = [c["chunk_id"] for c in rows]
    assert len(ids) == len(set(ids)), "duplicate chunk_id"
    for c in rows:
        assert CHUNK_ID_RE.match(c["chunk_id"]), f"malformed chunk_id: {c['chunk_id']}"
        assert c["metadata"]["chunk_id"] == c["chunk_id"], "metadata chunk_id drifted"
        assert c["metadata"]["ordinal"] >= 1, "ordinal must be 1-based"
    return f"{len(ids)} unique ids in scheme::section::NNN form"


def token_cap() -> str:
    rows = chunks()
    over = [c["chunk_id"] for c in rows if c["metadata"]["token_count"] > config.CHUNK_MAX_TOKENS]
    assert not over, f"{len(over)} chunks over {config.CHUNK_MAX_TOKENS} tokens: {over[:3]}"
    for c in rows:
        assert c["metadata"]["token_count"] == token_len(c["text"]), (
            f"{c['chunk_id']} token_count is stale"
        )
        assert c["metadata"]["token_count"] >= 3, f"{c['chunk_id']} is too short to be useful"
    sizes = sorted(c["metadata"]["token_count"] for c in rows)
    return f"min={sizes[0]} mean={sum(sizes) // len(sizes)} max={sizes[-1]} · cap {config.CHUNK_MAX_TOKENS}"


def context_prefix() -> str:
    for c in chunks():
        m = c["metadata"]
        expected = f"{m['scheme_name']} \u00b7 {m['section']} \u2014 {c['text']}"
        assert c["embed_text"] == expected, f"{c['chunk_id']} has a bad embed_text prefix"
        assert c["embed_text"].startswith(m["scheme_name"]), (
            f"{c['chunk_id']} embed_text does not start with the scheme name"
        )
    return "every embed_text = scheme · section — text"


def provenance() -> str:
    docs = {d["doc_id"]: d for d in documents()}
    for c in chunks():
        m = c["metadata"]
        assert m["source_url"] in config.ALLOWED_URLS, f"{c['chunk_id']} cites a non-allowed URL"
        assert m["source_url"] == docs[m["scheme_id"]]["url"], f"{c['chunk_id']} cites the wrong page"
        assert m["fetched_at"] == docs[m["scheme_id"]]["fetched_at"], f"{c['chunk_id']} date drifted"
    return "source_url ∈ allow-list · matches the owning document"


def text_in_metadata() -> str:
    for c in chunks():
        assert c["metadata"]["text"] == c["text"], f"{c['chunk_id']} metadata.text drifted"
        assert c["text"].strip(), f"{c['chunk_id']} has empty text"
    return "text copied into metadata on every chunk"


def fact_coverage() -> str:
    docs = {d["doc_id"]: d for d in documents()}
    rows = chunks()
    for doc in docs.values():
        for fact in doc["facts"]:
            matches = [
                c for c in rows
                if c["metadata"]["scheme_id"] == doc["doc_id"]
                and c["metadata"]["chunk_type"] == "fact"
                and c["metadata"]["fact_type"] == fact["fact_type"]
            ]
            assert len(matches) == 1, (
                f"{doc['doc_id']}/{fact['fact_type']} has {len(matches)} fact chunks, expected 1"
            )
    elss_exit = next(
        c for c in rows
        if c["metadata"]["scheme_id"] == "hdfc-elss" and c["metadata"]["fact_type"] == "exit_load"
    )
    assert "no exit load" in elss_exit["text"].lower(), "ELSS Nil exit load was not rendered"
    lock = next(
        c for c in rows
        if c["metadata"]["scheme_id"] == "hdfc-elss" and c["metadata"]["fact_type"] == "lock_in"
    )
    assert "3-year lock-in" in lock["text"], "ELSS lock-in chunk is wrong"
    return "36 facts → 36 fact chunks, one each · ELSS Nil + lock-in correct"


def self_contained() -> str:
    for c in chunks():
        if c["metadata"]["chunk_type"] != "fact":
            continue
        text = c["text"]
        assert text.endswith("."), f"{c['chunk_id']} is not a sentence"
        assert c["metadata"]["scheme_name"] in text, f"{c['chunk_id']} does not name its scheme"
        has_value = (
            bool(re.search(r"\d", text))
            or "no exit load" in text.lower()
            or bool(re.search(r"\b(very high|high|moderate|low)\s+risk\b", text, re.I))
        )
        assert has_value, f"{c['chunk_id']} carries no value"
    return "every fact chunk names its scheme and carries a value"


def noise_sections() -> str:
    rows = chunks()
    docs = {d["doc_id"]: d for d in documents()}
    for c in rows:
        m = c["metadata"]
        assert m["section"] not in NOISE_SECTIONS, f"{c['chunk_id']} kept a historical section"
        if docs[m["scheme_id"]]["doc_type"] == "scheme" and m["chunk_type"] == "prose":
            assert m["section"] != "Fund details", f"{c['chunk_id']} kept the hero stat cards"
    amc_sections = {c["metadata"]["section"] for c in rows if c["metadata"]["scheme_id"] == "hdfc-amc"}
    assert "AMC overview" in amc_sections, "AMC overview section is missing"
    return "hero stat cards and historical exit-load rows excluded"


def performance_tag() -> str:
    for c in chunks():
        m = c["metadata"]
        if m["chunk_type"] == "fact":
            assert not m["is_performance"], f"{c['chunk_id']} fact is wrongly tagged as performance"
        low = c["text"].lower()
        if "benchmark" in low or "total return index" in low:
            assert not m["is_performance"], f"{c['chunk_id']} benchmark text tagged as performance"
        if "taxed" in low:
            assert not m["is_performance"], f"{c['chunk_id']} tax text tagged as performance"
    return "no facts, benchmarks or tax text tagged as performance"


def reproducible() -> str:
    """Re-chunk documents.jsonl and compare — catches a stale chunks.jsonl."""
    fresh: list[dict] = []
    for doc in documents():
        fresh.extend(chunk_document(doc))
    stored = chunks()
    assert len(fresh) == len(stored), f"fresh chunking produced {len(fresh)} vs {len(stored)} stored"
    for new, old in zip(fresh, stored):
        assert new["chunk_id"] == old["chunk_id"], f"chunk order drifted at {new['chunk_id']}"
        assert new["text"] == old["text"], f"{new['chunk_id']} text differs from a fresh build"
        assert new["embed_text"] == old["embed_text"], f"{new['chunk_id']} embed_text differs"
        assert new["metadata"]["is_performance"] == old["metadata"]["is_performance"], (
            f"{new['chunk_id']} performance tag differs"
        )
    return "chunks.jsonl matches a fresh chunking of documents.jsonl"


# ---------------------------------------------------------------- main
def main() -> int:
    print("PHASE 2 · CHUNKING — gate checks\n")
    run("chunk artifact", artifact)
    run("unique, well-formed chunk ids", unique_ids)
    run("token cap respected", token_cap)
    run("context prefix on every chunk", context_prefix)
    run("provenance (url + date)", provenance)
    run("text copied into metadata", text_in_metadata)
    run("fact coverage", fact_coverage)
    run("fact chunks are self-contained", self_contained)
    run("noise sections dropped", noise_sections)
    run("performance tag is accurate", performance_tag)
    run("artifact reproducible from documents", reproducible)

    for ok, label, detail in RESULTS:
        print(f"  {'PASS' if ok else 'FAIL'}  {label}")
        if detail:
            print(f"        {detail}")

    passed = sum(1 for ok, _, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n{passed}/{total} gate checks passed")
    if passed != total:
        print("\nFix the failing checks before starting Phase 3.")
        return 1
    print("Phase 2 complete. Next: Phase 3 — Embedding.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
