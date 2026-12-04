"""Phase 8 gate — verify the demo is cold-startable and rehearsed.

    python scripts\\verify_phase8.py

Checks every item in Implementation.md §10 (Phase 8 — Demo Readiness):

* a clean checkout has everything needed for the four documented commands
* the app runs with no Groq key, in a clearly-badged extractive mode
* the five-minute path works end to end: 3 chips -> refusal -> PII -> How it works
* statement questions are an honest corpus gap, not invented steps
* README, architecture.md and PRD.md agree on corpus, thresholds and model ids
* environment versions are frozen
* extractive answers stay inside the 1.5 s latency budget

No API key, browser or running server is needed.
"""
from __future__ import annotations

import contextlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from app.server import app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from pipeline.normalize import sentences  # noqa: E402

RESULTS: list[tuple[bool, str, str]] = []
DOCS = {
    name: (ROOT / name).read_text(encoding="utf-8")
    for name in ("README.md", "architecture.md", "PRD.md")
}
JS = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")

CHIPS = [
    ("Expense ratio of HDFC Flexi Cap?", "0.74%", "hdfc-equity-fund-direct-growth"),
    ("ELSS lock-in period?", "3-year", "hdfc-elss-tax-saver-fund-direct-plan-growth"),
    ("Minimum SIP for HDFC Mid Cap Fund?", "₹100", "hdfc-mid-cap-fund-direct-growth"),
]
STAGE_NAMES = ["Loading", "Chunking", "Embedding", "Retrieval", "Generation"]


def run(label: str, fn) -> None:
    try:
        detail = fn()
        RESULTS.append((True, label, "" if detail is None else str(detail)))
    except AssertionError as exc:
        RESULTS.append((False, label, str(exc)))
    except Exception as exc:  # noqa: BLE001
        RESULTS.append((False, label, f"{type(exc).__name__}: {exc}"))


@contextlib.contextmanager
def demo_client():
    """A TestClient with the Groq key forced off — exactly the demo configuration."""
    old_key = config.GROQ_API_KEY
    config.GROQ_API_KEY = ""
    try:
        with TestClient(app) as client:
            yield client
    finally:
        config.GROQ_API_KEY = old_key


# ---------------------------------------------------------------- checks
def cold_start_prerequisites() -> str:
    required = [
        "requirements.txt", ".env.example", "environment.lock.txt",
        "scripts/build_index.py", "app/server.py", "app/static/index.html",
    ]
    missing = [path for path in required if not (ROOT / path).is_file()]
    assert not missing, f"missing from checkout: {missing}"

    quick_start = DOCS["README.md"].split("## Quick start", 1)[1].split("---", 1)[0]
    commands = [
        "python -m venv .venv",
        "pip install -r requirements.txt",
        "python scripts\\build_index.py",
        "uvicorn app.server:app --port 8000",
    ]
    absent = [command for command in commands if command not in quick_start]
    assert not absent, f"undocumented cold-start commands: {absent}"
    return "4 documented commands · all files present"


def extractive_without_key() -> str:
    with demo_client() as client:
        health = client.get("/api/health").json()
        assert health["status"] == "ok", health
        assert health["mode"] == "extractive", health
        assert health["vectors"] == 57, health
        response = client.post("/api/chat", json={"message": CHIPS[0][0]})
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["type"] == "answer" and data["mode"] == "extractive", data
        assert "0.74%" in data["answer"], data["answer"]
    return "health + answer in extractive mode, HTTP 200"


def demo_path_rehearsal() -> str:
    with demo_client() as client:
        started = time.perf_counter()

        for question, value, slug in CHIPS:
            response = client.post("/api/chat", json={"message": question})
            assert response.status_code == 200, (question, response.status_code)
            data = response.json()
            assert data["type"] == "answer", (question, data["type"])
            assert value.lower() in data["answer"].lower(), (question, data["answer"])
            assert slug in data["citation"]["url"], (question, data["citation"])
            assert len(data["last_updated"]) == 10, data["last_updated"]
            assert len(sentences(data["answer"])) <= 3, data["answer"]

        advice = client.post(
            "/api/chat", json={"message": "Should I buy HDFC Mid Cap Fund?"}
        ).json()
        assert advice["type"] == "refuse", advice
        assert "groww.in/mutual-funds" in advice["citation"]["url"], advice["citation"]
        assert not any(slug in advice["citation"]["url"] for _, _, slug in CHIPS), (
            "refusal cited a scheme page", advice["citation"]
        )

        pii = client.post(
            "/api/chat", json={"message": "My PAN is ABCDE1234F, check my folio"}
        ).json()
        assert pii["type"] == "pii_block", pii
        assert "ABCDE1234F" not in json.dumps(pii, ensure_ascii=False), pii

        stages = client.get("/api/stages").json()["stages"]
        assert [stage["name"] for stage in stages] == STAGE_NAMES, stages
        assert all(stage["metric"] for stage in stages), stages

        elapsed = time.perf_counter() - started
        assert elapsed < 180, f"demo path took {elapsed:.1f}s"

    return f"3 chips + refusal + PII + 5 stages in {elapsed:.1f}s"


def statement_gap_is_honest() -> str:
    with demo_client() as client:
        data = client.post(
            "/api/chat", json={"message": "How do I download a capital gains statement?"}
        ).json()
    assert data["type"] == "answer", data
    assert data["mode"] == "curated", data["mode"]
    assert "don't include a step-by-step" in data["answer"], data["answer"]
    assert len(sentences(data["answer"])) <= 3, data["answer"]
    assert data["citation"]["url"] in config.ALLOWED_URLS, data["citation"]
    assert "groww.in/mutual-funds" in data["citation"]["url"], data["citation"]
    return "honest gap + in-corpus CAMS citation, no invented steps"


