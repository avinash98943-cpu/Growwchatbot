"""STAGE 5 — GENERATION.

Grounds an answer in retrieved chunks, enforces the answer contract
(<= 3 sentences, one citation, no advice, no performance claims) and falls back
to extractive answering when no Groq key is configured.

Run:
    python -m pipeline.stage5_generation --query "expense ratio of HDFC Flexi Cap"
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date

import config
from pipeline.guardrails import asks_for_performance, detect_advice, detect_pii
from pipeline.normalize import clean_text, sentences
from pipeline.stage4_retrieval import Chunk, RetrievalResult, format_context, retrieve

SYSTEM_PROMPT = """You are a facts-only assistant for HDFC Mutual Fund schemes on Groww.

Rules, without exception:
1. Answer ONLY from the CONTEXT below. Never use outside knowledge.
2. Use at most 3 sentences. No preamble, no restating the question, no bullet points.
3. Give no advice, opinion, recommendation, comparison, or performance claim.
4. Copy figures exactly as written in the context. Never round or calculate.
5. Never output a URL or a citation; the application attaches the source.
6. If the context does not contain the answer, reply with exactly: NOT_IN_CONTEXT
"""

REFUSAL = (
    "I can only share factual details from the official scheme pages, so I can't advise on "
    "buying, selling, or whether a fund suits you. You can compare expense ratio, exit load and "
    "minimum SIP for any HDFC scheme on Groww's mutual fund pages."
)

PII_MESSAGE = (
    "I can't accept PAN, Aadhaar, account numbers, OTPs, emails, or phone numbers. Please remove "
    "that and ask your scheme question again \u2014 I only need the fund name and the fact you're after."
)

CLARIFY = (
    "Which scheme do you mean \u2014 HDFC Large Cap, HDFC Flexi Cap, HDFC ELSS Tax Saver, or "
    "HDFC Mid Cap? I can check the expense ratio, exit load, minimum SIP, lock-in, riskometer or "
    "benchmark for any of them."
)

PERFORMANCE_REDIRECT = (
    "I don't compute, quote or compare returns here \u2014 performance data lives on the official "
    "scheme page and factsheet. You can open the scheme page for the latest figures."
)

STATEMENT_ANSWER = (
    "The five official pages I'm limited to don't include a step-by-step capital-gains statement "
    "guide. They do list CAMS as the registrar and transfer agent for these schemes, alongside "
    "HDFC Mutual Fund as the fund house."
)

_BANNED_OUTPUT = re.compile(
    r"\b(?:i recommend|we recommend|you should|better than|best fund|guaranteed|assured returns?)\b", re.I
)
# The model is told never to emit a link; if it does, discard the whole answer
# rather than showing a second, unvetted source next to our citation.
_LEAKED_URL = re.compile(r"https?://|www\.", re.I)

_EDUCATIONAL_CITATION = {
    "title": config.EDUCATIONAL_LINK["title"],
    "url": config.EDUCATIONAL_LINK["url"],
    "section": "Educational guide",
}


def llm_available() -> bool:
    return bool(config.GROQ_API_KEY)


def _citation(chunk: Chunk | None, fallback_scheme: str | None = None) -> dict:
    if chunk is None:
        doc = config.SCHEME_BY_ID.get(fallback_scheme or "hdfc-amc", config.AMC_DOC)
        return {"title": doc["name"], "url": doc["url"], "section": "Scheme page"}
    return {"title": chunk.source_title, "url": chunk.source_url, "section": chunk.section}


def _pick_citation(result: RetrievalResult) -> Chunk | None:
    if not result.chunks:
        return None
    if result.intent:
        for chunk in result.chunks:
            if chunk.fact_type == result.intent:
                return chunk
    return result.chunks[0]


def _last_updated(chunks: list[Chunk]) -> str:
    dates = [c.fetched_at for c in chunks if c.fetched_at]
    return max(dates) if dates else date.today().isoformat()


def _trace(result: RetrievalResult) -> dict:
    return {
        "query": result.query,
        "expanded_query": result.expanded_query,
        "scheme": result.scheme_id,
        "intent": result.intent,
        "best_score": result.best_score,
        "retrieved": [
            {
                "chunk_id": c.chunk_id,
                "section": c.section,
                "scheme": c.short_name,
                "score": round(c.score, 3),
                "chunk_type": c.chunk_type,
                "text": c.text,
            }
            for c in result.chunks
        ],
    }


def _envelope(
    kind: str,
    answer: str,
    citation: dict,
    chunks: list[Chunk],
    result: RetrievalResult,
    *,
    reason: str | None = None,
    mode: str = "llm",
) -> dict:
    return {
        "type": kind,
        "answer": answer,
        "citation": citation,
        "last_updated": _last_updated(chunks),
        "refusal_reason": reason,
        "mode": mode,
        "trace": _trace(result),
    }


def _trim_to_sentences(text: str, limit: int = config.MAX_ANSWER_SENTENCES) -> str:
    parts = sentences(text)
    if len(parts) <= limit:
        return " ".join(parts)
    return " ".join(parts[:limit])


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}


def _numbers_grounded(answer: str, context: str) -> bool:
    """Every figure in the answer must appear in the retrieved context."""
    context_numbers = _numbers(context)
    return _numbers(answer) <= context_numbers


def _call_groq(question: str, context: str) -> str:
    from groq import Groq

    client = Groq(api_key=config.GROQ_API_KEY, base_url=config.GROQ_BASE_URL)
    response = client.chat.completions.create(
        model=config.GROQ_MODEL,
        temperature=config.LLM_TEMPERATURE,
        max_tokens=config.LLM_MAX_TOKENS,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"CONTEXT:\n{context}\n\nQUESTION: {question}"},
        ],
    )
    return (response.choices[0].message.content or "").strip()


def _extractive(result: RetrievalResult) -> str:
    """No-LLM fallback: the retrieved chunk already reads as a factual sentence."""
    if not result.chunks:
        return ""
    chunk = _pick_citation(result) or result.chunks[0]
    text = chunk.text
    if chunk.chunk_type == "prose":
        text = " ".join(sentences(text)[:2])
    return _trim_to_sentences(text)


def answer(question: str, scheme_id: str | None = None) -> dict:
    question = clean_text(question)[: config.MAX_MESSAGE_CHARS]
    empty_result = RetrievalResult(query=question, expanded_query=question, scheme_id=None, intent=None)

    # ---- guardrail 1: PII never reaches retrieval, embedding or logs.
    # The trace is part of the API response, so even the questioned text is redacted.
    pii = detect_pii(question)
    if pii:
        redacted = RetrievalResult(query="[redacted]", expanded_query="[redacted]", scheme_id=None, intent=None)
        return _envelope(
            "pii_block",
            PII_MESSAGE,
            _citation(None, scheme_id),
            [],
            redacted,
            reason=f"pii:{','.join(pii)}",
            mode="guardrail",
        )

    # ---- guardrail 2: advice / opinion / portfolio questions
    advice = detect_advice(question)
    if advice:
        return _envelope(
            "refuse", REFUSAL, _EDUCATIONAL_CITATION, [], empty_result, reason=advice, mode="guardrail"
        )

    # ---- guardrail 3: returns questions are redirected before retrieval, so
    # no performance figures are ranked, quoted or traced.
    if asks_for_performance(question):
        return _envelope(
            "refuse", PERFORMANCE_REDIRECT, _EDUCATIONAL_CITATION, [], empty_result,
            reason="performance", mode="guardrail",
        )

    result = retrieve(question, scheme_id=scheme_id)

    # ---- needs a scheme
    if result.needs_scheme:
        return _envelope(
            "clarify", CLARIFY, _citation(None, "hdfc-amc"), result.chunks, result, mode="guardrail"
        )

    # ---- statement questions: the locked corpus has no procedure, so say so
    if result.intent == "statement":
        fund_house = next((c for c in result.chunks if "fund house" in c.section.lower()), None)
        if result.scheme_id and fund_house:
            citation = _citation(fund_house, result.scheme_id)
            chunks = [fund_house]
        else:
            citation = _citation(None, "hdfc-amc")
            chunks = []
        return _envelope("answer", STATEMENT_ANSWER, citation, chunks, result, mode="curated")

    # ---- nothing relevant on the five pages
    if not result.confident or not result.chunks:
        return _envelope(
            "not_found",
            "I couldn't find that on the five official pages I'm limited to. You can check the "
            "scheme page directly for the latest details.",
            _citation(result.chunks[0] if result.chunks else None, result.scheme_id or "hdfc-amc"),
            result.chunks,
            result,
            reason="low_confidence",
            mode="guardrail",
        )

    citation_chunk = _pick_citation(result)
    context = format_context(result.chunks)

    text, mode = "", "extractive"
    if llm_available():
        try:
            candidate = _call_groq(question, context)
            candidate = re.sub(r"^answer\s*:\s*", "", candidate, flags=re.I)
            candidate = candidate.replace("**", "").strip()
            if candidate.upper().startswith("NOT_IN_CONTEXT"):
                return _envelope(
                    "not_found",
                    "I couldn't find that on the five official pages I'm limited to. You can check the "
                    "scheme page directly for the latest details.",
                    _citation(citation_chunk, result.scheme_id),
                    result.chunks,
                    result,
                    reason="not_in_context",
                    mode="llm",
                )
            candidate = _trim_to_sentences(candidate)
            if (
                candidate
                and len(sentences(candidate)) <= config.MAX_ANSWER_SENTENCES
                and not _BANNED_OUTPUT.search(candidate)
                and not _LEAKED_URL.search(candidate)
                and _numbers_grounded(candidate, context)
            ):
                text, mode = candidate, "llm"
        except Exception as exc:  # noqa: BLE001 - demo must degrade, not crash
            print(f"[generation] Groq call failed ({type(exc).__name__}: {exc}); using extractive mode", file=sys.stderr)

    if not text:
        text = _extractive(result)

    return _envelope("answer", text, _citation(citation_chunk, result.scheme_id), result.chunks, result, mode=mode)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage 5 — generate a grounded answer")
    parser.add_argument("--query", required=True)
    parser.add_argument("--scheme", default=None)
    args = parser.parse_args(argv)
    print(json.dumps(answer(args.query, scheme_id=args.scheme), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
