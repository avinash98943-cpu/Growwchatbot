"""STAGE 2 — CHUNKING.

Strategy: section-aware, fact-block-atomic chunking.

* One chunk per atomic fact (expense ratio, exit load, minimum SIP, lock-in,
  benchmark, riskometer) so a key-value pair can never be split in half.
* Prose sections are packed up to a token target with one sentence of overlap.
* Every chunk is prefixed with "<scheme> · <section> — " before embedding so a
  terse query like "exit load" still retrieves the right scheme's chunk.

Run:
    python -m pipeline.stage2_chunking
    python -m pipeline.stage2_chunking --stats
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys

import config
from pipeline.normalize import clean_text, sentences, slugify, token_len

FACT_TEMPLATES = {
    "expense_ratio": "{name} has an expense ratio of {value}.",
    "min_sip": "The minimum SIP amount for {name} is {value}.",
    "min_lumpsum": "The minimum first (lumpsum) investment for {name} is {value}.",
    "min_additional": "The minimum additional investment for {name} is {value}.",
    "exit_load": "{name} has an exit load {value}.",
    "benchmark": "{name} is benchmarked against the {value}.",
    "riskometer": "{name} is rated {value}.",
    "lock_in": "{name} has a {value}.",
    "aum": "The fund size (AUM) of {name} is {value}.",
    "amc_aum": "HDFC Mutual Fund manages total assets (AUM) of {value}.",
    "amc_schemes": "HDFC Mutual Fund offers {value} schemes.",
    "amc_age": "HDFC Mutual Fund (the AMC) is {value} old.",
}

PERFORMANCE_TOKENS = ("return", "cagr", "xirr", "annualised", "annualized")
PERFORMANCE_EXEMPT = ("expense ratio", "exit load", "stamp duty", "tax", "benchmark")


def _is_performance(text: str, fact_type: str = "general") -> bool:
    """True only for prose that carries a return figure.

    Structured facts are never return claims, and fee/tax/benchmark prose is
    exempt so "Total Return Index" or "returns are taxed" don't trip the tag.
    """
    if fact_type != "general":
        return False
    low = text.lower()
    if any(token in low for token in PERFORMANCE_EXEMPT):
        return False
    return any(token in low for token in PERFORMANCE_TOKENS)


def _render_fact(doc: dict, fact: dict) -> str:
    template = FACT_TEMPLATES.get(fact["fact_type"], "{name}: {value}.")
    value = fact["value"]
    if fact["fact_type"] == "exit_load":
        if value.lower() in {"nil", "none", "na", "n/a", "-", "--"}:
            return f"{doc['scheme_name']} has no exit load (the scheme page lists exit load as Nil)."
        if not value.lower().startswith(("of ", "for ")):
            value = f"of {value}"
    return template.format(name=doc["scheme_name"], value=value)


def _blocks(lines: list[str]) -> list[str]:
    """Group short label/value lines together; keep real paragraphs whole."""
    blocks: list[str] = []
    buffer: list[str] = []
    for line in lines:
        line = clean_text(line)
        if not line:
            continue
        is_paragraph = len(line) > 90 or line.endswith(".")
        if is_paragraph:
            if buffer:
                blocks.append("; ".join(buffer))
                buffer = []
            blocks.append(line)
        else:
            buffer.append(line)
            if len(buffer) >= 8:
                blocks.append("; ".join(buffer))
                buffer = []
    if buffer:
        blocks.append("; ".join(buffer))
    return blocks


def _split_long(text: str, target: int) -> list[str]:
    parts = sentences(text)
    if len(parts) <= 1:
        return [text]
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for part in parts:
        part_size = token_len(part)
        if current and size + part_size > target:
            chunks.append(" ".join(current))
            current = [current[-1]] if config.CHUNK_OVERLAP_SENTENCES else []
            size = token_len(current[0]) if current else 0
        current.append(part)
        size += part_size
    if current:
        chunks.append(" ".join(current))
    return chunks


def chunk_document(doc: dict) -> list[dict]:
    chunks: list[dict] = []
    ordinal = 0
    section_counter: dict[str, int] = {}

    def emit(text: str, section: str, chunk_type: str, fact_type: str | None = None) -> None:
        nonlocal ordinal
        text = clean_text(text)
        if not text:
            return
        ordinal += 1
        section_counter[section] = section_counter.get(section, 0) + 1
        embed_text = f"{doc['scheme_name']} \u00b7 {section} \u2014 {text}"
        chunks.append(
            {
                "chunk_id": f"{doc['scheme_id']}::{slugify(section)}::{section_counter[section]:03d}",
                "text": text,
                "embed_text": embed_text,
                "metadata": {
                    "chunk_id": f"{doc['scheme_id']}::{slugify(section)}::{section_counter[section]:03d}",
                    "text": text,
                    "scheme_id": doc["scheme_id"],
                    "scheme_name": doc["scheme_name"],
                    "short_name": doc["short_name"],
                    "category": doc["category"],
                    "amc": doc["amc"],
                    "section": section,
                    "heading_path": section,
                    "chunk_type": chunk_type,
                    "fact_type": fact_type or "general",
                    "is_performance": _is_performance(text, fact_type or "general"),
                    "source_url": doc["url"],
                    "source_title": doc["title"],
                    "fetched_at": doc["fetched_at"],
                    "token_count": token_len(text),
                    "ordinal": section_counter[section],
                },
            }
        )

    # 1. Atomic fact chunks — never split.
    for fact in doc["facts"]:
        emit(_render_fact(doc, fact), fact["section"], "fact", fact["fact_type"])

    # 2. Prose chunks per section.
    for section in doc["sections"]:
        heading = section["heading"]
        if doc["doc_type"] == "amc" and heading == "Fund details":
            heading = "AMC overview"
        elif doc["doc_type"] == "scheme" and heading == "Fund details":
            continue  # the hero stat cards are already atomic facts
        if heading == "Exit Load":
            # Dated historical rows; the current statement lives in
            # "Exit load, stamp duty and tax" (and in the exit_load fact).
            continue
        blocks = _blocks(section["lines"])
        if not blocks:
            continue

        current: list[str] = []
        size = 0
        for block in blocks:
            block_size = token_len(block)
            if block_size > config.CHUNK_MAX_TOKENS:
                if current:
                    emit(" ".join(current), heading, "prose")
                    current, size = [], 0
                for piece in _split_long(block, config.CHUNK_TARGET_TOKENS):
                    emit(piece, heading, "prose")
                continue
            if current and size + block_size > config.CHUNK_TARGET_TOKENS:
                emit(" ".join(current), heading, "prose")
                current, size = [], 0
            current.append(block)
            size += block_size
        if current:
            emit(" ".join(current), heading, "prose")

    return chunks


def build() -> list[dict]:
    if not config.DOCS_PATH.exists():
        raise SystemExit("documents.jsonl missing — run stage 1 first.")
    docs = [json.loads(l) for l in config.DOCS_PATH.read_text(encoding="utf-8").splitlines() if l]

    all_chunks: list[dict] = []
    for doc in docs:
        chunks = chunk_document(doc)
        all_chunks.extend(chunks)
        print(f"  chunked  {doc['doc_id']:<16} {len(chunks):>3} chunks")

    with config.CHUNKS_PATH.open("w", encoding="utf-8") as fh:
        for chunk in all_chunks:
            fh.write(json.dumps(chunk, ensure_ascii=False) + "\n")

    sizes = [c["metadata"]["token_count"] for c in all_chunks]
    print(
        f"\n  wrote {len(all_chunks)} chunks -> {config.CHUNKS_PATH.relative_to(config.ROOT)}"
        f"\n  tokens: min={min(sizes)} mean={statistics.mean(sizes):.0f} max={max(sizes)}"
    )
    return all_chunks


def stats() -> None:
    chunks = [json.loads(l) for l in config.CHUNKS_PATH.read_text(encoding="utf-8").splitlines() if l]
    by_scheme: dict[str, int] = {}
    by_type: dict[str, int] = {}
    for c in chunks:
        m = c["metadata"]
        by_scheme[m["scheme_id"]] = by_scheme.get(m["scheme_id"], 0) + 1
        by_type[m["chunk_type"]] = by_type.get(m["chunk_type"], 0) + 1

    print(f"STAGE 2 · CHUNKING — {len(chunks)} chunks\n")
    print("by scheme:", by_scheme)
    print("by type:  ", by_type)
    over = [c for c in chunks if c["metadata"]["token_count"] > config.CHUNK_MAX_TOKENS]
    print(f"chunks over {config.CHUNK_MAX_TOKENS} tokens: {len(over)}")
    print("\nsample fact chunks:")
    for c in [c for c in chunks if c["metadata"]["chunk_type"] == "fact"][:8]:
        print(f"  [{c['metadata']['token_count']:>3}t] {c['text']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage 2 — chunk the loaded documents")
    parser.add_argument("--stats", action="store_true", help="show chunk statistics")
    args = parser.parse_args(argv)
    if args.stats:
        stats()
    else:
        build()
    return 0


if __name__ == "__main__":
    sys.exit(main())