def no_key_committed() -> str:
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("GROQ_API_KEY="):
                value = line.split("=", 1)[1].strip()
                assert not value, "a real GROQ_API_KEY is present in .env"
    assert "sk-" not in (ROOT / "config.py").read_text(encoding="utf-8"), "hard-coded key"
    return "no key in .env or config.py"


def docs_agree_corpus() -> str:
    slugs = [url.rstrip("/").split("/")[-1] for url in config.ALLOWED_URLS]
    assert len(slugs) == 5, slugs
    for name, text in DOCS.items():
        absent = [slug for slug in slugs if slug not in text]
        assert not absent, f"{name} missing corpus pages: {absent}"
    return "all 3 docs list the same 5 pages"


def docs_agree_thresholds() -> str:
    thresholds = [
        str(config.MIN_SIMILARITY),
        str(config.MIN_SIMILARITY_FACT),
        str(config.MIN_SIMILARITY_UNANCHORED),
    ]
    assert thresholds == ["0.3", "0.22", "0.6"], thresholds
    documented = ["0.30", "0.22", "0.60"]
    for name, text in DOCS.items():
        absent = [value for value in documented if value not in text]
        assert not absent, f"{name} missing thresholds: {absent}"
    # The UI's "How it works" panel is a fourth surface; keep it in step.
    with demo_client() as client:
        stages = client.get("/api/stages").json()["stages"]
    detail = next(stage["detail"] for stage in stages if stage["name"] == "Retrieval")
    absent = [value for value in documented if value not in detail]
    assert not absent, f"stages panel missing thresholds: {absent} ({detail})"
    return "0.30 / 0.22 / 0.60 in all 3 docs + stages panel"


def docs_agree_models() -> str:
    for name, text in DOCS.items():
        for model in (config.EMBEDDING_MODEL, config.GROQ_MODEL):
            assert model in text, f"{name} missing {model}"
    # The UI deliberately renders the id from /api/health rather than hardcoding it.
    assert "data.model" in JS, "UI does not render the model id from /api/health"
    with demo_client() as client:
        health = client.get("/api/health").json()
    assert health["model"] == config.EMBEDDING_MODEL, health["model"]
    return f"{config.EMBEDDING_MODEL} + {config.GROQ_MODEL} in all 3 docs; UI reads health"


def known_gaps_documented() -> str:
    for name, text in DOCS.items():
        absent = [gap for gap in ("CAMS", "Nil", "AUM") if gap not in text]
        assert not absent, f"{name} missing known gaps: {absent}"
    assert "extractive" in DOCS["README.md"].lower(), "README does not disclose demo mode"
    return "statement / ELSS Nil / AUM bug disclosed in all 3 docs"


def environment_frozen() -> str:
    lock = (ROOT / "environment.lock.txt").read_text(encoding="utf-8")
    python_version = sys.version.split()[0]
    assert python_version in lock, f"{python_version} not recorded"
    for package in ("fastapi==", "chromadb==", "transformers==", "torch==", "beautifulsoup4=="):
        assert package in lock, f"{package} not frozen"
    return f"Python {python_version} + exact pip freeze recorded"


def extractive_latency() -> str:
    with demo_client() as client:
        client.post("/api/chat", json={"message": CHIPS[0][0]})  # warm the embedder
        timings: list[float] = []
        for question, _, _ in CHIPS:
            started = time.perf_counter()
            response = client.post("/api/chat", json={"message": question})
            timings.append(time.perf_counter() - started)
            assert response.status_code == 200, response.status_code
    worst = max(timings)
    assert worst <= 1.5, f"slowest extractive answer {worst:.2f}s > 1.5s"
    return f"worst of 3 warm answers {worst:.3f}s (budget 1.5s)"


def ui_discloses_mode() -> str:
    assert "extractive demo" in JS, "UI has no extractive badge"
    assert "detectPii" in JS and "••••" in JS, "UI does not mask PII"
    assert "Last updated from sources:" in JS, "UI drops the source date"
    return "badge + masked PAN + source date in the client"


# ---------------------------------------------------------------- main
def main() -> int:
    print("PHASE 8 · DEMO READINESS — gate checks\n")
    run("cold-start prerequisites", cold_start_prerequisites)
    run("extractive mode with no key", extractive_without_key)
    run("5-minute demo path rehearsal", demo_path_rehearsal)
    run("statement gap is honest", statement_gap_is_honest)
    run("no key committed", no_key_committed)
    run("docs agree on corpus", docs_agree_corpus)
    run("docs agree on thresholds", docs_agree_thresholds)
    run("docs agree on models", docs_agree_models)
    run("known gaps documented", known_gaps_documented)
    run("environment frozen", environment_frozen)
    run("extractive latency budget", extractive_latency)
    run("UI discloses mode", ui_discloses_mode)

    for ok, label, detail in RESULTS:
        print(f"  {'PASS' if ok else 'FAIL'}  {label}")
        if detail:
            print(f"        {detail}")

    passed = sum(1 for ok, _, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n{passed}/{total} gate checks passed")
    if passed != total:
        print("\nFix the failing checks before signing off the demo.")
        return 1
    print("Phase 8 complete. The demo is ready.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
