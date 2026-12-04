"""Phase 1 gate — verify the Loading stage before trusting chunking.

    python scripts\\verify_phase1.py

Checks every item in Implementation.md §3 (Phase 1 — Loading): the five
snapshots, the manifest, the parsed documents, and the atomic facts. The last
check re-parses the snapshots in-process and compares the result to
documents.jsonl, so a stale artifact fails the gate instead of passing silently.

No network access: this verifier only reads files that Phase 1 already wrote.
"""
from __future__ import annotations

import json
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from pipeline import stage1_loading  # noqa: E402

RESULTS: list[tuple[bool, str, str]] = []

REQUIRED_FACTS = {
    "expense_ratio",
    "min_sip",
    "min_lumpsum",
    "min_additional",
    "riskometer",
    "exit_load",
    "benchmark",
}

# A fact value must be a value, never a table header or a sentence fragment.
BANNED_FRAGMENTS = (
    "1y returns",
    "3y returns",
    "5y returns",
    "a fee payable",
    "min. for sip",
    "fund size (aum)",
    "expense ratio",
)

NOISE_HEADINGS = {
    "Understand terms",
    "Returns and rankings",
    "Compare similar funds",
    "Fund management",
    "Holdings",
    "Return calculator",
    "List of HDFC Mutual Fund in India",
}


def run(label: str, fn) -> None:
    try:
        detail = fn()
        RESULTS.append((True, label, "" if detail is None else str(detail)))
    except AssertionError as exc:
        RESULTS.append((False, label, str(exc)))
    except Exception as exc:  # noqa: BLE001
        RESULTS.append((False, label, f"{type(exc).__name__}: {exc}"))


def load_documents() -> list[dict]:
    assert config.DOCS_PATH.exists(), "documents.jsonl missing — run stage1_loading first"
    return [
        json.loads(line)
        for line in config.DOCS_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def load_manifest() -> dict:
    path = config.RAW_DIR / "manifest.json"
    assert path.exists(), "data/raw/manifest.json missing"
    return json.loads(path.read_text(encoding="utf-8"))


def iso_date(value: str) -> bool:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value or ""):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


# ---------------------------------------------------------------- checks
def snapshots() -> str:
    manifest = load_manifest()
    assert len(manifest) == 5, f"manifest has {len(manifest)} entries, expected 5"
    total = 0
    for doc in config.ALL_DOCS:
        path = config.RAW_DIR / f"{doc['id']}.html"
        assert path.exists(), f"missing snapshot: {path.name}"
        size = path.stat().st_size
        assert size > 100_000, f"{path.name} is only {size:,} bytes — likely an error page"
        entry = manifest.get(doc["url"])
        assert entry, f"manifest has no entry for {doc['url']}"
        assert entry["path"] == path.name, f"manifest path mismatch for {doc['id']}"
        assert entry["bytes"] == size, f"manifest byte count is stale for {doc['id']}"
        total += size
    return f"5 snapshots · {total / 1_000_000:.2f} MB total"


def document_set() -> str:
    docs = load_documents()
    assert len(docs) == 5, f"documents.jsonl has {len(docs)} rows, expected 5"
    ids = [d["doc_id"] for d in docs]
    expected = {d["id"] for d in config.ALL_DOCS}
    assert set(ids) == expected, f"document ids differ: {set(ids) ^ expected}"
    assert len(ids) == len(set(ids)), "duplicate doc_id"
    return "5 documents, ids match the corpus"


def allow_list() -> str:
    docs = load_documents()
    for doc in docs:
        assert doc["url"] in config.ALLOWED_URLS, f"{doc['doc_id']} has a non-allow-listed URL"
    assert len({d["url"] for d in docs}) == 5, "documents do not cover 5 distinct URLs"
    return "every URL asserted against ALLOWED_URLS"


def document_shape() -> str:
    required = {
        "doc_id", "doc_type", "scheme_id", "scheme_name", "short_name",
        "category", "amc", "url", "title", "fetched_at", "sections", "facts",
    }
    for doc in load_documents():
        missing = required - doc.keys()
        assert not missing, f"{doc['doc_id']} missing {sorted(missing)}"
        assert doc["doc_type"] in {"amc", "scheme"}, f"{doc['doc_id']} has doc_type {doc['doc_type']}"
    return "12 fields on all 5 documents"


def fact_counts() -> str:
    docs = {d["doc_id"]: d for d in load_documents()}
    for doc in config.SCHEMES:
        count = len(docs[doc["id"]]["facts"])
        assert count >= 8, f"{doc['id']} has {count} facts, expected >= 8"
    elss = len(docs["hdfc-elss"]["facts"])
    assert elss == 9, f"ELSS has {elss} facts, expected 9"
    amc = len(docs["hdfc-amc"]["facts"])
    assert amc == 3, f"AMC has {amc} facts, expected 3"
    return "4 schemes >=8 · ELSS 9 · AMC 3"


