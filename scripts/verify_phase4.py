"""Phase 4 gate — verify retrieval before trusting generation.

    python scripts\\verify_phase4.py

Checks every item in Implementation.md §6 (Phase 4 — Retrieval):

* all 7 golden questions retrieve the right fact for the right scheme in top-4
* "exit load for HDFC ELSS" returns the Nil chunk, not a tax chunk
* a scheme-less fact question asks instead of guessing
* an off-corpus question stays below the gate
* a query with no scheme runs unfiltered and does not crash
* de-duplication, top-N cap, filter integrity, boost and expansion behave

Loads the embedder once (~5 s); no network access.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from pipeline.stage4_retrieval import (  # noqa: E402
    detect_intent,
    detect_scheme,
    expand_query,
    retrieve,
)

RESULTS: list[tuple[bool, str, str]] = []

GOLDEN = [
    ("Expense ratio of HDFC Flexi Cap?", "expense_ratio", "hdfc-flexi-cap"),
    ("ELSS lock-in period?", "lock_in", "hdfc-elss"),
    ("Minimum SIP for HDFC Mid Cap Fund?", "min_sip", "hdfc-mid-cap"),
    ("Exit load on HDFC Large Cap Fund?", "exit_load", "hdfc-large-cap"),
    ("What is the riskometer of HDFC ELSS?", "riskometer", "hdfc-elss"),
    ("Benchmark of HDFC Flexi Cap?", "benchmark", "hdfc-flexi-cap"),
    ("Exit load for HDFC ELSS?", "exit_load", "hdfc-elss"),
]


def run(label: str, fn) -> None:
    try:
        detail = fn()
        RESULTS.append((True, label, "" if detail is None else str(detail)))
    except AssertionError as exc:
        RESULTS.append((False, label, str(exc)))
    except Exception as exc:  # noqa: BLE001
        RESULTS.append((False, label, f"{type(exc).__name__}: {exc}"))


# ---------------------------------------------------------------- checks
def golden() -> str:
    misses: list[str] = []
    for query, fact_type, scheme_id in GOLDEN:
        result = retrieve(query)
        hit = any(c.fact_type == fact_type and c.scheme_id == scheme_id for c in result.chunks)
        if not hit:
            top = result.chunks[0] if result.chunks else None
            misses.append(
                f"{query!r} -> want {scheme_id}/{fact_type}, got "
                f"{top.scheme_id}/{top.fact_type if top else '-'}"
            )
    assert not misses, "; ".join(misses)
    return f"{len(GOLDEN)}/{len(GOLDEN)} in top-{config.TOP_N}"


def elss_nil() -> str:
    result = retrieve("exit load for HDFC ELSS")
    assert result.chunks, "no chunks returned"
    top = result.chunks[0]
    assert top.fact_type == "exit_load", f"rank 1 is {top.fact_type}, not exit_load"
    assert "no exit load" in top.text.lower(), f"rank 1 text is {top.text!r}"
    assert top.scheme_id == "hdfc-elss", "rank 1 is the wrong scheme"
    return f"rank 1 = {top.section} · {top.text[:52]}…"


def scheme_less_question() -> str:
    result = retrieve("expense ratio")
    assert result.needs_scheme, "needs_scheme was not set"
    assert not result.confident, "a scheme-less fact question must not be confident"
    return f"needs_scheme=True · best={result.best_score}"


def off_corpus() -> str:
    result = retrieve("what is the fund manager's education?")
    assert not result.confident, f"off-corpus question is confident (best={result.best_score})"
    assert result.best_score < config.MIN_SIMILARITY_UNANCHORED, (
        f"best={result.best_score} is above the unanchored gate"
    )
    return f"confident=False · best={result.best_score} < {config.MIN_SIMILARITY_UNANCHORED}"


def no_scheme_no_crash() -> str:
    result = retrieve("hello there")
    assert result.scheme_id is None, "a greeting should not resolve to a scheme"
    assert result.chunks, "unfiltered search returned nothing"
    assert not result.confident, "a greeting must not be confident"
    schemes = {c.scheme_id for c in result.chunks}
    assert len(schemes) > 1, "expected an unfiltered search across schemes"
    return f"unfiltered across {len(schemes)} documents · confident=False"


def dedupe_and_cap() -> str:
    queries = [q for q, _, _ in GOLDEN] + ["expense ratio", "AUM of HDFC Mutual Fund"]
    for query in queries:
        result = retrieve(query)
        assert len(result.chunks) <= config.TOP_N, f"{query!r} returned more than top-{config.TOP_N}"
        keys = [(c.scheme_id, c.section) for c in result.chunks]
        assert len(keys) == len(set(keys)), f"{query!r} has duplicate (scheme, section) chunks"
        scores = [c.score for c in result.chunks]
        assert scores == sorted(scores, reverse=True), f"{query!r} is not sorted by score"
    return f"no duplicate sections · ≤{config.TOP_N} chunks · sorted"


def filter_integrity() -> str:
    for query, _, scheme_id in GOLDEN:
        result = retrieve(query)
        assert all(c.scheme_id == scheme_id for c in result.chunks), (
            f"{query!r} returned a chunk from another scheme"
        )
    unfiltered = retrieve("expense ratio")
    assert len({c.scheme_id for c in unfiltered.chunks}) > 1, "scheme-less query was filtered"
    return "scheme filter applied only when a scheme resolves"


def boost_and_intent() -> str:
    result = retrieve("exit load for HDFC ELSS")
    top = result.chunks[0]
    assert top.fact_type == "exit_load", "fact boost did not lift the exit-load chunk"
    assert top.score > top.raw_score, "fact boost was not applied to the score"
    assert result.intent == "exit_load", f"intent is {result.intent}"
    return f"boost {top.raw_score:.3f} → {top.score:.3f} on the matching fact"


def expansion() -> str:
    expanded = expand_query("fees for HDFC ELSS")
    assert "expense ratio" in expanded, f"expansion missed 'fees': {expanded!r}"
    assert detect_intent("penalty for HDFC Mid Cap") == "exit_load", "penalty → exit_load failed"
    assert detect_intent("how risky is HDFC Large Cap") == "riskometer", "how risky → riskometer failed"
    return "'fees'→expense ratio · 'penalty'→exit_load · 'how risky'→riskometer"


def alias_priority() -> str:
    cases = {
        "elss tax saver fund": "hdfc-elss",
        "hdfc equity fund": "hdfc-flexi-cap",
        "hdfc mutual fund large cap": "hdfc-large-cap",
        "midcap": "hdfc-mid-cap",
    }
    for query, expected in cases.items():
        got = detect_scheme(query)
        assert got == expected, f"{query!r} resolved to {got}, expected {expected}"
    return "longest alias wins · legacy 'hdfc equity fund' maps to Flexi Cap"


def explicit_scheme() -> str:
    result = retrieve("exit load", scheme_id="hdfc-elss")
    assert result.scheme_id == "hdfc-elss", "explicit scheme_id was ignored"
    assert result.chunks and result.chunks[0].fact_type == "exit_load", "explicit scheme lost the fact"
    return "explicit scheme_id overrides detection"


def amc_question() -> str:
    result = retrieve("AUM of HDFC Mutual Fund")
    assert result.chunks, "no chunks"
    top = result.chunks[0]
    assert top.scheme_id == "hdfc-amc", f"AMC question resolved to {top.scheme_id}"
    assert top.fact_type == "amc_aum", f"top fact is {top.fact_type}"
    assert result.confident, "a strong AMC question should be confident"
    return f"AMC overview · best={result.best_score}"


# ---------------------------------------------------------------- main
def main() -> int:
    print("PHASE 4 · RETRIEVAL — gate checks\n")
    run("7 golden questions hit in top-4", golden)
    run("ELSS exit load returns the Nil chunk", elss_nil)
    run("scheme-less fact question asks", scheme_less_question)
    run("off-corpus question stays below the gate", off_corpus)
    run("no scheme → unfiltered, no crash", no_scheme_no_crash)
    run("de-duplication and top-N cap", dedupe_and_cap)
    run("scheme filter integrity", filter_integrity)
    run("fact boost and intent", boost_and_intent)
    run("query expansion and synonyms", expansion)
    run("alias priority", alias_priority)
    run("explicit scheme_id override", explicit_scheme)
    run("AMC question resolves to the AMC page", amc_question)

    for ok, label, detail in RESULTS:
        print(f"  {'PASS' if ok else 'FAIL'}  {label}")
        if detail:
            print(f"        {detail}")

    passed = sum(1 for ok, _, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n{passed}/{total} gate checks passed")
    if passed != total:
        print("\nFix the failing checks before starting Phase 5.")
        return 1
    print("Phase 4 complete. Next: Phase 5 — Guardrails & Generation.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
