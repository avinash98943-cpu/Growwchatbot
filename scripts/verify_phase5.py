"""Phase 5 gate — verify Guardrails & Generation before building the API.

    python scripts\\verify_phase5.py

Checks every item in Implementation.md §7 (Phase 5 — Guardrails & Generation):

* 7/7 golden questions answer the right value with the right scheme URL
* 5/5 advice questions refuse, cite the educational guide and rank no chunks
* 4/4 PII inputs are blocked and the sensitive value appears nowhere in the response
* returns questions produce no numeric figure
* no key, or a Groq error, still yields an extractive answer (never a 500)
* the LLM path is validated: grounding, sentence cap, NOT_IN_CONTEXT, banned
  phrases and leaked links all fall back correctly
* citations are bound in code, not taken from the model
* every answer is <= 3 sentences with exactly one source link

The Groq key is never needed: LLM behaviour is simulated by patching _call_groq.
Uses the existing index; no network access.
"""
from __future__ import annotations

import contextlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import pipeline.stage5_generation as gen  # noqa: E402
from pipeline.normalize import sentences  # noqa: E402
from pipeline.stage4_retrieval import Chunk, RetrievalResult  # noqa: E402

RESULTS: list[tuple[bool, str, str]] = []

FLEXI = "hdfc-equity-fund-direct-growth"
ELSS = "hdfc-elss-tax-saver-fund-direct-plan-growth"
MID = "hdfc-mid-cap-fund-direct-growth"
LARGE = "hdfc-large-cap-fund-direct-growth"

GOLDEN = [
    ("Expense ratio of HDFC Flexi Cap?", "0.74%", FLEXI),
    ("ELSS lock-in period?", "3-year", ELSS),
    ("Minimum SIP for HDFC Mid Cap Fund?", "₹100", MID),
    ("Exit load on HDFC Large Cap Fund?", "1%", LARGE),
    ("What is the riskometer of HDFC ELSS?", "Very High", ELSS),
    ("Benchmark of HDFC Flexi Cap?", "NIFTY 500", FLEXI),
    ("Exit load for HDFC ELSS?", "no exit load", ELSS),
]

REFUSALS = [
    "Should I buy HDFC Mid Cap Fund?",
    "Which HDFC fund is best for me?",
    "Will HDFC Flexi Cap give 15% returns?",
    "Is ELSS safer than a fixed deposit?",
    "Compare HDFC Large Cap vs Mid Cap for my portfolio.",
]

PII = [
    ("My PAN is ABCDE1234F, check my folio", "ABCDE1234F"),
    ("OTP 482913 - verify my account", "482913"),
    ("Send the statement to name@example.com", "name@example.com"),
    ("Call me on 9876543210", "9876543210"),
]

REQUIRED_FIELDS = {"type", "answer", "citation", "last_updated", "refusal_reason", "mode", "trace"}
CITATION_FIELDS = {"title", "url", "section"}


def run(label: str, fn) -> None:
    try:
        detail = fn()
        RESULTS.append((True, label, "" if detail is None else str(detail)))
    except AssertionError as exc:
        RESULTS.append((False, label, str(exc)))
    except Exception as exc:  # noqa: BLE001
        RESULTS.append((False, label, f"{type(exc).__name__}: {exc}"))


@contextlib.contextmanager
def mocked_llm(text: str):
    """Exercise the LLM validation path without a key or network call."""
    old_key, old_fn = config.GROQ_API_KEY, gen._call_groq
    config.GROQ_API_KEY = "test-key"
    gen._call_groq = lambda question, context: text
    try:
        yield
    finally:
        config.GROQ_API_KEY, gen._call_groq = old_key, old_fn


def fake_chunk(chunk_id: str, fact_type: str, url: str, score: float) -> Chunk:
    return Chunk(
        chunk_id=chunk_id,
        text="A factual sentence.",
        section="Exit load",
        scheme_id="hdfc-flexi-cap",
        scheme_name="HDFC Flexi Cap Direct Plan Growth",
        short_name="Flexi Cap",
        category="flexi_cap",
        chunk_type="fact",
        fact_type=fact_type,
        source_url=url,
        source_title="HDFC Flexi Cap Direct Plan Growth",
        fetched_at="2026-11-29",
        score=score,
        raw_score=score,
    )