def required_facts() -> str:
    for doc in load_documents():
        if doc["doc_type"] != "scheme":
            continue
        types = {f["fact_type"] for f in doc["facts"]}
        missing = REQUIRED_FACTS - types
        assert not missing, f"{doc['doc_id']} missing facts: {sorted(missing)}"
        if doc["category"] == "elss":
            assert "lock_in" in types, "ELSS is missing the lock-in fact"
    return "7 fact types per scheme · lock-in on ELSS"


def clean_values() -> str:
    for doc in load_documents():
        for fact in doc["facts"]:
            value = fact["value"].strip()
            assert value, f"{doc['doc_id']}/{fact['fact_type']} has an empty value"
            assert len(value) <= 90, f"{doc['doc_id']}/{fact['fact_type']} value is a fragment"
            lowered = value.lower()
            for banned in BANNED_FRAGMENTS:
                assert banned not in lowered, (
                    f"{doc['doc_id']}/{fact['fact_type']} contains a fragment: {value!r}"
                )
    return "no table headers or sentence fragments in any value"


def amc_scope() -> str:
    amc = next(d for d in load_documents() if d["doc_id"] == "hdfc-amc")
    types = {f["fact_type"] for f in amc["facts"]}
    assert types == {"amc_aum", "amc_schemes", "amc_age"}, f"unexpected AMC facts: {sorted(types)}"
    headings = {s["heading"] for s in amc["sections"]}
    assert "List of HDFC Mutual Fund in India" not in headings, "AMC fund table leaked in"
    assert amc["line_count"] < 250, f"AMC kept {amc['line_count']} lines — table not trimmed"
    return f"3 AMC facts · {amc['line_count']} lines · fund table excluded"


def sections() -> str:
    for doc in load_documents():
        headings = [s["heading"] for s in doc["sections"]]
        # Scheme pages carry several real headings; the AMC page is a single
        # overview block plus the excluded fund table.
        floor = 1 if doc["doc_type"] == "amc" else 4
        assert len(headings) >= floor, f"{doc['doc_id']} has only {len(headings)} sections"
        leaked = NOISE_HEADINGS & set(headings)
        assert not leaked, f"{doc['doc_id']} kept noise sections: {sorted(leaked)}"
        for section in doc["sections"]:
            assert section["lines"], f"{doc['doc_id']}/{section['heading']} is empty"
    return "no noise sections · every section has lines"


def fetched_at() -> str:
    manifest = load_manifest()
    for doc in load_documents():
        assert iso_date(doc["fetched_at"]), f"{doc['doc_id']} fetched_at is not an ISO date"
        entry = manifest.get(doc["url"], {})
        assert entry.get("fetched_at") == doc["fetched_at"], (
            f"{doc['doc_id']} date {doc['fetched_at']} != manifest {entry.get('fetched_at')}"
        )
    return "ISO dates, all matching manifest.json"


def reproducible() -> str:
    """Re-parse each snapshot and compare with documents.jsonl — catches stale output."""
    docs = {d["doc_id"]: d for d in load_documents()}
    for spec in config.ALL_DOCS:
        html = (config.RAW_DIR / f"{spec['id']}.html").read_text(encoding="utf-8", errors="replace")
        parsed = stage1_loading.parse_document(spec, html, docs[spec["id"]]["fetched_at"])
        stored = docs[spec["id"]]
        assert [s["heading"] for s in parsed["sections"]] == [s["heading"] for s in stored["sections"]], (
            f"{spec['id']} section list differs from a fresh parse"
        )
        fresh = sorted((f["fact_type"], f["value"]) for f in parsed["facts"])
        old = sorted((f["fact_type"], f["value"]) for f in stored["facts"])
        assert fresh == old, f"{spec['id']} facts differ from a fresh parse"
    return "documents.jsonl matches a fresh parse of all 5 snapshots"


# ---------------------------------------------------------------- main
def main() -> int:
    print("PHASE 1 · LOADING — gate checks\n")
    run("five snapshots + manifest", snapshots)
    run("five parsed documents", document_set)
    run("allow-list asserted", allow_list)
    run("document shape", document_shape)
    run("fact counts", fact_counts)
    run("required fact types", required_facts)
    run("fact values are clean", clean_values)
    run("AMC scope (no fund table)", amc_scope)
    run("sections (no noise)", sections)
    run("fetched_at matches manifest", fetched_at)
    run("artifact reproducible from snapshots", reproducible)

    for ok, label, detail in RESULTS:
        print(f"  {'PASS' if ok else 'FAIL'}  {label}")
        if detail:
            print(f"        {detail}")

    passed = sum(1 for ok, _, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n{passed}/{total} gate checks passed")
    if passed != total:
        print("\nFix the failing checks before starting Phase 2.")
        return 1
    print("Phase 1 complete. Next: Phase 2 — Chunking.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
