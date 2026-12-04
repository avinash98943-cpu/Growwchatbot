"""STAGE 4 — RETRIEVAL.

Turns a user question into ranked, de-duplicated chunks:

    scheme detection -> query expansion -> metadata pre-filter -> vector search
    -> section de-duplication -> fact-type boost -> confidence gate

Run:
    python -m pipeline.stage4_retrieval --query "exit load for HDFC ELSS"
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import asdict, dataclass, field

import config
from pipeline.embedder import get_embedder
from pipeline.vector_store import get_store

# Colloquial -> corpus vocabulary. Keeps "fees" and "expense ratio" in the same neighbourhood.
SYNONYMS = {
    "fees": "expense ratio",
    "fee": "expense ratio",
    "ter": "expense ratio",
    "charges": "expense ratio",
    "cost": "expense ratio",
    "penalty": "exit load",
    "early exit": "exit load",
    "redemption": "exit load",
    "withdraw": "exit load",
    "monthly": "minimum sip",
    "first investment": "minimum lumpsum investment",
    "how risky": "riskometer risk level",
    "risk level": "riskometer",
    "index": "benchmark",
    "tracked": "benchmark",
    "tax saving": "elss",
    "tax saver": "elss",
    "3 year lock": "lock-in",
    "three year lock": "lock-in",
    "statement": "capital gains statement",
}

INTENT_ORDER = ["lock_in", "exit_load", "expense_ratio", "min_sip", "riskometer", "benchmark", "statement"]


@dataclass
class Chunk:
    chunk_id: str
    text: str
    section: str
    scheme_id: str
    scheme_name: str
    short_name: str
    category: str
    chunk_type: str
    fact_type: str
    source_url: str
    source_title: str
    fetched_at: str
    score: float
    raw_score: float

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class RetrievalResult:
    query: str
    expanded_query: str
    scheme_id: str | None
    intent: str | None
    chunks: list[Chunk] = field(default_factory=list)
    best_score: float = 0.0
    confident: bool = False
    needs_scheme: bool = False


def detect_scheme(query: str) -> str | None:
    """Longest alias match wins, so "elss tax saver" beats "elss"."""
    ql = query.lower()
    best: tuple[str, int] | None = None
    for doc in config.SCHEMES:
        for alias in doc["aliases"]:
            if re.search(rf"\b{re.escape(alias)}\b", ql):
                if best is None or len(alias) > best[1]:
                    best = (doc["id"], len(alias))
    return best[0] if best else None


def detect_intent(query: str) -> str | None:
    ql = query.lower()
    hits: list[tuple[int, str]] = []
    for intent, keywords in config.FACT_INTENTS.items():
        for kw in keywords:
            if re.search(rf"\b{re.escape(kw)}\b", ql):
                hits.append((len(kw), intent))
    if not hits:
        return None
    # Longest keyword is the most specific signal.
    hits.sort(reverse=True)
    return hits[0][1]


def expand_query(query: str) -> str:
    ql = query.lower()
    additions = [canon for phrase, canon in SYNONYMS.items() if re.search(rf"\b{re.escape(phrase)}\b", ql)]
    if not additions:
        return query
    return f"{query} {' '.join(dict.fromkeys(additions))}"


def _boost(chunk: Chunk, intent: str | None) -> float:
    if not intent:
        return 0.0
    boost = 0.0
    if chunk.fact_type == intent:
        boost += 0.15
    for hint in config.INTENT_SECTION_HINTS.get(intent, []):
        if hint in chunk.section.lower():
            boost += 0.05
            break
    return boost


def retrieve(query: str, scheme_id: str | None = None, top_k: int | None = None) -> RetrievalResult:
    query = (query or "").strip()
    scheme = scheme_id or detect_scheme(query)
    intent = detect_intent(query)
    expanded = expand_query(query)

    # A scheme-specific fact question with no scheme named should ask, not guess.
    needs_scheme = scheme is None and intent not in (None, "statement") and bool(
        re.search(r"\b(?:expense|exit|sip|lock|risk|benchmark|minimum)\b", query, re.I)
    )

    embedding = get_embedder().encode([expanded])[0]
    hits = get_store().query(embedding, n_results=top_k or config.TOP_K, scheme_id=scheme)

    chunks: list[Chunk] = []
    for meta, distance in hits:
        raw = 1.0 - float(distance)  # cosine distance -> similarity
        chunks.append(
            Chunk(
                chunk_id=meta["chunk_id"],
                text=meta.get("text") or "",
                section=meta["section"],
                scheme_id=meta["scheme_id"],
                scheme_name=meta["scheme_name"],
                short_name=meta.get("short_name", ""),
                category=meta["category"],
                chunk_type=meta["chunk_type"],
                fact_type=meta.get("fact_type", ""),
                source_url=meta["source_url"],
                source_title=meta["source_title"],
                fetched_at=meta["fetched_at"],
                score=raw,
                raw_score=raw,
            )
        )

    # De-duplicate by section so four near-identical chunks can't fill the context.
    best_by_section: dict[tuple[str, str], Chunk] = {}
    for chunk in chunks:
        key = (chunk.scheme_id, chunk.section)
        if key not in best_by_section or chunk.raw_score > best_by_section[key].raw_score:
            best_by_section[key] = chunk

    ranked = list(best_by_section.values())
    for chunk in ranked:
        chunk.score = chunk.raw_score + _boost(chunk, intent)
    ranked.sort(key=lambda c: c.score, reverse=True)
    ranked = ranked[: config.TOP_N]

    best = max((c.raw_score for c in ranked), default=0.0)
    fact_hit = any(c.fact_type == intent and c.raw_score >= config.MIN_SIMILARITY_FACT for c in ranked)
    # An anchored question (a scheme or a fact type was recognised) uses the
    # normal gate. An unanchored one has no signal to separate a real question
    # from an off-corpus one, so it needs a higher absolute score.
    anchored = bool(scheme or intent)
    threshold = config.MIN_SIMILARITY if anchored else config.MIN_SIMILARITY_UNANCHORED
    confident = best >= threshold or fact_hit

    return RetrievalResult(
        query=query,
        expanded_query=expanded,
        scheme_id=scheme,
        intent=intent,
        chunks=ranked,
        best_score=round(best, 3),
        confident=confident and not needs_scheme,
        needs_scheme=needs_scheme,
    )


def format_context(chunks: list[Chunk]) -> str:
    """Context block handed to the LLM. Citation URLs are deliberately excluded."""
    lines = []
    for i, chunk in enumerate(chunks, 1):
        lines.append(f"[{i}] {chunk.scheme_name} | {chunk.section}\n{chunk.text}")
    return "\n\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage 4 — retrieve chunks for a question")
    parser.add_argument("--query", required=True)
    parser.add_argument("--scheme", default=None, help="force a scheme id, e.g. hdfc-elss")
    args = parser.parse_args(argv)

    result = retrieve(args.query, scheme_id=args.scheme)
    print(f"STAGE 4 · RETRIEVAL\n  query      {result.query}")
    print(f"  expanded   {result.expanded_query}")
    print(f"  scheme     {result.scheme_id or '-'}")
    print(f"  intent     {result.intent or '-'}")
    print(f"  confident  {result.confident}  (best={result.best_score}, needs_scheme={result.needs_scheme})\n")
    for i, chunk in enumerate(result.chunks, 1):
        print(f"  [{i}] {chunk.score:.3f}  {chunk.scheme_name} · {chunk.section}")
        print(f"      {chunk.text[:160]}")
        print(f"      {chunk.source_url}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