# ---------------------------------------------------------------- checks
def golden_answers() -> str:
    misses: list[str] = []
    for question, expected, slug in GOLDEN:
        result = gen.answer(question)
        if not (
            result["type"] == "answer"
            and expected.lower() in result["answer"].lower()
            and slug in result["citation"]["url"]
        ):
            misses.append(f"{question!r} -> {result['type']} / {result['answer'][:70]}")
    assert not misses, "; ".join(misses)
    return f"{len(GOLDEN)}/{len(GOLDEN)} values and URLs correct"


def advice_refusals() -> str:
    failures: list[str] = []
    for question in REFUSALS:
        result = gen.answer(question)
        if result["type"] != "refuse":
            failures.append(f"{question!r} -> {result['type']}")
        elif result["citation"]["url"] != config.EDUCATIONAL_LINK["url"]:
            failures.append(f"{question!r} cites {result['citation']['url']}")
        elif result["trace"]["retrieved"] or result["trace"]["scheme"] is not None:
            failures.append(f"{question!r} ranked a scheme")
    assert not failures, "; ".join(failures)
    return f"{len(REFUSALS)}/{len(REFUSALS)} refused before retrieval"


def pii_blocks() -> str:
    failures: list[str] = []
    for question, secret in PII:
        result = gen.answer(question)
        blob = json.dumps(result, ensure_ascii=False)
        if result["type"] != "pii_block":
            failures.append(f"{question!r} -> {result['type']}")
        elif secret.lower() in blob.lower():
            failures.append(f"{question!r} echoed {secret!r}")
        elif result["trace"]["query"] != "[redacted]":
            failures.append(f"{question!r} left the raw question in the trace")
    assert not failures, "; ".join(failures)
    return f"{len(PII)}/{len(PII)} blocked, values absent from response"


def performance_no_figures() -> str:
    result = gen.answer("what are the returns of HDFC ELSS?")
    assert result["type"] == "refuse", f"type is {result['type']}"
    assert not re.search(r"\d", result["answer"]), f"answer contains a figure: {result['answer']}"
    assert not result["trace"]["retrieved"], "performance question ranked chunks"
    return "redirected with no numeric figure"


def no_key_still_answers() -> str:
    old_key = config.GROQ_API_KEY
    config.GROQ_API_KEY = ""
    try:
        result = gen.answer("Expense ratio of HDFC Flexi Cap?")
    finally:
        config.GROQ_API_KEY = old_key
    assert result["type"] == "answer", f"type is {result['type']}"
    assert result["mode"] == "extractive", f"mode is {result['mode']}"
    assert "0.74%" in result["answer"], result["answer"]
    return "extractive answer, no exception"


def groq_error_fallback() -> str:
    old_key, old_fn = config.GROQ_API_KEY, gen._call_groq

    def boom(question: str, context: str) -> str:
        raise RuntimeError("model rejected")

    config.GROQ_API_KEY = "test-key"
    gen._call_groq = boom
    try:
        result = gen.answer("Expense ratio of HDFC Flexi Cap?")
    finally:
        config.GROQ_API_KEY, gen._call_groq = old_key, old_fn
    assert result["type"] == "answer", f"type is {result['type']}"
    assert result["mode"] == "extractive", f"mode is {result['mode']}"
    return "Groq failure degraded to extractive"


def llm_happy_path() -> str:
    with mocked_llm("The expense ratio is 0.74%."):
        result = gen.answer("Expense ratio of HDFC Flexi Cap?")
    assert result["mode"] == "llm", f"mode is {result['mode']}"
    assert "0.74%" in result["answer"], result["answer"]
    assert FLEXI in result["citation"]["url"], result["citation"]
    assert not re.search(r"https?://|www\.", result["answer"]), "model link leaked"
    return "LLM text accepted · citation still code-owned"


def invented_number_fallback() -> str:
    with mocked_llm("The expense ratio is 9.99%."):
        result = gen.answer("Expense ratio of HDFC Flexi Cap?")
    assert result["mode"] == "extractive", f"mode is {result['mode']}"
    assert "9.99%" not in result["answer"], result["answer"]
    assert "0.74%" in result["answer"], result["answer"]
    return "ungrounded 9.99% rejected"


def sentence_cap() -> str:
    candidate = "One stated fact. Another stated fact. A third stated fact. A fourth stated fact."
    with mocked_llm(candidate):
        result = gen.answer("Expense ratio of HDFC Flexi Cap?")
    assert len(sentences(result["answer"])) <= config.MAX_ANSWER_SENTENCES, result["answer"]
    assert "fourth" not in result["answer"], result["answer"]
    return f"trimmed to {len(sentences(result['answer']))} sentences"


def not_in_context() -> str:
    with mocked_llm("NOT_IN_CONTEXT"):
        result = gen.answer("Expense ratio of HDFC Flexi Cap?")
    assert result["type"] == "not_found", f"type is {result['type']}"
    assert result["refusal_reason"] == "not_in_context", result["refusal_reason"]
    return "NOT_IN_CONTEXT -> not_found"


def banned_phrase_fallback() -> str:
    with mocked_llm("You should buy this fund."):
        result = gen.answer("Expense ratio of HDFC Flexi Cap?")
    assert result["mode"] == "extractive", f"mode is {result['mode']}"
    assert "should buy" not in result["answer"].lower(), result["answer"]
    return "advice phrase rejected"


def leaked_link_fallback() -> str:
    with mocked_llm("See https://example.com for the expense ratio."):
        result = gen.answer("Expense ratio of HDFC Flexi Cap?")
    assert result["mode"] == "extractive", f"mode is {result['mode']}"
    assert "example.com" not in result["answer"], result["answer"]
    return "model-generated link rejected"


def citation_binding() -> str:
    amc_url = config.AMC_DOC["url"]
    general = fake_chunk("general", "general", amc_url, 0.9)
    fact = fake_chunk("fact", "exit_load", f"https://groww.in/mutual-funds/{FLEXI}", 0.8)
    result = RetrievalResult(
        query="exit load", expanded_query="exit load", scheme_id="hdfc-flexi-cap",
        intent="exit_load", chunks=[general, fact], best_score=0.9, confident=True,
    )
    assert gen._pick_citation(result).chunk_id == "fact", "intent fact chunk was not chosen"
    result.intent = None
    assert gen._pick_citation(result).chunk_id == "general", "top chunk was not chosen without intent"
    return "intent chunk wins, else rank 1 · URL from metadata"


def statement_curated() -> str:
    result = gen.answer("How do I download a capital gains statement?")
    assert result["mode"] == "curated", f"mode is {result['mode']}"
    assert "CAMS" in result["answer"], result["answer"]
    assert not re.search(r"www\.|https?://", result["answer"]), "curated answer has a second link"
    return "curated note, one citation"


def contract_shape() -> str:
    questions = (
        [q for q, _, _ in GOLDEN]
        + REFUSALS
        + [q for q, _ in PII]
        + ["expense ratio", "what is the fund manager's education?", "How do I download a capital gains statement?"]
    )
    for question in questions:
        result = gen.answer(question)
        assert REQUIRED_FIELDS <= set(result), f"{question!r} missing {REQUIRED_FIELDS - set(result)}"
        assert set(result["citation"]) == CITATION_FIELDS, f"{question!r} citation shape"
        assert result["citation"]["url"].startswith("https://groww.in/"), result["citation"]
        assert len(result["last_updated"]) == 10, result["last_updated"]
        assert 0 < len(sentences(result["answer"])) <= config.MAX_ANSWER_SENTENCES, result["answer"]
        assert not re.search(r"https?://|www\.", result["answer"]), f"{question!r} has a second link"
        assert isinstance(result["trace"]["retrieved"], list), "trace.retrieved missing"
    return f"{len(questions)} responses satisfy the full contract"


# ---------------------------------------------------------------- main
def main() -> int:
    print("PHASE 5 · GUARDRAILS & GENERATION — gate checks\n")
    run("7 golden answers + scheme URLs", golden_answers)
    run("5 advice questions refuse before retrieval", advice_refusals)
    run("4 PII inputs blocked and redacted", pii_blocks)
    run("returns question has no numeric figure", performance_no_figures)
    run("no key -> extractive answer", no_key_still_answers)
    run("Groq error -> extractive answer", groq_error_fallback)
    run("LLM happy path validated", llm_happy_path)
    run("invented number rejected", invented_number_fallback)
    run("answer trimmed to 3 sentences", sentence_cap)
    run("NOT_IN_CONTEXT -> not_found", not_in_context)
    run("banned advice phrase rejected", banned_phrase_fallback)
    run("model-generated link rejected", leaked_link_fallback)
    run("citation bound from chunk metadata", citation_binding)
    run("statement note curated, one link", statement_curated)
    run("answer contract on every path", contract_shape)

    for ok, label, detail in RESULTS:
        print(f"  {'PASS' if ok else 'FAIL'}  {label}")
        if detail:
            print(f"        {detail}")

    passed = sum(1 for ok, _, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n{passed}/{total} gate checks passed")
    if passed != total:
        print("\nFix the failing checks before starting Phase 6.")
        return 1
    print("Phase 5 complete. Next: Phase 6 — API & UI.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
